"""Durable per-device Web Push delivery from the existing notification inbox."""
import base64
import json
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
import requests
from py_vapid import VapidException
from pywebpush import webpush

from . import phone_push
from .cloud_identity import digest


def b64(value):
    return base64.urlsafe_b64encode(value).decode().rstrip('=')


def validate_subscription(value):
    try:
        endpoint = value['endpoint']
        url = urlsplit(endpoint)
        host = url.hostname or ''
        allowed = host in {'web.push.apple.com', 'fcm.googleapis.com', 'updates.push.services.mozilla.com'}
        allowed = allowed or host.endswith('.push.apple.com')
        if (len(endpoint) > 2048 or url.scheme != 'https' or not allowed or
                url.username or url.password or url.port not in (None, 443) or url.fragment):
            raise ValueError()
        keys = {key: value['keys'][key] for key in ('auth', 'p256dh')}
        decoded = {}
        for key, item in keys.items():
            if not isinstance(item, str) or len(item) > 100:
                raise ValueError()
            decoded[key] = base64.b64decode(item + '=' * (-len(item) % 4), altchars=b'-_', validate=True)
        if len(decoded['auth']) != 16 or len(decoded['p256dh']) != 65:
            raise ValueError()
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decoded['p256dh'])
        return {'endpoint': endpoint, 'keys': keys}
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ValueError('Invalid push subscription. Use Safari, Chrome, or Firefox and enable notifications again.') from None


def delivery_error(exc):
    # Never show raw exception strings. They can contain the private endpoint.
    status = getattr(exc, 'status_code', None) or getattr(getattr(exc, 'response', None), 'status_code', None)
    if isinstance(exc, VapidException):
        return 'Workdesk could not sign the push request. Check the server push configuration.'
    if status in (404, 410):
        return 'This subscription has expired. Turn notifications off on this device and enable them again.'
    if status in (401, 403):
        return 'The push service rejected the server signature. Check the server clock and push configuration.'
    if status == 429:
        return 'The push service is rate limiting requests. Try again later.'
    if isinstance(exc, requests.exceptions.SSLError):
        return 'Workdesk could not verify the push service certificate. Check the server clock and certificates.'
    if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
        return 'Workdesk could not reach the push service. Check the server network connection.'
    if isinstance(status, int) and 400 <= status <= 599:
        return f'The push service rejected the request (HTTP {status}).'
    return 'Workdesk could not deliver the notification. Check the server push configuration.'


class NoRedirectSession(requests.Session):
    def request(self, *args, **kwargs):
        kwargs['allow_redirects'] = False
        return super().request(*args, **kwargs)


