"""Read-only GitHub notification polling and a durable, local inbox."""
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import os
import sys
import threading
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import re
from ..workspace.work_item_links import WORK_LINK
from ..github import contributions, visibility
from ..github import rate_limit as github_rate
from . import mac_alerts
from . import actors as notification_actors

LOGIN_MESSAGE = 'GitHub authentication is missing. Run: gh auth login'
REPO_PATH = r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+'
ITEM_NUMBER = r'[1-9][0-9]*'
COMMENT_ANCHORS = {
    'issues': rf'issuecomment-{ITEM_NUMBER}',
    'pull': rf'(?:issuecomment-|discussion_r|pullrequestreview-){ITEM_NUMBER}',
    'discussions': rf'discussioncomment-{ITEM_NUMBER}',
}
COMMENT_REASONS = {'author', 'comment', 'manual', 'mention', 'review_requested', 'subscribed', 'team_mention'}


class LoginRequired(RuntimeError):
    """The local GitHub CLI has no usable credentials."""


def now():
    return datetime.now(timezone.utc)


def stamp(value):
    return value.isoformat(timespec='seconds').replace('+00:00', 'Z')


def overlapping_cursor(cursor):
    return stamp(datetime.fromisoformat(cursor.replace('Z', '+00:00')) - timedelta(seconds=60))


def init_db(con):
    con.executescript('''
        CREATE TABLE IF NOT EXISTS notification_accounts (
            username TEXT PRIMARY KEY, cursor TEXT, last_modified TEXT
        );
        CREATE TABLE IF NOT EXISTS notification_monitor (
            id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL DEFAULT '',
            checked_at TEXT, next_check TEXT, error TEXT, failures INTEGER NOT NULL DEFAULT 0
        );
        INSERT OR IGNORE INTO notification_monitor(id) VALUES (1);
        CREATE TABLE IF NOT EXISTS notifications (
            username TEXT NOT NULL, thread_id TEXT NOT NULL, title TEXT NOT NULL,
            repo TEXT NOT NULL, kind TEXT NOT NULL, reason TEXT NOT NULL, url TEXT NOT NULL,
            updated_at TEXT NOT NULL, revision TEXT NOT NULL, unread INTEGER NOT NULL,
            alert_seq INTEGER NOT NULL DEFAULT 0, comment_url TEXT NOT NULL DEFAULT '',
            activity TEXT NOT NULL DEFAULT '', commit_url TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(username, thread_id)
        );
        CREATE INDEX IF NOT EXISTS notifications_updated ON notifications(updated_at DESC);
        CREATE TABLE IF NOT EXISTS notification_link_backfills (username TEXT PRIMARY KEY);
    ''')
    for key, value in {'notifications_enabled': True, 'notification_interval': 60,
                       'desktop_notifications': True, 'desktop_alert_mode': 'persistent'}.items():
        con.execute('INSERT OR IGNORE INTO settings(key,value) VALUES (?,?)', (key, json.dumps(value)))
    columns = {row[1] for row in con.execute('PRAGMA table_info(notification_monitor)')}
    for column, kind in (('error_code', 'TEXT'), ('retry_after', 'TEXT'), ('last_new_count', 'INTEGER')):
        if column not in columns:
            con.execute(f'ALTER TABLE notification_monitor ADD COLUMN {column} {kind}')
    columns = {row[1] for row in con.execute('PRAGMA table_info(notifications)')}
    if 'comment_url' not in columns:
        con.execute("ALTER TABLE notifications ADD COLUMN comment_url TEXT NOT NULL DEFAULT ''")
        con.execute('INSERT OR IGNORE INTO notification_link_backfills SELECT username FROM notification_accounts')
    if 'activity' not in columns:
        con.execute("ALTER TABLE notifications ADD COLUMN activity TEXT NOT NULL DEFAULT ''")
    if 'commit_url' not in columns:
        con.execute("ALTER TABLE notifications ADD COLUMN commit_url TEXT NOT NULL DEFAULT ''")
    visibility.init_db(con)
    mac_alerts.init_db(con)


