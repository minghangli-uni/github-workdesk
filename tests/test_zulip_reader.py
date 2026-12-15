from base64 import b64encode
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from src.workdesk import app
from src.workdesk.zulip import reader as zulip_reader


LOGIN = {'site': 'https://team.example.test/', 'email': 'owner@example.test', 'key': 'fixture-key'}
PROFILE = {'result': 'success', 'user_id': 7, 'full_name': 'Example Owner', 'is_bot': False}


class TestZulipReader(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.reader = zulip_reader.Reader(lambda: Path(folder.name))

    def test_credentials_are_origin_bound_and_connection_is_optional(self):
        self.assertEqual(self.reader.settings(), {'connection': None})
        self.assertFalse(self.reader.path.exists())
        for address in ('http://team.example.test', 'https://user@team.example.test',
                        'https://team.example.test/path', 'https://team.example.test/#settings',
                        'https://team.example.test\\other.example.test'):
            with self.subTest(address=address), self.assertRaises(zulip_reader.ZulipError):
                self.reader.connect({**LOGIN, 'site': address})
        with patch.object(zulip_reader, 'build_opener') as opener:
            opened = opener.return_value.open
            opened.return_value = io.BytesIO(json.dumps(PROFILE).encode())
            connection = self.reader.connect(LOGIN)['connection']
            request = opened.call_args.args[0]
            self.assertEqual(request.get_method(), 'GET')
            self.assertEqual(request.full_url, 'https://team.example.test/api/v1/users/me')
            self.assertEqual(request.get_header('Authorization'), 'Basic ' + b64encode(b'owner@example.test:fixture-key').decode())
            self.assertIsInstance(opener.call_args.args[0], zulip_reader.NoRedirects)
        self.assertEqual(connection['name'], 'Example Owner')
        self.assertNotIn(LOGIN['key'], json.dumps(self.reader.settings()))
        if os.name == 'posix':
            self.assertEqual(self.reader.path.stat().st_mode & 0o077, 0)
        self.assertEqual(self.reader.disconnect({'connection': connection['id']}), {'connection': None})
        self.assertFalse(self.reader.path.exists())

    def test_message_search_pages_back_without_repeating_the_anchor(self):
        private = {'id': 21, 'type': 'private', 'sender_full_name': 'Example Owner', 'timestamp': 1234,
                   'display_recipient': [{'id': 7, 'full_name': 'Example Owner'}, {'id': 8, 'full_name': 'Example Peer'}],
                   'content': '<b>literal</b>'}
        message = {**private, 'id': 17, 'content': 'Earlier note'}
        with patch.object(zulip_reader, 'get_json', side_effect=[PROFILE,
                {'messages': [message, private], 'found_oldest': False},
                {'messages': [{**private, 'id': 8}, message], 'found_oldest': True, 'history_limited': True}]) as get:
            connection = self.reader.connect(LOGIN)['connection']['id']
            search = {'connection': connection, 'scope': 'direct', 'query': 'release plan'}
            first = self.reader.messages(search)
            next_page = self.reader.messages({**search, 'before': first['next_before']})
        self.assertEqual([m['id'] for m in first['messages']], [21, 17])
        self.assertEqual(first['messages'][0]['conversation'], 'Example Peer')
        self.assertEqual(first['messages'][0]['content'], '<b>literal</b>')
        self.assertEqual(first['messages'][0]['url'], 'https://team.example.test/#narrow/dm/8/near/21')
        self.assertEqual([m['id'] for m in next_page['messages']], [8])
        self.assertIsNone(next_page['next_before'])
        self.assertTrue(next_page['history_limited'])
        _, route, query = get.call_args.args
        self.assertEqual(route, 'messages')
        self.assertEqual(query['anchor'], 17)
        self.assertEqual(query['apply_markdown'], 'false')
        self.assertEqual(json.loads(query['narrow']), [
            {'operator': 'is', 'operand': 'private'}, {'operator': 'search', 'operand': 'release plan'},
        ])

    def test_rejected_search_filters_are_reported_as_a_bad_request(self):
        with patch.object(zulip_reader, 'build_opener') as opener:
            error = HTTPError(LOGIN['site'], 400, 'Bad Request', {}, io.BytesIO())
            opener.return_value.open.side_effect = error
            with self.assertRaises(zulip_reader.ZulipError) as exc:
                zulip_reader.get_json(LOGIN, 'messages', {'anchor': 'newest'})
        self.assertEqual(exc.exception.status, 400)
        self.assertIn('search filters', str(exc.exception))

    def test_timeout_has_a_distinct_error_from_a_connection_failure(self):
        with patch.object(zulip_reader, 'build_opener') as opener:
            for cause in (TimeoutError(), URLError(TimeoutError()), HTTPError(LOGIN['site'], 504, '', {}, io.BytesIO())):
                with self.subTest(cause=type(cause).__name__), self.assertRaises(zulip_reader.ZulipError) as error:
                    opener.return_value.open.side_effect = cause
                    zulip_reader.get_json(LOGIN, 'messages', {'anchor': 'newest'})
                self.assertEqual(error.exception.status, 504)
                self.assertEqual(str(error.exception), zulip_reader.TIMEOUT_MESSAGE)

    def test_failed_verification_leaves_no_saved_key(self):
        with patch.object(zulip_reader, 'build_opener') as opener:
            opener.return_value.open.side_effect = HTTPError(LOGIN['site'], 302, 'Redirect', {}, io.BytesIO())
            with self.assertRaises(zulip_reader.ZulipError) as error:
                self.reader.connect(LOGIN)
        self.assertEqual(error.exception.status, 502)
        self.assertFalse(self.reader.path.exists())

    def test_messages_reject_a_connection_that_changed_during_fetch(self):
        with patch.object(zulip_reader, 'get_json', return_value=PROFILE):
            connection = self.reader.connect(LOGIN)['connection']['id']

        def reply(*_):
            self.reader.disconnect({'connection': connection})
            return {'messages': [{'id': 7, 'content': 'Old account'}]}

        with patch.object(zulip_reader, 'get_json', side_effect=reply):
            with self.assertRaises(zulip_reader.ZulipError) as error:
                self.reader.messages({'connection': connection})
        self.assertEqual(error.exception.status, 409)

    def test_http_routes_require_local_browser_and_exclude_credentials_from_exports(self):
        with patch.dict(os.environ, {'WORKDESK_DATA_DIR': str(self.reader.path.parent)}):
            app.init_db()
        server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def request(method, path, headers=None, body=None):
            with closing(HTTPConnection('127.0.0.1', server.server_port, timeout=5)) as client:
                client.request(method, path, json.dumps(body) if body is not None else None,
                               {'Content-Type': 'application/json', **(headers or {})})
                response = client.getresponse()
                self.assertEqual(response.getheader('Cache-Control'), 'no-store')
                return response.status, response.read()

        origin = {'Origin': f'http://127.0.0.1:{server.server_port}'}
        with patch.object(zulip_reader, 'get_json', return_value=PROFILE) as upstream, \
                patch.dict(os.environ, {'WORKDESK_DATA_DIR': str(self.reader.path.parent)}):
            self.assertEqual(request('POST', '/api/zulip/connect', {'Origin': 'https://elsewhere.example'}, LOGIN)[0], 403)
            upstream.assert_not_called()
            status, connected = request('POST', '/api/zulip/connect', origin, LOGIN)
            self.assertEqual(status, 200)
            self.assertNotIn(LOGIN['key'].encode(), connected)
            self.assertEqual(request('GET', '/api/zulip/settings', {'Sec-Fetch-Site': 'cross-site'})[0], 403)
            source = {'connection': json.loads(connected)['connection']['id'],
                      'site': LOGIN['site'].rstrip('/'), 'id': 21}
            self.assertEqual(request('GET', '/api/zulip/mentions', {'Sec-Fetch-Site': 'cross-site'})[0], 403)
            self.assertEqual(request('POST', '/api/zulip/mentions/settings', origin,
                                     {'connection': source['connection'], 'enabled': False})[0], 200)
            status, summary = request('GET', '/api/zulip/mentions')
            self.assertEqual(status, 200)
            self.assertFalse(json.loads(summary)['enabled'])
            self.assertNotIn(LOGIN['key'].encode(), summary)
            self.assertEqual(request('POST', '/api/zulip/mentions/read', origin,
                                     {'connection': 'different', 'ids': [21]})[0], 409)
            upstream.reset_mock()
            self.assertEqual(request('POST', '/api/zulip/message', {'Origin': 'https://elsewhere.example'}, source)[0], 403)
            self.assertEqual(request('POST', '/api/zulip/message', origin, {**source, 'site': 'https://other.example.test'})[0], 409)
            upstream.assert_not_called()
            original = ' **Unchanged**\nSecond line  '
            upstream.return_value = {'message': {'id': 21, 'content': original}}
            status, body = request('POST', '/api/zulip/message', origin, source)
            self.assertEqual((status, json.loads(body)), (200, {'content': original}))
            self.assertEqual(upstream.call_args.args[1:], ('messages/21', {'apply_markdown': 'false'}))
            upstream.return_value = {'message': {'id': 22, 'content': 'Unrelated'}}
            self.assertEqual(request('POST', '/api/zulip/message', origin, source)[0], 502)
            for path in ('/api/dashboard', '/api/export', '/api/backup'):
                response_status, data = request('GET', path)
                self.assertEqual(response_status, 200)
                self.assertNotIn(LOGIN['key'].encode(), data)
