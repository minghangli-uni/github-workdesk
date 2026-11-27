"""Durable Mac alert cards and a launcher for the native panel."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parent / 'macos' / 'NotificationPanel.swift'
MODES = ('persistent', 'brief')
VISIBLE = """
    (SELECT value FROM settings WHERE key='desktop_notifications') = 'true'
    AND (username='' OR username=lower(coalesce(nullif(
        json_extract((SELECT value FROM settings WHERE key='github_username'), '$'), ''),
        (SELECT username FROM notification_monitor WHERE id=1))))
"""
retry_after = 0


def init_db(con):
    con.execute("""CREATE TABLE IF NOT EXISTS mac_alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL,
        title TEXT NOT NULL, detail TEXT NOT NULL, url TEXT NOT NULL,
        mode TEXT NOT NULL
    )""")
    con.execute(f"CREATE VIEW IF NOT EXISTS visible_mac_alerts AS SELECT * FROM mac_alerts WHERE {VISIBLE}")


def enqueue(con, items, username, mode):
    con.executemany('INSERT INTO mac_alerts(username,title,detail,url,mode) VALUES (?,?,?,?,?)',
                    [(username, item['title'][:1000], item['repo'][:260], item['url'], mode)
                     for item in sorted(items, key=lambda item: item['updated_at'])])


def build(folder):
    digest = hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:16]
    version = folder / digest
    version.mkdir(exist_ok=True)
    bundle = version / 'Workdesk Notifications.app'
    executable = Path('Contents/MacOS/workdesk-notifications')
    binary = bundle / executable
    if not binary.is_file():
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            staged = Path(tmp) / bundle.name
            target = staged / executable
            target.parent.mkdir(parents=True)
            (staged / 'Contents/Info.plist').write_bytes(plistlib.dumps({
                'CFBundleIdentifier': 'local.github-workdesk.alert-window',
                'CFBundleName': 'Workdesk Notifications',
                'CFBundleExecutable': executable.name,
                'CFBundlePackageType': 'APPL',
                'LSUIElement': True,
            }))
            subprocess.run(['/usr/bin/xcrun', 'swiftc', str(SOURCE), '-o', str(target),
                            '-module-cache-path', str(folder / 'module-cache'), '-lsqlite3'],
                           check=True, capture_output=True, timeout=90)
            os.replace(staged, bundle)
    return binary


def show_pending(db_conn):
    """Only one panel per database, shared by the server and scheduled checks."""
    global retry_after
    if time.monotonic() < retry_after:
        return
    try:
        import fcntl
        with closing(db_conn()) as con:
            if not con.execute('SELECT 1 FROM visible_mac_alerts LIMIT 1').fetchone():
                return
            database = Path(con.execute('PRAGMA database_list').fetchone()['file'])
        folder = database.parent / 'notification-panel'
        folder.mkdir(mode=0o700, exist_ok=True)
        with (folder / 'panel.lock').open('ab') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            try:
                subprocess.Popen([str(build(folder)), str(database)], start_new_session=True,
                                 pass_fds=(lock.fileno(),), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                (folder / 'error.txt').unlink(missing_ok=True)
            except (OSError, subprocess.SubprocessError):
                retry_after = time.monotonic() + 300
                (folder / 'error.txt').write_text(
                    'Could not start the Mac notification window. Check that the Xcode Command Line Tools are installed and working.')
    except Exception as exc:
        # A desktop delivery problem must never block GitHub polling or the inbox.
        retry_after = time.monotonic() + 300
        print(f'Workdesk notification window: {exc}', file=sys.stderr)


def error(folder):
    try:
        return (folder / 'notification-panel' / 'error.txt').read_text()
    except OSError:
        return ''
