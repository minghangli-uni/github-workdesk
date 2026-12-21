import errno
import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from unittest.mock import patch

from src.workdesk import app


class TestLauncher(unittest.TestCase):
    def test_repeated_launch_prefers_mac_tab_and_skips_initialization(self):
        url = 'http://127.0.0.1:9123/'
        with patch.object(sys, 'argv', ['app.py', '--port', '9123']), \
                patch.object(sys, 'platform', 'darwin'), \
                patch.object(app, 'LocalServer', side_effect=OSError(errno.EADDRINUSE, 'busy')), \
                patch.object(app, 'workdesk_running', return_value=True) as probe, \
                patch.object(app, 'init_db') as init, \
                patch.object(app.mac_alerts, 'open_web_link') as reuse, \
                patch.object(app.webbrowser, 'open') as browser, redirect_stdout(io.StringIO()):
            self.assertEqual(app.main(), 0)
            probe.assert_called_once_with(9123)
            reuse.assert_called_once_with(app.default_data_dir(), url)
            browser.assert_not_called()
            reuse.side_effect = RuntimeError('No browser helper')
            self.assertEqual(app.main(), 0)
            browser.assert_called_once_with(url)
            sys.argv.append('--no-browser')
            self.assertEqual(app.main(), 0)
            self.assertEqual(reuse.call_count, 2)
            self.assertEqual(browser.call_count, 1)
            init.assert_not_called()

    def test_other_listeners_do_not_open_a_browser(self):
        with patch.object(sys, 'argv', ['app.py']), \
                patch.object(app, 'LocalServer', side_effect=OSError(errno.EADDRINUSE, 'busy')), \
                patch.object(app, 'HTTPConnection') as connection, \
                patch.object(app.mac_alerts, 'open_web_link') as reuse, \
                patch.object(app.webbrowser, 'open') as browser:
            response = connection.return_value.getresponse.return_value.__enter__.return_value
            response.headers = Message()
            response.headers['Content-Type'] = 'application/json'
            for status, server, body in [
                (200, 'Other/1.0', b'{"ok": true}'),
                (302, app.Handler.server_version, b'{"ok": true}'),
                (200, app.Handler.server_version, b'invalid'),
                (200, app.Handler.server_version, b'{"ok": false}'),
                (200, app.Handler.server_version, TimeoutError()),
            ]:
                with self.subTest(status=status, server=server, body=body), redirect_stderr(io.StringIO()) as err:
                    response.status = status
                    response.getheader.return_value = server
                    response.read.side_effect = [body]
                    self.assertEqual(app.main(), 1)
                    self.assertIn('Port 8765 is in use', err.getvalue())
                    self.assertIn('--port 8767', err.getvalue())
            reuse.assert_not_called()
            browser.assert_not_called()

    def test_other_bind_errors_do_not_trigger_reuse(self):
        with patch.object(sys, 'argv', ['app.py']), patch.object(app, 'workdesk_running') as probe, \
                patch.object(app, 'LocalServer', side_effect=PermissionError(errno.EACCES, 'denied')):
            with self.assertRaises(PermissionError):
                app.main()
            probe.assert_not_called()
