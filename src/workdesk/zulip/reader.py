"""Read an optional personal Zulip account in local Workdesk."""

from base64 import b64encode
from http.client import HTTPException
import ipaddress
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, build_opener
from uuid import uuid4

from ..http_safety import NoRedirects


PAGE_SIZE = 40
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
TIMEOUT_MESSAGE = 'Zulip did not respond in time. Try again or narrow the search to a channel or date range.'
SCOPES = {
    'personal': [],
    'direct': [{'operator': 'is', 'operand': 'private'}],
    'channels': [{'operator': 'is', 'operand': 'private', 'negated': True}],
    'public': [{'operator': 'channels', 'operand': 'public'}],
}


class ZulipError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def site_origin(value):
    error = 'Enter the HTTPS address of your Zulip organization, such as https://example.zulipchat.com.'
    if not isinstance(value, str) or len(value) > 255:
        raise ZulipError(error)
    try:
        value = value.strip()
        if any(char.isspace() or ord(char) < 32 or char in '\\?#' for char in value):
            raise ValueError
        url = urlsplit(value)
        host, port = url.hostname, url.port
        if (url.scheme != 'https' or not host or url.username is not None
                or url.path not in ('', '/') or port == 0):
            raise ValueError
        if ':' in host:
            host = f'[{ipaddress.IPv6Address(host)}]'
        else:
            host = host.encode('idna').decode('ascii')
            if not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?', host, flags=re.ASCII):
                raise ValueError
    except (ValueError, UnicodeError):
        raise ZulipError(error) from None
    return f'https://{host}' + (f':{port}' if port not in (None, 443) else '')


def get_json(connection, route, params=None):
    url = site_origin(connection['site']) + '/api/v1/' + route
    if params:
        url += '?' + urlencode(params)
    token = b64encode(f"{connection['email']}:{connection['key']}".encode()).decode('ascii')
    request = Request(url, method='GET', headers={
        'Authorization': 'Basic ' + token, 'Accept': 'application/json', 'User-Agent': 'GitHub-Workdesk/1.0',
    })
    try:
        with build_opener(NoRedirects()).open(request, timeout=12) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        code = error.code
        error.close()
        if code in (401, 403):
            raise ZulipError('Zulip denied access. Check the organization, email, API key and account permissions.', code) from None
        if code == 400 and route == 'messages':
            raise ZulipError('Zulip rejected the message search filters. Revise the search and try again.', 400) from None
        if code in (408, 504):
            raise ZulipError(TIMEOUT_MESSAGE, 504) from None
        if code == 429:
            raise ZulipError('Zulip asked Workdesk to slow down. Wait before trying again.', 429) from None
        raise ZulipError('Zulip could not complete this request. Check the organization address and try again.', 502) from None
    except TimeoutError:
        raise ZulipError(TIMEOUT_MESSAGE, 504) from None
    except (URLError, OSError, ValueError, HTTPException) as error:
        if isinstance(getattr(error, 'reason', None), TimeoutError):
            raise ZulipError(TIMEOUT_MESSAGE, 504) from None
        raise ZulipError('Could not connect to Zulip over HTTPS. Check the organization address and your connection.', 502) from None
    try:
        data = json.loads(raw) if len(raw) <= MAX_RESPONSE_BYTES else None
    except ValueError:
        data = None
    if not isinstance(data, dict) or data.get('result') != 'success':
        raise ZulipError('Zulip returned an unexpected response.', 502)
    return data


def message_id(value):
    return type(value) is int and 0 < value <= 2**53 - 1


def message_url(item, connection):
    message = item['id']
    destination = f'id/{message}'
    if item.get('type') == 'private' and isinstance(item.get('display_recipient'), list):
        ids = {r['id'] for r in item['display_recipient'] if isinstance(r, dict) and message_id(r.get('id'))}
        if ids:
            others = ','.join(map(str, sorted((ids - {connection['user_id']}) or ids)))
            destination = f'dm/{others}/near/{message}'
    elif message_id(item.get('stream_id')) and isinstance(item.get('subject'), str) and item['subject']:
        topic = quote(item['subject'], safe='').replace('.', '%2E').replace('%', '.')
        destination = f'channel/{item["stream_id"]}/topic/{topic}/near/{message}'
    return f'{connection["site"]}/#narrow/{destination}'


def fetch_messages(connection, narrow, *, anchor='newest', before=PAGE_SIZE, after=0, include=False, anchor_date=None,
                   rendered=False):
    params = {'anchor': anchor, 'num_before': before, 'num_after': after,
              'narrow': json.dumps(narrow), 'apply_markdown': 'true' if rendered else 'false',
              'include_anchor': 'true' if include else 'false'}
    if anchor_date:
        params['anchor_date'] = anchor_date
    data = get_json(connection, 'messages', params)
    items = data.get('messages')
    if not isinstance(items, list):
        raise ZulipError('Zulip did not return a message list.', 502)
    return [row for row in items if isinstance(row, dict) and message_id(row.get('id'))], data