class Push:
    def __init__(self, identity, db_conn, *, phone=None):
        self.phone = phone
        self.identity, self.db_conn = identity, db_conn
        saved = identity.get('vapid_key')
        if saved:
            key = serialization.load_der_private_key(base64.b64decode(identity.decrypt(saved)), password=None)
        else:
            key = ec.generate_private_key(ec.SECP256R1())
            raw = key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
            identity.put('vapid_key', identity.encrypt(base64.b64encode(raw).decode()))
        self.private_key = base64.urlsafe_b64encode(key.private_bytes(
            serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())).decode()
        self.public_key = b64(key.public_key().public_bytes(serialization.Encoding.X962,
                                                          serialization.PublicFormat.UncompressedPoint))

    def subscribe(self, payload, session_id):
        subscription = validate_subscription(payload)
        with self.db_conn() as con:
            latest = con.execute('SELECT COALESCE(MAX(alert_seq),0) FROM notifications').fetchone()[0]
            if self.phone and 'previews' in payload:
                if type(payload['previews']) is not bool:
                    raise ValueError('Choose whether to show lock screen previews.')
                subscription['previews'] = payload['previews']
                subscription['zulip_seen'] = list(phone_push.zulip_snapshot(con))
        key = digest(subscription['endpoint'])
        with self.identity.db() as con:
            con.execute('BEGIN IMMEDIATE')
            old = con.execute('SELECT payload FROM subscriptions WHERE id=?', (key,)).fetchone()
            if old and self.phone:
                saved = self.identity.decrypt(old['payload'])
                if 'zulip_seen' in saved:
                    subscription['zulip_seen'] = saved['zulip_seen']
                    subscription.setdefault('previews', saved['previews'])
            if not old and con.execute('SELECT count(*) FROM subscriptions').fetchone()[0] >= 10:
                raise ValueError('Up to 10 devices can receive alerts. Turn off alerts on another device first.')
            con.execute('''INSERT INTO subscriptions(id,session_id,payload,last_seq) VALUES (?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET session_id=excluded.session_id, payload=excluded.payload,
                error=NULL, retry_at=0, failures=0''',
                        (key, session_id, self.identity.encrypt(subscription), latest))

    def unsubscribe(self, endpoint):
        if not isinstance(endpoint, str):
            raise ValueError('A device subscription is required.')
        with self.identity.db() as con:
            con.execute('DELETE FROM subscriptions WHERE id=?', (digest(endpoint),))

    def status(self):
        with self.identity.db() as con:
            rows = con.execute('SELECT error FROM subscriptions').fetchall()
        return {'public_key': self.public_key, 'devices': len(rows),
                'errors': sorted(set(row['error'] for row in rows if row['error']))}

    def device(self, endpoint, test=False):
        if not isinstance(endpoint, str):
            raise ValueError('A device subscription is required.')
        with self.identity.db() as con:
            row = con.execute('SELECT * FROM subscriptions WHERE id=?', (digest(endpoint),)).fetchone()
        if test:
            if not row:
                raise ValueError('Enable notifications on this device first.')
            try:
                self.send(row, 'Test notification. Open your Workdesk inbox.', 'workdesk-test')
            except Exception as exc:
                raise ValueError('Test delivery failed. ' + delivery_error(exc)) from None
        if row and self.phone:
            return {'subscribed': True, 'previews': self.identity.decrypt(row['payload']).get('previews')}
        return {'subscribed': bool(row)}

    def send(self, device, body, tag, title='GitHub Workdesk', zulip_url=None):
        if self.phone:
            # A device may have opted out while we were fetching a preview.
            with self.identity.db() as con:
                if not con.execute('SELECT 1 FROM subscriptions WHERE id=? AND payload=?',
                                   (device['id'], device['payload'])).fetchone():
                    return
        message = {'title': title, 'body': body, 'tag': tag, 'url': '/?view=notifications'}
        if zulip_url:
            message['zulip_url'] = zulip_url
        # py-vapid accepts an HTTPS subject without a port. Keep the actual
        # origin (including the Tailscale port) for routing and device identity.
        subject = 'https://' + urlsplit(self.identity.config['ORIGIN']).hostname
        with NoRedirectSession() as http:
            result = webpush(subscription_info=validate_subscription(self.identity.decrypt(device['payload'])),
                data=json.dumps(message, ensure_ascii=False),
                vapid_private_key=self.private_key,
                vapid_claims={'sub': subject},
                ttl=3600, timeout=15, requests_session=http)
        if not 200 <= result.status_code < 300:
            raise RuntimeError('Push service did not accept the notification.')

    def flush(self):
        with self.identity.db() as con:
            devices = con.execute('SELECT * FROM subscriptions WHERE retry_at<=?', (time.time(),)).fetchall()
        subscriptions = {}
        if self.phone:
            for device in devices:
                try:
                    subscriptions[device['id']] = self.identity.decrypt(device['payload'])
                except Exception as exc:
                    self.failed(device, exc)
            devices = [d for d in devices if d['id'] in subscriptions]
            self.phone.refresh(any(s.get('previews') for s in subscriptions.values()))
        if not devices:
            return
        with self.db_conn() as con:
            con.execute('BEGIN')
            settings = {r['key']: json.loads(r['value']) for r in con.execute('SELECT * FROM settings')}
            latest = con.execute('SELECT COALESCE(MAX(alert_seq),0) FROM notifications').fetchone()[0]
            if self.phone and settings.get('notification_focus'):
                return
            login = None
            if self.phone:
                login = settings.get('github_username') or con.execute(
                    'SELECT username FROM notification_monitor WHERE id=1').fetchone()[0]
            unread = con.execute('''SELECT * FROM visible_notifications WHERE unread=1 AND alert_seq>?
                                    AND (? IS NULL OR username=?) ORDER BY updated_at DESC, alert_seq DESC''',
                                 (min(d['last_seq'] for d in devices), login, (login or '').lower())).fetchall()
            zulip = phone_push.zulip_snapshot(con) if self.phone else {}
        enabled = settings['notifications_enabled'] and (self.phone is not None or settings['desktop_notifications'])
        previews = {}
        for device in devices:
            try:
                subscription = subscriptions.get(device['id'], {})
                if device['last_seq'] < latest:
                    items = [r for r in unread if r['alert_seq'] > device['last_seq']]
                    if items and enabled:
                        message = (self.phone.github(items) if subscription.get('previews')
                                   else self.count_message('GitHub', len(items)))
                        self.send(device, tag='workdesk-' + str(latest), **message)
                    # Commit each source independently so a Zulip retry cannot replay GitHub.
                    self.checkpoint(device, latest)
                if 'zulip_seen' in subscription:
                    seen = set(subscription['zulip_seen'])
                    if seen != zulip.keys():
                        fresh = [r for key, r in zulip.items() if key not in seen and r['enabled'] and r['unread']]
                        if fresh:
                            if subscription['previews']:
                                key = (fresh[0]['id'], len(fresh))
                                if key not in previews:
                                    previews[key] = phone_push.zulip_preview(self.phone.reader, fresh)
                                message = previews[key]
                            else:
                                message = self.count_message('Zulip', len(fresh))
                            self.send(device, tag='workdesk-zulip-' + str(fresh[0]['id']), **message)
                        subscription['zulip_seen'] = list(zulip)
                        self.checkpoint(device, max(device['last_seq'], latest), self.identity.encrypt(subscription))
            except Exception as exc:
                self.failed(device, exc)

    @staticmethod
    def count_message(source, count):
        return {'body': f'{count} new {source} update' + ('' if count == 1 else 's') +
                ('. Open your inbox.' if source == 'GitHub' else '. Open Zulip.')}

    def checkpoint(self, device, seq, payload=None):
        # Do not overwrite a newer preference or restore a revoked subscription.
        with self.identity.db() as con:
            con.execute('''UPDATE subscriptions SET last_seq=?,payload=?,failures=0,retry_at=0,error=NULL
                           WHERE id=? AND payload=?''',
                        (seq, payload or device['payload'], device['id'], device['payload']))

    def failed(self, device, exc):
        response = getattr(exc, 'response', None)
        status = getattr(exc, 'status_code', None) or getattr(response, 'status_code', None)
        with self.identity.db() as con:
            if status in (404, 410):
                con.execute('DELETE FROM subscriptions WHERE id=? AND payload=?', (device['id'], device['payload']))
            else:
                delay = min(3600, 60 * 2 ** min(device['failures'], 6))
                con.execute('''UPDATE subscriptions SET failures=failures+1,retry_at=?,error=?
                               WHERE id=? AND payload=?''',
                            (time.time() + delay, delivery_error(exc) + ' Retrying automatically.',
                             device['id'], device['payload']))
