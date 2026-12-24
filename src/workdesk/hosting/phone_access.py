"""Private HTTPS access through Tailscale Serve; all work remains in the local DB.

The second listener is loopback-only. Serve supplies the authenticated identity;
only the Mac owner's untagged devices are accepted, with strict write origins.
This module never enables Funnel or changes another service's Serve mapping.
"""
from email.header import decode_header, make_header
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
from urllib.parse import parse_qs, urlparse

from .. import PROJECT_ROOT
from ..ai.assistant import AIError
from . import login_start, phone_push

GATEWAY_PORT = 8766
HTTPS_PORT = 8443
TARGET = f'http://127.0.0.1:{GATEWAY_PORT}'


class PhoneServer(ThreadingHTTPServer):
    # Serve can forward an entire page of parallel HTTP/2 requests as separate
    # loopback connections. The default backlog of five drops some on macOS.
    request_queue_size = 128


def find_cli():
    candidates = [shutil.which('tailscale'), '/usr/local/bin/tailscale',
                  '/opt/homebrew/bin/tailscale',
                  '/Applications/Tailscale.app/Contents/MacOS/Tailscale',
                  str(Path.home() / 'Applications/Tailscale.app/Contents/MacOS/Tailscale')]
    return next((p for p in candidates if p and os.path.isfile(p) and os.access(p, os.X_OK)), None)


def run_cli(*args):
    cli = find_cli()
    if not cli:
        raise ValueError('Install Tailscale on this Mac, open it and sign in, then try again.')
    try:
        # Force CLI mode even when Workdesk was started without a terminal.
        result = subprocess.run([cli, *args], capture_output=True, text=True, timeout=15,
                                env={**os.environ, 'TAILSCALE_BE_CLI': '1'})
    except subprocess.TimeoutExpired:
        raise ValueError('Tailscale did not finish. Open Tailscale, confirm it is connected, and enable HTTPS certificates in its DNS settings. Then retry.') from None
    if result.returncode:
        raise ValueError('Tailscale could not complete setup. Check that it is connected and HTTPS certificates are enabled in its DNS settings.')
    try:
        return json.loads(result.stdout) if '--json' in args else None
    except json.JSONDecodeError:
        raise ValueError('Tailscale returned an unreadable status. Update Tailscale and retry.') from None