def message_for_display(item, connection):
    direct = item.get('type') == 'private'
    recipients = item.get('display_recipient')
    if direct and isinstance(recipients, list):
        names = [r.get('full_name') for r in recipients if isinstance(r, dict)
                 and r.get('id') != connection['user_id'] and isinstance(r.get('full_name'), str)]
        conversation = ', '.join(names) or 'Direct message'
    else:
        conversation = recipients if isinstance(recipients, str) else 'Channel'
    return {'id': item['id'], 'direct': direct, 'conversation': conversation,
            'topic': '' if direct else item.get('subject', ''), 'sender': item.get('sender_full_name', ''),
            'timestamp': item.get('timestamp'), 'content': item.get('content', ''),
            'url': message_url(item, connection)}


class Reader:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.lock = threading.Lock()

    @property
    def path(self):
        return self.data_dir() / 'zulip-connection.json'

    def read(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        except FileNotFoundError:
            return None
        with os.fdopen(fd, encoding='utf-8') as file:
            return json.load(file)

    @staticmethod
    def public_settings(connection):
        return {'connection': {key: connection[key] for key in ('id', 'site', 'email', 'name')} if connection else None}

    def settings(self):
        return self.public_settings(self.read())

    def check_connection(self, expected):
        connection = self.read()
        if not connection or connection['id'] != expected:
            raise ZulipError('The Zulip connection changed. Reopen Zulip or check the connection in Settings.', 409)
        return connection

    def connect(self, payload):
        if self.read():
            raise ZulipError('Disconnect the current Zulip account before connecting another.', 409)
        site = site_origin(payload.get('site'))
        email, key = (payload.get(field) for field in ('email', 'key'))
        if (not isinstance(email, str) or not isinstance(key, str) or len(email) > 254 or len(key) > 256
                or not re.fullmatch(r'[^\s:@]+@[^\s:@]+', email.strip())
                or not re.fullmatch(r'[!-~]+', key.strip())):
            raise ZulipError('Enter your Zulip profile email and personal API key.')
        connection = {'site': site, 'email': email.strip(), 'key': key.strip(), 'id': uuid4().hex}
        profile = get_json(connection, 'users/me')
        if not message_id(profile.get('user_id')) or not isinstance(profile.get('full_name'), str):
            raise ZulipError('Zulip could not verify this account.', 502)
        if profile.get('is_bot'):
            raise ZulipError('Use a personal Zulip API key to open your own message history.')
        connection.update(name=profile['full_name'], user_id=profile['user_id'])
        with self.lock:
            if self.read():
                raise ZulipError('Disconnect the current Zulip account before connecting another.', 409)
            path = self.path
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, temporary = tempfile.mkstemp(prefix='.zulip-', dir=path.parent)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as file:
                    json.dump(connection, file)
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temporary, path)
            finally:
                Path(temporary).unlink(missing_ok=True)
        return self.public_settings(connection)

    def disconnect(self, payload):
        with self.lock:
            if self.read():
                self.check_connection(payload.get('connection'))
                self.path.unlink(missing_ok=True)
        return self.public_settings(None)

    def message(self, payload):
        id_ = payload.get('id')
        if not message_id(id_):
            raise ZulipError('Choose a valid Zulip message.')
        connection = self.check_connection(payload.get('connection'))
        if payload.get('site') != connection['site']:
            raise ZulipError('This source belongs to a different Zulip organization.', 409)
        result = get_json(connection, f'messages/{id_}', {'apply_markdown': 'false'})
        item = result.get('message')
        # Zulip versions before 5.0 return only raw_content.
        content = result.get('raw_content') if 'message' not in result else None
        if isinstance(item, dict) and item.get('id') == id_:
            content = item.get('content')
        if not isinstance(content, str):
            raise ZulipError('Zulip did not return the original message.', 502)
        self.check_connection(connection['id'])
        return {'content': content}

    def messages(self, payload):
        before, scope, query = payload.get('before'), payload.get('scope', 'personal'), payload.get('query', '')
        if (before is not None and not message_id(before)) or not isinstance(scope, str) or scope not in SCOPES:
            raise ZulipError('Choose a valid Zulip message filter.')
        if not isinstance(query, str) or len(query) > 250:
            raise ZulipError('Use a search of 250 characters or fewer.')
        connection = self.check_connection(payload.get('connection'))
        narrow = list(SCOPES[scope])
        if query.strip():
            narrow.append({'operator': 'search', 'operand': query.strip()})
        items, data = fetch_messages(connection, narrow, anchor=before or 'newest')
        # Older Zulip servers can still return the anchor. Exclude it locally too.
        by_id = {m['id']: m for m in items if before is None or m['id'] < before}
        ids = sorted(by_id, reverse=True)
        self.check_connection(connection['id'])
        return {'messages': [message_for_display(by_id[id_], connection) for id_ in ids],
                'next_before': ids[-1] if ids and not data.get('found_oldest') else None,
                'history_limited': data.get('history_limited') is True}