class APIError(RuntimeError):
    def __init__(self, message, delay=300):
        super().__init__(message)
        self.delay = delay


class Client:
    def __init__(self, token, cooldown=None):
        self.token = token
        self.cooldown = cooldown
        self.interval = 60

    def get(self, route, params=None, modified=None, *, timeout=35):
        if self.cooldown:
            self.cooldown.check()
        headers = {'Authorization': 'Bearer ' + self.token,
                   'Accept': 'application/vnd.github+json',
                   'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'github-workdesk/1.0'}
        if modified:
            headers['If-Modified-Since'] = modified
        req = Request('https://api.github.com' + route + ('?' + urlencode(params) if params else ''), headers=headers)
        try:
            with urlopen(req, timeout=timeout) as response:
                self.interval = max(self.interval, int(response.headers.get('X-Poll-Interval', 60)))
                return json.load(response), response.headers
        except HTTPError as exc:
            self.interval = max(self.interval, int(exc.headers.get('X-Poll-Interval', 60)))
            if exc.code == 304:
                return None, exc.headers
            if self.cooldown and exc.code in (403, 429):
                with exc:
                    message = exc.read(8192).decode(errors='replace')
                if github_rate.is_rate_limit(exc.code, exc.headers, message):
                    raise self.cooldown.record(exc.headers) from None
            delay = max(self.interval, github_rate.delay_from_headers(exc.headers, int(now().timestamp())))
            hint = (' Check gh auth login, token scopes and organization SSO. Notifications require '
                    'notifications or repo scope; fine-grained tokens are not supported.' if exc.code in (401, 403, 404) else '')
            raise APIError(f'GitHub notifications API {exc.code}.{hint}', max(300, delay)) from exc
        except URLError as exc:
            raise APIError(f'Cannot connect to GitHub notifications: {exc.reason}') from exc

    def fetch(self, account):
        items = []
        first_headers = {}
        # Overlap the watermark so updates at the boundary are never lost.
        since = overlapping_cursor(account['cursor']) if account else None
        for page in range(1, 101):
            params = {'participating': 'true', 'all': 'true' if account else 'false', 'per_page': 50, 'page': page}
            if since:
                params['since'] = since
            data, headers = self.get('/notifications', params, account['last_modified'] if account and page == 1 else None)
            if page == 1:
                first_headers = headers
            if data is None:
                return None, first_headers
            if not isinstance(data, list):
                raise APIError('Unexpected GitHub notifications response.')
            items.extend(data)
            if not any('rel="next"' in part for part in headers.get('Link', '').split(',')):
                return items, first_headers
        raise APIError('Notification history is too large to read in one check; the previous checkpoint was preserved.')

    def fetch_recent_for_links(self):
        items, _ = self.get('/notifications', {'participating': 'true', 'all': 'true', 'per_page': 50})
        if not isinstance(items, list):
            raise APIError('Unexpected GitHub response while checking recent comment links.')
        return items


def valid_comment_link(thread_url, comment_url):
    """Only allow a GitHub comment fragment on its own issue, PR or discussion."""
    match = re.fullmatch(rf'https://github\.com/({REPO_PATH})/(issues|pull|discussions)/({ITEM_NUMBER})', thread_url)
    if not match or any(part in ('.', '..') for part in match[1].split('/')):
        return False
    base, _, fragment = comment_url.partition('#')
    return base == thread_url and bool(re.fullmatch(COMMENT_ANCHORS[match[2]], fragment))


def comment_link(thread_url, repo, kind, number, target):
    if not isinstance(target, str):
        return ''
    if valid_comment_link(thread_url, target):
        return target
    api = re.fullmatch(rf'https://api\.github\.com/repos/({REPO_PATH})/(.+)', target)
    if not api or api[1].lower() != repo.lower():
        return ''
    routes = {
        'issues': [(r'issues/comments/', 'issuecomment-')],
        'pulls': [(r'issues/comments/', 'issuecomment-'), (r'pulls/comments/', 'discussion_r'),
                  (rf'pulls/{number}/comments/', 'discussion_r'),
                  (rf'pulls/{number}/reviews/', 'pullrequestreview-')],
        'discussions': [(rf'discussions/{number}/comments/', 'discussioncomment-'),
                        (r'discussions/comments/', 'discussioncomment-')],
    }
    for route, anchor in routes[kind]:
        if match := re.fullmatch(rf'{route}({ITEM_NUMBER})', api[2]):
            return f'{thread_url}#{anchor}{match[1]}'
    return ''


def normalize(raw):
    subject = raw.get('subject') or {}
    updated = raw['updated_at']
    datetime.fromisoformat(updated.replace('Z', '+00:00'))
    url = 'https://github.com/notifications'
    latest_comment_link = ''
    reason = str(raw.get('reason') or 'activity')
    match = re.fullmatch(rf'https://api\.github\.com/repos/({REPO_PATH})/(issues|pulls|discussions)/({ITEM_NUMBER})', subject.get('url') or '')
    if match and all(part not in ('.', '..') for part in match[1].split('/')):
        repo, kind, number = match.groups()
        url = f'https://github.com/{repo}/{"pull" if kind == "pulls" else kind}/{number}'
        latest_comment_link = comment_link(url, repo, kind, number, subject.get('latest_comment_url'))
    revision = hashlib.sha256(json.dumps([updated, subject.get('latest_comment_url'), raw.get('reason'), subject.get('title')]).encode()).hexdigest()
    return {'thread_id': str(raw['id']), 'title': str(subject.get('title') or 'GitHub update')[:1000],
            'repo': str((raw.get('repository') or {}).get('full_name') or ''),
            'kind': str(subject.get('type') or 'Thread'), 'reason': reason,
            'url': url, 'comment_url': latest_comment_link if reason not in ('review_requested', 'state_change') else '',
            'latest_comment_link': latest_comment_link, 'updated_at': updated, 'activity': '', 'commit_url': '',
            'followed_closed_at': raw.get('closed_at') if reason == 'contribution' else None,
            'revision': revision, 'unread': int(bool(raw.get('unread')))}


def use_followed_identity(item, routes):
    if item['url'] in routes:
        item['thread_id'] = routes[item['url']]
        item['revision'] = hashlib.sha256(json.dumps([item['updated_at'], item['title']]).encode()).hexdigest()
    return item


def refine_saved_item(con, item, username):
    """Improve the destination for the same saved revision without creating an alert."""
    old = con.execute('''SELECT reason,comment_url,commit_url,activity FROM notifications
                         WHERE username=? AND thread_id=? AND revision=? AND url=?''',
                      (username, item['thread_id'], item['revision'], item['url'])).fetchone()
    if not old or (item['reason'] == 'contribution' and old['reason'] != 'contribution'):
        return
    reason = item['reason'] if old['reason'] == 'contribution' else old['reason']
    # The raw feed can repeat an obsolete link after we resolved the actual
    # reply from the timeline. Keep that destination pinned to this revision.
    if (old['commit_url'] or old['comment_url']) and reason == old['reason']:
        return
    link = item['comment_url']
    commit = item['commit_url']
    if not link and not commit and not item['activity'] and (reason == old['reason'] or reason != 'review_requested'):
        link = old['comment_url']
        commit = old['commit_url']
    activity = item['activity']
    if not activity and (commit or (reason, link) == (old['reason'], old['comment_url'])):
        activity = old['activity']
    if (reason, link, commit, activity) != (old['reason'], old['comment_url'], old['commit_url'], old['activity']):
        con.execute('UPDATE notifications SET reason=?,comment_url=?,commit_url=?,activity=? WHERE username=? AND thread_id=?',
                    (reason, link, commit, activity, username, item['thread_id']))
        mac_alerts.refine_notification(con, item, username, old['reason'], reason, link, commit, activity)


def same_comment(old, item):
    return (item['reason'] in COMMENT_REASONS and old['reason'] in COMMENT_REASONS
            and bool(item['comment_url']) and item['comment_url'].casefold() == old['comment_url'].casefold())


def verified_resolutions(client, candidates):
    """Check current state in bounded read-only batches before changing the local inbox."""
    resolved = []
    unknown = 0
    for start in range(0, len(candidates), 40):
        batch = candidates[start:start + 40]
        fields = []
        for index, (_, repo, number, field) in enumerate(batch):
            owner, name = repo.split('/')
            fields.append(f'r{index}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) '
                          f'{{ {field}(number: {number}) {{ state }} }}')
        result = client.graphql('query WorkdeskInboxStates { ' + ' '.join(fields) + ' }')
        data = result.get('data') or {}
        for index, (row, _, _, field) in enumerate(batch):
            repository = data.get(f'r{index}') or {}
            state = (repository.get(field) or {}).get('state')
            if state == ('MERGED' if field == 'pullRequest' else 'CLOSED'):
                resolved.append(row)
            elif state not in ('OPEN', 'CLOSED'):
                unknown += 1
    return resolved, unknown


class Monitor:
    def __init__(self, db_conn, token_provider, mac_delivery=lambda: False, preview=None):
        self.preview = preview
        self.db_conn = db_conn
        self.cooldown = github_rate.Cooldown(db_conn)
        self.token_provider = token_provider
        self.mac_delivery = mac_delivery
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def settings(self, con):
        return {r['key']: json.loads(r['value']) for r in con.execute('SELECT key,value FROM settings')}

    def poll(self, client=None, *, retry=False):
        if not self.lock.acquire(blocking=False):
            return {'status': 'busy'}
        claimed = False
        lock_file = None
        try:
            with self.db_conn() as con:
                # The OS releases this lock on a crash; the persisted due time also
                # prevents back-to-back requests from the server and scheduled job.
                lock_file = open(con.execute('PRAGMA database_list').fetchone()['file'] + '.notifications.lock', 'a+b')
                try:
                    if os.name == 'nt':
                        import msvcrt
                        if lock_file.tell() == 0:
                            lock_file.write(b'0')
                            lock_file.flush()
                        lock_file.seek(0)
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    return {'status': 'busy'}
                con.execute('BEGIN IMMEDIATE')
                opts = self.settings(con)
                status = dict(con.execute('SELECT * FROM notification_monitor WHERE id=1').fetchone())
                if not opts['notifications_enabled']:
                    return {'status': 'disabled'}
                retry_at = github_rate.active(con)
                if retry_at:
                    return {'status': 'waiting', 'next_check': retry_at}
                checked = now()
                due = status['next_check']
                if retry:
                    # Older databases only stored one deadline. Keep it unless the
                    # old delay came from missing local credentials, before any API request.
                    due = status['retry_after']
                    if not due and status['error'] != LOGIN_MESSAGE:
                        due = status['next_check']
                if due and due > stamp(checked):
                    return {'status': 'waiting', 'next_check': due}
                con.execute('UPDATE notification_monitor SET next_check=?,retry_after=? WHERE id=1',
                            (stamp(checked + timedelta(seconds=opts['notification_interval'])),
                             stamp(checked + timedelta(seconds=60))))
                claimed = True
            client = client or Client(self.token_provider(), self.cooldown)
            user, _ = client.get('/user')
            username = str(user.get('login', '')).lower()
            if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?', username):
                raise APIError('Could not determine the authenticated GitHub account.')
            pinned = opts.get('github_username', '').lower()
            if pinned and pinned != username:
                raise APIError(f'Authenticated as {username}, but Workdesk is configured for {pinned}.')
            with self.db_conn() as con:
                account = con.execute('SELECT * FROM notification_accounts WHERE username=?', (username,)).fetchone()
                refresh_old_links = con.execute('SELECT 1 FROM notification_link_backfills WHERE username=?', (username,)).fetchone()
            started = now()
            recent = None
            if refresh_old_links and account:
                # Use the regular polling slot for a single recent page. The
                # next incremental check must still cover the complete gap.
                recent = client.fetch_recent_for_links()
                since = overlapping_cursor(account['cursor'])
                raw = [item for item in recent if item['updated_at'] >= since]
                headers = {}
            else:
                raw, headers = client.fetch(account)
            # GitHub server time avoids skipping events when the local clock is ahead.
            watermark = stamp(parsedate_to_datetime(headers['Date'])) if headers.get('Date') else stamp(started)
            followed, follow_errors, follow_delay, followed_routes = contributions.followed_updates(self.db_conn, client, username)
            items = [normalize(item) for item in raw] if raw is not None else []
            items.extend({**normalize(item), 'followed_pr': item.get('followed_pr')} for _, _, item in followed)
            # Both sources use one identity for a followed conversation, even if
            # GitHub's notification thread arrives in a later polling cycle.
            combined = {}
            for item in items:
                use_followed_identity(item, followed_routes)
                old = combined.get(item['thread_id'])
                if old is None or item['updated_at'] > old['updated_at']:
                    combined[item['thread_id']] = item
                elif item.get('followed_pr') and item['updated_at'] == old['updated_at']:
                    old['followed_pr'] = item['followed_pr']
            items = list(combined.values())
            if account and items:
                actors = notification_actors.Lookup(client, username, self.preview)
                with self.db_conn() as con:
                    for item in sorted(items, key=lambda item: item['updated_at'], reverse=True):
                        if not actors.available():
                            break
                        old = con.execute('''SELECT updated_at,revision,reason,comment_url,commit_url FROM notifications
                                             WHERE username=? AND thread_id=?''', (username, item['thread_id'])).fetchone()
                        if old and (old['updated_at'] > item['updated_at'] or
                                    (old['revision'] == item['revision'] and old['reason'] == item['reason']
                                     and (old['commit_url'] or old['comment_url'] or not item['comment_url']))):
                            continue
                        item['activity'] = actors.activity(item)
            alerts = []
            with self.db_conn() as con:
                con.execute('BEGIN IMMEDIATE')
                hiding = visibility.enabled(con)
                if hiding:
                    for entry in raw or []:
                        visibility.observe(con, entry.get('repository') or {})
                    for _, _, entry in followed:
                        visibility.observe(con, ((entry.get('followed_pr') or {}).get('base') or {}).get('repo') or {})
                scope = visibility.Scope(con)
                seq = con.execute('SELECT COALESCE(MAX(alert_seq),0) FROM notifications').fetchone()[0]
                for item in items:
                    old = con.execute('SELECT * FROM notifications WHERE username=? AND thread_id=?', (username, item['thread_id'])).fetchone()
                    if old:
                        if old['revision'] == item['revision']:
                            refine_saved_item(con, item, username)
                            continue
                        if old['updated_at'] > item['updated_at']:
                            continue
                    alert_seq = 0
                    if old and same_comment(old, item):
                        # GitHub advances the thread timestamp when a comment is edited.
                        item['unread'] = old['unread']
                        item['activity'] = item['activity'] or old['activity']
                        alert_seq = old['alert_seq']
                    elif account:
                        # First run imports the inbox quietly; new events re-open a thread.
                        item['unread'] = 1
                        if scope.allows(item['repo']):
                            seq += 1
                            alert_seq = seq
                            alerts.append(item)
                    con.execute('''INSERT OR REPLACE INTO notifications
                        (username,thread_id,title,repo,kind,reason,url,updated_at,revision,unread,alert_seq,comment_url,commit_url,activity)
                        VALUES (:username,:thread_id,:title,:repo,:kind,:reason,:url,:updated_at,:revision,:unread,:alert_seq,:comment_url,:commit_url,:activity)''',
                        {**item, 'username': username, 'alert_seq': alert_seq})
                for item_id, updated, _ in followed:
                    con.execute('UPDATE contributions SET follow_updated_at=? WHERE username=? AND id=? AND followed=1',
                                (updated, username, item_id))
                if raw is not None and recent is None:
                    # The baseline query differs from incremental queries: do not reuse its validator.
                    con.execute('INSERT OR REPLACE INTO notification_accounts VALUES (?,?,?)',
                                (username, watermark, headers.get('Last-Modified') if account else None))
                finished = now()
                min_delay = max(60, client.interval, follow_delay)
                con.execute('''UPDATE notification_monitor SET username=?,checked_at=?,next_check=?,retry_after=?,
                               error=?,error_code=?,failures=0,last_new_count=? WHERE id=1''',
                            (username, stamp(finished),
                             stamp(finished + timedelta(seconds=max(opts['notification_interval'], min_delay))),
                             stamp(finished + timedelta(seconds=min_delay)),
                             '; '.join(follow_errors) if follow_errors else None,
                             'partial' if follow_errors else None, len(alerts)))
                mac_alerts.clear_check_warning(con)
                current_opts = self.settings(con)
                if self.mac_delivery() and current_opts['notifications_enabled'] and current_opts['desktop_notifications']:
                    mac_alerts.enqueue(con, alerts, username, current_opts['desktop_alert_mode'])
                if recent is not None:
                    for raw_item in recent:
                        item = use_followed_identity(normalize(raw_item), followed_routes)
                        refine_saved_item(con, item, username)
                    con.execute('DELETE FROM notification_link_backfills WHERE username=?', (username,))
            return {'status': 'success', 'new': len(alerts), 'partial': bool(follow_errors)}
        except github_rate.RateLimited as exc:
            return {'status': 'waiting', 'next_check': exc.retry_at}
        except Exception as exc:
            if not claimed:
                raise
            with self.db_conn() as con:
                previous = con.execute('SELECT failures,error_code FROM notification_monitor WHERE id=1').fetchone()
                missing_login = isinstance(exc, LoginRequired)
                code = 'login' if missing_login else 'failed'
                failures = previous['failures'] + 1 if previous['error_code'] == code else 1
                # A missing CLI login is a local check. Retry soon so login recovery
                # doesn't get stuck behind the network failure backoff.
                delay = 120 if missing_login else max(getattr(exc, 'delay', 0), min(3600, 60 * 2 ** min(failures, 6)))
                failed_at = now()
                con.execute('''UPDATE notification_monitor SET error=?,error_code=?,failures=?,next_check=?,
                               retry_after=? WHERE id=1''',
                            (str(exc), code, failures, stamp(failed_at + timedelta(seconds=delay)),
                             stamp(failed_at + timedelta(seconds=15 if missing_login else delay))))
                opts = self.settings(con)
                if self.mac_delivery() and opts['notifications_enabled'] and opts['desktop_notifications'] and previous['error_code'] != code:
                    mac_alerts.enqueue_check_warning(con, missing_login, stamp(failed_at))
            return {'status': 'error', 'error': str(exc)}
        finally:
            if lock_file:
                lock_file.close()
            self.lock.release()

    def snapshot(self):
        with self.db_conn() as con:
            con.execute('BEGIN')
            opts = self.settings(con)
            status = dict(con.execute('SELECT * FROM notification_monitor WHERE id=1').fetchone())
            if opts.get(visibility.KEY) and status.get('error'):
                status['error'] = 'Notification check incomplete. Check your connection and GitHub sign-in.'
            username = (opts.get('github_username') or status['username']).lower()
            items = [dict(r) for r in con.execute('SELECT * FROM visible_notifications WHERE username=? ORDER BY unread DESC,updated_at DESC LIMIT 200', (username,))]
            unread = con.execute('SELECT count(*) FROM visible_notifications WHERE username=? AND unread=1', (username,)).fetchone()[0]
            latest = con.execute('SELECT COALESCE(MAX(alert_seq),0) FROM notifications WHERE username=?', (username,)).fetchone()[0]
            focus = mac_alerts.focus_status(con)
            retry_at = github_rate.active(con)
        return {visibility.KEY: opts.get(visibility.KEY, False), 'items': items, 'focus': focus, 'unread': unread, 'latest': latest, 'username': username,
                'status': status, 'enabled': opts['notifications_enabled'],
                'desktop': opts['desktop_notifications'], 'interval': opts['notification_interval'],
                'github_retry_at': retry_at}

    def read_selection(self, con, payload):
        items = payload.get('items')
        if not isinstance(items, list) or len(items) > 200 or any(
                not isinstance(i, dict) or not isinstance(i.get('thread_id'), str)
                or not isinstance(i.get('revision'), str) for i in items):
            raise ValueError('Expected up to 200 notification IDs and revisions.')
        username = (self.settings(con).get('github_username') or con.execute(
            'SELECT username FROM notification_monitor WHERE id=1').fetchone()[0]).lower()
        if payload.get('username') != username:
            raise ValueError('The notification account changed. Refresh the inbox.')
        return username, {i['thread_id']: i['revision'] for i in items}

    def mark_read(self, payload):
        # The caller sends the versions it saw, so a racing new reply stays unread.
        with self.db_conn() as con:
            con.execute('BEGIN IMMEDIATE')
            username, selection = self.read_selection(con, payload)
            return con.executemany(
                'UPDATE notifications SET unread=0 WHERE username=? AND thread_id=? AND revision=? AND unread=1',
                [(username, key, revision) for key, revision in selection.items()]).rowcount

    def mark_resolved_read(self, payload, client):
        # Use only stored destinations for the selected account, never URLs supplied by the browser.
        with self.db_conn() as con:
            username, selection = self.read_selection(con, payload)
            if not selection:
                return {'marked': 0, 'unverified': 0}
            placeholders = ','.join('?' for _ in selection)
            rows = con.execute(f"""SELECT thread_id,revision,kind,url FROM visible_notifications
                                   WHERE username=? AND unread=1 AND kind IN ('PullRequest','Issue')
                                   AND thread_id IN ({placeholders})""", (username, *selection)).fetchall()
        candidates = []
        unknown = 0
        for row in rows:
            if selection.get(row['thread_id']) != row['revision']:
                continue
            match = WORK_LINK.fullmatch(row['url'])
            is_pr = row['kind'] == 'PullRequest'
            if not match or match[2] != ('pull' if is_pr else 'issues'):
                unknown += 1
                continue
            candidates.append((dict(row), match[1], match[3], 'pullRequest' if is_pr else 'issue'))
        if not candidates:
            return {'marked': 0, 'unverified': unknown}
        if not username or str(client.get('/user').get('login') or '').lower() != username:
            raise ValueError('GitHub sign-in does not match this inbox. Check the account and try again.')
        resolved, missing = verified_resolutions(client, candidates)
        # Recheck account and revisions after the network calls, with no DB lock held during lookup.
        marked = self.mark_read({'username': username, 'items': resolved})
        return {'marked': marked, 'unverified': unknown + missing}

    def run(self):
        while not self.stop.is_set():
            try:
                self.poll()
                if self.mac_delivery():
                    mac_alerts.show_pending(self.db_conn)
            except Exception as exc:
                print('Notification monitor:', exc, file=sys.stderr)
            self.stop.wait(5)