def valid_config(config):
    if not isinstance(config, dict) or config.get('enabled') is not True:
        return False
    host = config.get('host', '')
    owner = config.get('owner', '')
    return (isinstance(host, str) and len(host) <= 253
            and re.fullmatch(r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+\.ts\.net', host)
            and isinstance(owner, str) and 0 < len(owner) <= 320
            and not any(ord(c) < 32 for c in owner))


def current_identity():
    status = run_cli('status', '--json')
    if status.get('BackendState') == 'Stopped':
        raise ValueError('Tailscale is off on this Mac. Connect it to restore your existing phone address.')
    if status.get('BackendState') != 'Running':
        raise ValueError('Open Tailscale on this Mac, sign in and connect, then retry.')
    device = status.get('Self') or {}
    user = (status.get('User') or {}).get(str(device.get('UserID')), {})
    config = {'enabled': True, 'host': device.get('DNSName', '').rstrip('.').lower(),
              'owner': user.get('LoginName', '')}
    if device.get('Tags') or not valid_config(config):
        raise ValueError('Use a Mac signed in to your own Tailscale account with MagicDNS enabled. Tagged devices are not supported.')
    return config


def authority(config):
    return f'{config["host"]}:{HTTPS_PORT}'


def port_configs(config):
    yield config
    for foreground in (config.get('Foreground') or {}).values():
        yield from port_configs(foreground)


def mapping_matches(serve, config):
    host = authority(config)
    return (serve.get('TCP', {}).get(str(HTTPS_PORT)) == {'HTTPS': True}
            and serve.get('Web', {}).get(host) == {'Handlers': {'/': {'Proxy': TARGET}}}
            and {h for h in serve.get('Web', {}) if h.endswith(f':{HTTPS_PORT}')} == {host}
            and not any(enabled for h, enabled in serve.get('AllowFunnel', {}).items() if h.endswith(f':{HTTPS_PORT}'))
            and not any(str(HTTPS_PORT) in c.get('TCP', {}) or
                        any(h.endswith(f':{HTTPS_PORT}') for h in c.get('Web', {}))
                        for c in list(port_configs(serve))[1:]))


def port_used(serve):
    return any(str(HTTPS_PORT) in c.get('TCP', {}) or
               any(h.endswith(f':{HTTPS_PORT}') for h in c.get('Web', {}))
               or any(enabled for h, enabled in c.get('AllowFunnel', {}).items() if h.endswith(f':{HTTPS_PORT}'))
               for c in port_configs(serve))


def asset_version(data):
    return hashlib.sha256(data).hexdigest()[:16]


def phone_index(body):
    # Only rewrite assets referenced by the packaged index, never a request path.
    def version(match):
        data = (PROJECT_ROOT / 'static' / match[1].decode()).read_bytes()
        return match[0] + b'?v=' + asset_version(data).encode()

    body = re.sub(rb'/static/((?:vendor/)?[a-zA-Z0-9.-]+\.(?:css|js))(?=")', version, body)
    return body.replace(b'</head>', b'<link rel="manifest" href="/manifest.webmanifest"></head>')


def accepts_gzip(value):
    for encoding in value.lower().split(','):
        match = re.fullmatch(r'gzip(?:\s*;\s*q\s*=\s*([01](?:\.\d{0,3})?))?', encoding.strip())
        if match:
            return 0 < float(match[1] or '1') <= 1
    return False


def gateway_handler(api, access):
    class PhoneHandler(api, BaseHTTPRequestHandler):
        local_storage = True

        def setup(self):
            super().setup()
            self.connection.settimeout(20)

        def allowed_host(self):
            config = access.config
            if not config or not access.verified or self.client_address[0] != '127.0.0.1':
                return False
            hosts = self.headers.get_all('Host', [])
            identities = self.headers.get_all('Tailscale-User-Login', [])
            if len(hosts) != 1 or hosts[0].lower() != authority(config) or len(identities) != 1:
                return False
            try:
                login = str(make_header(decode_header(identities[0])))
            except (ValueError, LookupError, UnicodeError):
                return False
            return login == config['owner']

        def end_headers(self):
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Content-Security-Policy', "frame-ancestors 'none'")
            self.send_header('Referrer-Policy', 'same-origin')
            super().end_headers()

        def serve_static(self, file_name, content_type):
            # The API routes supply only allowlisted package files.
            body = (PROJECT_ROOT / 'static' / file_name).read_bytes()
            cache = 'no-cache'
            if file_name == 'index.html':
                body = phone_index(body)
            elif file_name.endswith(('.js', '.css')) and file_name != 'sw.js':
                if parse_qs(urlparse(self.path).query).get('v') == [asset_version(body)]:
                    cache = 'private, max-age=31536000, immutable'
            return self.send_content(body, content_type, cache)

        def send_content(self, body, content_type, cache, code=200, headers=None):
            headers = dict(headers or {})
            compressible = (content_type.startswith('text/') or
                            urlparse(self.path).path in ('/api/dashboard', '/api/notifications'))
            if self.command == 'GET' and code == 200 and len(body) > 1024 and compressible:
                headers['Vary'] = 'Accept-Encoding'
                if accepts_gzip(self.headers.get('Accept-Encoding', '')):
                    body = gzip.compress(body, compresslevel=1)
                    headers['Content-Encoding'] = 'gzip'
            return super().send_content(body, content_type, cache, code, headers)

        def send_json(self, data, code=200):
            if isinstance(data, dict) and 'tasks' in data and 'settings' in data:
                config = access.config
                if not config or not self.allowed_host():
                    return super().send_json({'error': 'Phone access is unavailable.'}, 403)
                data = {**data, 'phone_access': {'remote': True, 'url': f'https://{authority(config)}',
                                                 'chat': access.chat_enabled, 'push': access.push_status()}}
            return super().send_json(data, code)

        def read_payload(self):
            config = access.config
            if not config:
                raise ValueError('Phone access is unavailable.')
            origin = f'https://{authority(config)}'
            if (self.headers.get_all('Origin', []) != [origin]
                    or self.headers.get('Sec-Fetch-Site', 'same-origin') != 'same-origin'):
                raise ValueError('Open Workdesk from your private HTTPS address before saving changes.')
            if self.headers.get_content_type() != 'application/json':
                raise ValueError('JSON requests are required.')
            lengths = self.headers.get_all('Content-Length', [])
            if self.headers.get('Transfer-Encoding') or len(lengths) != 1:
                raise ValueError('A single Content-Length is required.')
            size = int(lengths[0])
            if not 0 <= size <= 256 * 1024:
                raise ValueError('Request body too large or invalid.')
            data = json.loads(self.rfile.read(size) or b'{}')
            if not isinstance(data, dict):
                raise ValueError('A JSON object is required.')
            return data

        def phone_chat(self, path, *, post=False):
            if not access.chat_enabled or not access.chat:
                return self.send_json({'error': 'Phone chat is disabled on the Mac.'}, 403)
            if self.headers.get('Sec-Fetch-Site', 'same-origin') != 'same-origin':
                return self.send_json({'error': 'Use the private Workdesk page.'}, 403)
            try:
                payload = self.read_payload() if post else None
                query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
                if not self.allowed_host() or not access.chat_enabled:
                    return self.send_json({'error': 'Phone access changed.'}, 403)
                result = access.chat(path, query, payload)
                if not self.allowed_host() or not access.chat_enabled:
                    return self.send_json({'error': 'Phone access changed.'}, 403)
                return self.send_json(result)
            except AIError as exc:
                return self.send_json({'error': str(exc)}, exc.status)
            except Exception as exc:
                return self.handle_error(exc)

        def log_message(self, fmt, *args):
            if not self.path.startswith('/api/ai/'):
                super().log_message(fmt, *args)

        def do_GET(self):
            if access.config and not access.verified:
                return self.send_json({'error': 'Waiting for the private connection.'}, 503)
            if not self.allowed_host():
                return self.send_json({'error': 'Connect Tailscale on this device using the same account as your Mac.'}, 403)
            extra = {'/manifest.webmanifest': ('manifest.webmanifest', 'application/manifest+json'),
                     '/sw.js': ('sw.js', 'text/javascript'),
                     '/static/offline.html': ('offline.html', 'text/html; charset=utf-8'),
                     '/static/offline.js': ('offline.js', 'text/javascript; charset=utf-8')}
            path = urlparse(self.path).path
            if path in ('/api/ai/phone-model', '/api/ai/chats', '/api/ai/prompts'):
                return self.phone_chat(path)
            if path in extra:
                return self.serve_static(*extra[path])
            return super().do_GET()

        def do_POST(self):
            if not self.allowed_host():
                return self.send_json({'error': 'Your Tailscale account is required.'}, 403)
            path = urlparse(self.path).path
            if path in ('/api/ai/chat', '/api/ai/chat/interrupt'):
                return self.phone_chat(path, post=True)
            if path.startswith('/api/push/'):
                try:
                    payload = self.read_payload()
                    push = access.push
                    if not push or not self.allowed_host():
                        return self.send_json({'error': 'Phone notifications are unavailable on this Mac.'}, 503)
                    if path == '/api/push/subscribe':
                        with access.lock:
                            if push is not access.push or not self.allowed_host():
                                return self.send_json({'error': 'Phone access changed.'}, 403)
                            push.subscribe(payload, 'private')
                    elif path == '/api/push/unsubscribe':
                        push.unsubscribe(payload.get('endpoint'))
                    elif path in ('/api/push/status', '/api/push/test'):
                        return self.send_json(push.device(payload.get('endpoint'), test=path.endswith('/test')))
                    else:
                        return self.send_json({'error': 'Not found.'}, 404)
                    return self.send_json({'ok': True})
                except ValueError as exc:
                    return self.send_json({'error': str(exc)}, 400)
                except Exception as exc:
                    return self.handle_error(exc)
            if urlparse(self.path).path in {'/api/phone-access', '/api/open-data-folder',
                                           '/api/notification-watcher', '/api/reminder'}:
                return self.send_json({'error': 'Manage this setting from Workdesk on your Mac.'}, 403)
            return super().do_POST()

    return PhoneHandler


class Access:
    def __init__(self, data_dir, api, db_conn=None, chat=None):
        self.data_dir = data_dir
        self.db_conn = db_conn
        self.chat = chat
        self.chat_enabled = False
        self.push = None
        self.push_error = ''
        self.api = api
        self.config = None
        self.server = None
        self.lock = threading.Lock()
        self.message = ''
        self.verified = False

    @property
    def config_path(self):
        return self.data_dir() / 'phone-access.json'

    def save_config(self, value):
        folder = self.data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix='.phone-access-', dir=folder)
        try:
            with os.fdopen(fd, 'w') as out:
                json.dump(value, out)
                out.flush()
                os.fsync(out.fileno())
            os.replace(name, self.config_path)
        finally:
            Path(name).unlink(missing_ok=True)

    def start_gateway(self):
        if not self.server:
            server = PhoneServer(('127.0.0.1', GATEWAY_PORT), gateway_handler(self.api, self))
            self.server = server
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def start(self):
        try:
            if self.config_path.exists():
                config = json.loads(self.config_path.read_text())
                if config.get('enabled'):
                    if not valid_config(config):
                        raise ValueError('Saved phone setup is invalid. Disable and enable phone access again.')
                    self.chat_enabled = config.pop('chat', False) is True
                    self.config = config
                    self.message = 'Checking your saved private address…'
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            self.message = f'Phone access needs attention: {exc}'

    def close(self):
        self.verified = False
        self.chat_enabled = False
        self.config = None
        self.push = None
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def info(self):
        push = self.push_status()
        return {'enabled': bool(self.config), 'installed': bool(find_cli()),
                'chat': self.chat_enabled,
                'start_at_login': login_start.path().is_file(),
                'push_error': ' '.join(push['errors']), 'push_devices': push.get('devices', 0),
                'verified': self.verified, 'message': self.message,
                'url': f'https://{authority(self.config)}' if self.config else None}

    def setup_push(self):
        if self.push or not self.db_conn:
            return
        try:
            self.push = phone_push.create(self.data_dir(), self.config, self.db_conn, 'https://' + authority(self.config))
            self.push_error = ''
        except ImportError:
            self.push_error = 'Install requirements-phone.txt in the Workdesk environment and restart to enable phone alerts.'
        except Exception:
            self.push_error = 'Phone notifications could not start. Check the local device store.'

    def push_status(self):
        try:
            result = self.push.status() if self.push else {'errors': [], 'public_key': None}
            if self.push_error:
                result['errors'].append(self.push_error)
            return result
        except Exception:
            return {'errors': ['Phone notification storage is unavailable.'], 'public_key': None}

    def monitor(self, stop):
        tick = 0
        while not stop.is_set():
            if self.config and (not self.verified or tick % 6 == 0):
                try:
                    self.change('check')
                except ValueError:
                    pass
            if self.verified and self.push:
                try:
                    self.push.flush()
                    self.push_error = ''
                except Exception:
                    self.push_error = 'Phone notification delivery failed. Retrying automatically.'
            tick += 1
            stop.wait(10)

    def change(self, action):
        if action not in ('enable', 'disable', 'check', 'repair', 'enable-chat', 'disable-chat'):
            raise ValueError('Unknown phone access action.')
        with self.lock:
            if action in ('enable-chat', 'disable-chat'):
                enabled = action == 'enable-chat'
                if not self.config or (enabled and (not self.verified or not self.chat)):
                    raise ValueError('Verify your private phone connection first.')
                self.save_config({**self.config, 'chat': enabled})
                self.chat_enabled = enabled
                return self.info()
            if action == 'disable':
                old = self.config
                # Persist revocation first; old identities stop being accepted immediately.
                self.save_config({'enabled': False})
                self.verified = False
                self.close()
                self.push_error = ''
                self.message = 'Phone access is off. Your saved work is still on this Mac.'
                if old:
                    phone_push.revoke(self.data_dir(), old, 'https://' + authority(old))
                    try:
                        serve = run_cli('serve', 'status', '--json') or {}
                        if mapping_matches(serve, old):
                            run_cli('serve', f'--https={HTTPS_PORT}', 'off')
                    except (OSError, ValueError):
                        self.message += ' The private Tailscale route could not be removed, but Workdesk access is blocked.'
                return self.info()
            try:
                created_route = False
                if action == 'repair' and not self.config:
                    raise ValueError('Enable phone access first.')
                config = current_identity()
                serve = run_cli('serve', 'status', '--json') or {}
                if action == 'check':
                    if self.config and config != self.config:
                        raise ValueError('Your Tailscale account or Mac address changed. Disable phone access and enable it again.')
                    if self.config and not mapping_matches(serve, config):
                        raise ValueError('The private Tailscale route is missing or changed. Choose Repair connection to restore an unused route.')
                    if self.config:
                        self.start_gateway()
                    self.verified = bool(self.config and self.server)
                    self.message = 'Private connection is configured. Open the address on your phone to test it.' if self.verified else 'Tailscale is connected. You can now enable phone access.'
                else:
                    if self.config and config != self.config:
                        raise ValueError('Disable phone access before switching Tailscale accounts or addresses.')
                    if port_used(serve) and not (self.config == config and mapping_matches(serve, config)):
                        raise ValueError('Tailscale port 8443 is already in use. Remove that mapping in Tailscale or use another Mac; Workdesk left it unchanged.')
                    self.start_gateway()
                    # Reject every request until Serve is private, verified and saved.
                    created_route = not port_used(serve)
                    if created_route:
                        run_cli('serve', '--bg', f'--https={HTTPS_PORT}', '--yes', TARGET)
                    if not mapping_matches(run_cli('serve', 'status', '--json') or {}, config):
                        raise ValueError('Tailscale did not confirm a private HTTPS route. Phone access was not enabled.')
                    self.save_config({**config, 'chat': True} if self.chat_enabled else config)
                    self.config = config
                    self.verified = True
                    self.message = 'Private connection is configured. Open the address on your phone to test it.'
                if self.verified:
                    self.setup_push()
            except (OSError, ValueError, AttributeError, TypeError) as exc:
                self.verified = False
                self.message = str(exc) if isinstance(exc, (OSError, ValueError)) else 'Unexpected Tailscale status. Retrying automatically.'
                if not self.config:
                    self.close()
                    if created_route:
                        try:
                            if mapping_matches(run_cli('serve', 'status', '--json') or {}, config):
                                run_cli('serve', f'--https={HTTPS_PORT}', 'off')
                        except (OSError, ValueError):
                            self.message += ' If retry reports port 8443 in use, remove its route in Tailscale first.'
                raise ValueError(self.message) from None
            return self.info()
