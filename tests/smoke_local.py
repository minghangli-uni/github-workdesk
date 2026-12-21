"""Exercise the public local launcher with an isolated workspace."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from src.workdesk import app


ROOT = Path(__file__).resolve().parents[1]
STARTUP_TIMEOUT = 60


def fetch(port, route, payload=None, headers=None):
    with closing(HTTPConnection('127.0.0.1', port, timeout=2)) as connection:
        if payload is None:
            connection.request('GET', route, headers=headers or {})
        else:
            connection.request('POST', route, json.dumps(payload), {'Content-Type': 'application/json', **(headers or {})})
        response = connection.getresponse()
        return response.status, response.read()


@contextmanager
def running_workdesk(folder, env):
    with closing(socket.socket()) as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    with (folder / 'workdesk.log').open('w+', encoding='utf-8') as log:
        server = subprocess.Popen(
            [sys.executable, str(ROOT / 'app.py'), '--port', str(port), '--no-browser'],
            cwd=folder, env=env, stdout=log, stderr=log,
        )
        try:
            deadline = time.monotonic() + STARTUP_TIMEOUT
            last_error = None
            while server.poll() is None and time.monotonic() < deadline:
                try:
                    status, body = fetch(port, '/')
                except (OSError, HTTPException) as error:
                    last_error = error
                    time.sleep(0.1)
                    continue
                if status == 200 and b'<title>GitHub Workdesk</title>' in body:
                    break
                raise AssertionError(f'Unexpected dashboard response: HTTP {status}')
            else:
                log.seek(0)
                raise AssertionError(f'Workdesk did not start on loopback. Last error: {last_error}\n{log.read()}')
            yield port
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)


class TestLocalSmoke(unittest.TestCase):
    def test_dashboard_task_persistence_and_backup(self):
        with tempfile.TemporaryDirectory(prefix='workdesk-smoke-') as directory:
            folder = Path(directory)
            data_dir = folder / 'workspace'
            with patch.dict(os.environ, {'WORKDESK_DATA_DIR': str(data_dir)}):
                app.init_db()
                with closing(app.db_conn()) as db, db:
                    db.execute("UPDATE settings SET value='false' WHERE key='notifications_enabled'")

            env = {**os.environ, 'WORKDESK_DATA_DIR': str(data_dir), 'PYTHONUTF8': '1'}
            for key in ('GH_TOKEN', 'GITHUB_TOKEN', 'PYTHONPATH'):
                env.pop(key, None)

            title = 'Cross-platform smoke test task'
            with running_workdesk(folder, env) as port:
                duplicate = subprocess.run(
                    [sys.executable, str(ROOT / 'app.py'), '--port', str(port), '--no-browser'],
                    cwd=folder, env=env, capture_output=True, text=True, encoding='utf-8', timeout=STARTUP_TIMEOUT,
                )
                self.assertEqual(duplicate.returncode, 0, duplicate.stderr)
                self.assertIn(f'already running at http://127.0.0.1:{port}/', duplicate.stdout)
                status, script = fetch(port, '/static/app.js')
                self.assertEqual(status, 200)
                self.assertIn(b'function render', script)
                status, body = fetch(port, '/api/dashboard', headers={'Host': 'workdesk.example.test'})
                self.assertEqual(status, 403, body)
                for headers in (
                    {'Origin': 'https://other.example.test'},
                    {'Sec-Fetch-Site': 'cross-site'},
                    {'Content-Type': 'text/plain'},
                ):
                    status, body = fetch(port, '/api/tasks', {'title': 'Rejected task'}, headers)
                    self.assertEqual(status, 400, body)
                status, body = fetch(port, '/api/tasks', {'title': title})
                self.assertEqual(status, 201, body)
                task_id = json.loads(body)['id']

            with running_workdesk(folder, env) as port:
                status, body = fetch(port, '/api/dashboard')
                self.assertEqual(status, 200, body)
                saved = {task['id']: task['title'] for task in json.loads(body)['tasks']}
                self.assertEqual(saved, {task_id: title})

            result = subprocess.run(
                [sys.executable, str(ROOT / 'app.py'), 'backup'],
                cwd=folder, env=env, capture_output=True, text=True, encoding='utf-8', timeout=STARTUP_TIMEOUT,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            backup = Path(json.loads(result.stdout)['path'])
            self.assertEqual(backup.parent.resolve(), (data_dir / 'backups').resolve())
            self.assertTrue(backup.is_file())
            with closing(sqlite3.connect(backup)) as db:
                self.assertEqual(db.execute('PRAGMA quick_check').fetchone(), ('ok',))
                self.assertEqual(db.execute('SELECT title FROM tasks WHERE id=?', (task_id,)).fetchone(), (title,))
