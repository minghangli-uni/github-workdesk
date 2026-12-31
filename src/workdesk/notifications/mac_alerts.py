"""Durable Mac alert cards and a launcher for the native panel."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

from .. import PROJECT_ROOT
from ..github import visibility


SOURCE = PROJECT_ROOT / 'macos' / 'NotificationPanel.swift'
MODES = ('persistent', 'brief')
DEFAULT_OPACITY = 92
ACTIVE_ACCOUNT = """
    (username='' OR username=lower(coalesce(nullif(
        json_extract((SELECT value FROM settings WHERE key='github_username'), '$'), ''),
        (SELECT username FROM notification_monitor WHERE id=1))))
"""
FOCUS_ENABLED = "(SELECT value FROM settings WHERE key='notification_focus') = 'true'"
VISIBLE = f"""
    (SELECT value FROM settings WHERE key='desktop_notifications') = 'true'
    AND NOT ({FOCUS_ENABLED})
    AND {ACTIVE_ACCOUNT} AND {visibility.ALERT_SCOPE}
"""
retry_after = 0


def init_db(con):
    con.execute("""CREATE TABLE IF NOT EXISTS mac_alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL,
        title TEXT NOT NULL, detail TEXT NOT NULL, url TEXT NOT NULL,
        mode TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '',
        comment_url TEXT NOT NULL DEFAULT '', commit_url TEXT NOT NULL DEFAULT '', activity TEXT NOT NULL DEFAULT ''
    )""")
    # Existing cards have no revision metadata. Keep the cards and leave those fields empty.
    columns = {column[1] for column in con.execute('PRAGMA table_info(mac_alerts)')}
    for column in ('reason', 'kind', 'updated_at', 'comment_url', 'commit_url', 'activity'):
        if column not in columns:
            con.execute(f"ALTER TABLE mac_alerts ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
    if 'focus_number' not in columns:
        # NULL is a regular alert, zero is queued, and positive numbers are replayed.
        con.execute('ALTER TABLE mac_alerts ADD COLUMN focus_number INTEGER')
        con.execute('DROP VIEW IF EXISTS visible_mac_alerts')
    con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES ('notification_focus','false'), ('notification_focus_next','1')")
    con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES ('desktop_alert_opacity',?)",
                (json.dumps(DEFAULT_OPACITY),))
    view = con.execute("SELECT sql FROM sqlite_master WHERE name='visible_mac_alerts'").fetchone()
    if view and visibility.ALERT_SCOPE not in view[0]:
        con.execute('DROP VIEW visible_mac_alerts')
    con.execute(f"CREATE VIEW IF NOT EXISTS visible_mac_alerts AS SELECT * FROM mac_alerts WHERE {VISIBLE}")


def focus_status(con):
    enabled, count = con.execute(f"""
        SELECT {FOCUS_ENABLED}, (SELECT count(*) FROM mac_alerts WHERE focus_number=0 AND {ACTIVE_ACCOUNT} AND {visibility.ALERT_SCOPE})
    """).fetchone()
    return {'enabled': bool(enabled), 'queued': count}


def set_focus(con, enabled):
    if not isinstance(enabled, bool):
        raise ValueError('Focus Mode must be on or off.')
    con.execute('BEGIN IMMEDIATE')
    was_enabled = con.execute(f'SELECT {FOCUS_ENABLED}').fetchone()[0]
    if enabled and not was_enabled:
        con.execute("UPDATE settings SET value='1' WHERE key='notification_focus_next'")
        con.execute('UPDATE mac_alerts SET focus_number=NULL WHERE focus_number > 0')
    con.execute("UPDATE settings SET value=? WHERE key='notification_focus'", (json.dumps(enabled),))
    return focus_status(con)


def enqueue(con, items, username, mode):
    con.executemany(f"""INSERT INTO mac_alerts
                       (username,title,detail,url,mode,reason,kind,updated_at,comment_url,commit_url,activity,focus_number)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,CASE WHEN {FOCUS_ENABLED} OR EXISTS (
                           SELECT 1 FROM mac_alerts WHERE focus_number=0 AND {ACTIVE_ACCOUNT} AND {visibility.ALERT_SCOPE}
                       ) THEN 0 END)""",
                    [(username, item['title'][:1000], item['repo'][:260], item['url'], mode,
                      item.get('reason', ''), item.get('kind', ''), item['updated_at'], item.get('comment_url', ''),
                      item.get('commit_url', ''), item.get('activity', ''))
                     for item in sorted(items, key=lambda item: item['updated_at'])])


def refine_notification(con, item, username, old_reason, reason, comment_url, commit_url, activity):
    con.execute("""UPDATE mac_alerts SET reason=?,comment_url=?,commit_url=?,activity=? WHERE username=? AND
                   url=? AND updated_at=? AND title=? AND reason=?""",
                (reason, comment_url, commit_url, activity, username, item['url'], item['updated_at'], item['title'][:1000], old_reason))


def clear_check_warning(con):
    con.execute("DELETE FROM mac_alerts WHERE username='' AND reason='notification_check_failed'")


def enqueue_check_warning(con, missing_login, updated_at):
    clear_check_warning(con)
    enqueue(con, [{
        'title': 'GitHub sign-in needed' if missing_login else 'GitHub notification checks failed',
        'repo': 'Run gh auth login in Terminal' if missing_login else 'Open Workdesk for check details',
        'url': 'http://127.0.0.1:8765/?view=notifications',
        'reason': 'notification_check_failed',
        'updated_at': updated_at,
    }], '', 'persistent')


def build(folder):
    import fcntl

    digest = hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:16]
    version = folder / digest
    version.mkdir(exist_ok=True)
    bundle = version / 'Workdesk Notifications.app'
    executable = Path('Contents/MacOS/workdesk-notifications')
    binary = bundle / executable
    if binary.is_file():
        return binary
    with (folder / 'build.lock').open('ab') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if binary.is_file():
            return binary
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
                'NSAppleEventsUsageDescription': (
                    'Workdesk checks the URLs of open browser tabs when you click a web link '
                    'so it can open the matching comment or page in a tab you already have.'
                ),
            }))
            subprocess.run(['/usr/bin/xcrun', 'swiftc', str(SOURCE), '-o', str(target),
                            '-module-cache-path', str(folder / 'module-cache'), '-lsqlite3'],
                           check=True, capture_output=True, timeout=90)
            subprocess.run(['/usr/bin/codesign', '--force', '--sign', '-', str(staged)],
                           check=True, capture_output=True, timeout=15)
            os.replace(staged, bundle)
    return binary


def launch(binary, *args, wait=False):
    # LaunchServices starts the app under its own macOS Automation identity.
    command = ['/usr/bin/open', '-gn']
    if wait:
        command.append('-W')
    command.extend(('-a', str(binary.parents[2]), '--args', *args))
    subprocess.run(command, check=True, capture_output=True, timeout=45 if wait else 5)


def open_github_link(data_dir, url):
    open_web_link(data_dir, url, github_only=True)


def open_web_link(data_dir, url, *, github_only=False, zulip_site=None):
    if (not isinstance(url, str) or not 0 < len(url) <= 4096 or '\\' in url
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url)):
        raise ValueError('Choose a valid web link.')
    parsed = urlsplit(url)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.port == 0):
        raise ValueError('Choose an HTTP or HTTPS link without embedded credentials.')
    if github_only and (parsed.scheme != 'https' or parsed.netloc.lower() != 'github.com'):
        raise ValueError('Only HTTPS GitHub links are supported.')
    folder = data_dir / 'notification-panel'
    folder.mkdir(mode=0o700, exist_ok=True)
    try:
        # The desktop search may need a user decision. Do not time out a permission
        # dialog and trigger a second, browser-based attempt from the dashboard.
        if not github_only and zulip_site and url.startswith(zulip_site + '/#narrow/'):
            launch(build(folder), '--open-zulip-link', url)
            return
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            result = Path(tmp) / 'opened'
            command = '--open-github-link' if github_only else '--open-web-link'
            launch(build(folder), command, url, str(result), wait=True)
            if result.is_file():
                return
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError('The Mac browser helper was unavailable.') from None
    raise RuntimeError('The Mac browser helper could not reuse a window or open this link.')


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
        with (folder / 'launch.lock').open('ab') as launch_lock, (folder / 'panel.lock').open('ab') as panel_lock:
            try:
                fcntl.flock(launch_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return

            def panel_running():
                try:
                    fcntl.flock(panel_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
                fcntl.flock(panel_lock, fcntl.LOCK_UN)
                return False

            if panel_running():
                return
            try:
                launch(build(folder), str(database))
                for _ in range(20):
                    time.sleep(0.1)
                    if panel_running():
                        (folder / 'error.txt').unlink(missing_ok=True)
                        break
                else:
                    raise RuntimeError('The Mac notification window exited during startup.')
            except RuntimeError as exc:
                retry_after = time.monotonic() + 300
                (folder / 'error.txt').write_text(str(exc) + ' Your GitHub updates are in the Workdesk inbox.')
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
