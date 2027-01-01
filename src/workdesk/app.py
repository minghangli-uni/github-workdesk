#!/usr/bin/env python3
"""GitHub Workdesk: local GitHub + manual task dashboard. No pip dependencies.

Run: python3 app.py
Sync: python3 app.py sync [--notify]
Daily macOS reminder: python3 app.py install-reminder --time 09:00
"""
from __future__ import annotations

import argparse
from contextlib import closing
import csv
from datetime import datetime, timedelta, timezone, date
import errno
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import traceback
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, urlencode, unquote
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import uuid
import webbrowser
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import PROJECT_ROOT as ROOT
from .ai import assistant as ai_assistant
from .ai import chat_lookup, voice_dictation
from .ai import work_profile, work_queries
from .ai import work_report as ai_work_report
from .github import contributions, pr_dependencies, pr_readiness, sync_diagnostics, visibility
from .github import rate_limit as github_rate
from .hosting import phone_access
from .hosting import login_start
from .notifications import mac_alerts
from .notifications import zulip_mentions
from .notifications import service as notifications
from .workspace import local_backups, view_filters, work_item_links
from .zulip import reader as zulip_reader
from .zulip import search as zulip_search

APP_NAME = 'GitHub Workdesk'
DEFAULT_USERNAME = ''  # Empty: use authenticated GitHub account automatically
DEFAULT_ORGS = []  # Optional filter; empty means include all repositories
AGENT_LABEL = 'local.github-workdesk.daily-sync'
WATCHER_LABEL = 'local.github-workdesk.notifications'
SYNC_LOCK = threading.Lock()
THEMES = {
    'system', 'github-light', 'github-dark', 'linear-dark', 'catppuccin-mocha', 'nord', 'dracula',
    'vscode-light-plus', 'quiet-light', 'solarized-light', 'rose-pine-dawn',
    'vscode-dark-plus', 'monokai', 'solarized-dark', 'one-dark', 'tokyo-night', 'gruvbox-dark',
    'paper', 'botanical', 'glacier', 'ink', 'aubergine', 'copper',
}
HOSTED_TOKEN_PROVIDER = None  # Set only by the authenticated cloud entry point.
SYNC_STATE = {'running': False, 'started_at': None, 'finished_at': None, 'error': None, 'message': None, 'warnings': []}


def default_data_dir() -> Path:
    override = os.environ.get('WORKDESK_DATA_DIR')
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / 'GitHub Workdesk'
    if os.name == 'nt':
        return Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'GitHub Workdesk'
    return Path.home() / '.local' / 'share' / 'github-workdesk'


def private_repos_hidden():
    with closing(db_conn()) as con:
        return visibility.enabled(con)


AI = ai_assistant.Assistant(default_data_dir, APP_NAME, private_repos_hidden)
ZULIP = zulip_reader.Reader(default_data_dir)


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def to_dt(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except ValueError:
        return None


def db_conn():
    folder = default_data_dir()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / 'workdesk.sqlite3'
    if os.name == 'posix':
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            if os.fstat(fd).st_mode & 0o077:
                os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('PRAGMA busy_timeout=30000')
    con.execute('PRAGMA foreign_keys=ON')
    return con


def init_db():
    with closing(db_conn()) as con, con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS settings (
          key TEXT PRIMARY KEY, value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tasks (
          id TEXT PRIMARY KEY,
          source TEXT NOT NULL CHECK(source IN ('github','manual')),
          kind TEXT NOT NULL DEFAULT 'task',
          title TEXT NOT NULL,
          description TEXT NOT NULL DEFAULT '',
          repo TEXT NOT NULL DEFAULT '',
          url TEXT NOT NULL DEFAULT '',
          github_state TEXT NOT NULL DEFAULT '',
          local_status TEXT NOT NULL DEFAULT 'todo',
          role_author INTEGER NOT NULL DEFAULT 0,
          role_review INTEGER NOT NULL DEFAULT 0,
          role_assigned INTEGER NOT NULL DEFAULT 0,
          was_review_requested INTEGER NOT NULL DEFAULT 0,
          is_draft INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          closed_at TEXT,
          first_seen_at TEXT NOT NULL,
          last_seen_at TEXT NOT NULL,
          priority INTEGER NOT NULL DEFAULT 2,
          due_date TEXT,
          notes TEXT NOT NULL DEFAULT '',
          labels TEXT NOT NULL DEFAULT '[]',
          snoozed_until TEXT,
          bookmarked INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS github_task_roles (
          username TEXT NOT NULL, task_id TEXT NOT NULL, role TEXT NOT NULL,
          PRIMARY KEY(username,task_id,role)
        );
        CREATE INDEX IF NOT EXISTS tasks_updated ON tasks(updated_at DESC);
        CREATE INDEX IF NOT EXISTS tasks_repo ON tasks(repo);
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          task_id TEXT,
          type TEXT NOT NULL,
          message TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS events_created ON events(created_at DESC);
        CREATE TABLE IF NOT EXISTS daily_review_requests (
          username TEXT NOT NULL,
          task_id TEXT NOT NULL,
          requests TEXT NOT NULL,
          PRIMARY KEY(username, task_id)
        );
        CREATE TABLE IF NOT EXISTS daily_work_entries (
          id TEXT PRIMARY KEY,
          title TEXT NOT NULL,
          timestamp TEXT NOT NULL,
          url TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'todo' CHECK(status IN ('todo','doing','done'))
        );
        CREATE INDEX IF NOT EXISTS daily_work_entries_timestamp ON daily_work_entries(timestamp);
        CREATE TABLE IF NOT EXISTS sync_runs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          started_at TEXT NOT NULL,
          finished_at TEXT,
          status TEXT NOT NULL,
          added INTEGER NOT NULL DEFAULT 0,
          changed INTEGER NOT NULL DEFAULT 0,
          errors TEXT NOT NULL DEFAULT '[]'
        );
        CREATE TABLE IF NOT EXISTS snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          created_at TEXT NOT NULL,
          open_prs INTEGER NOT NULL,
          reviews INTEGER NOT NULL,
          issues INTEGER NOT NULL,
          manual_open INTEGER NOT NULL,
          completed INTEGER NOT NULL
        );
        ''')
        with con:
            con.execute('BEGIN IMMEDIATE')
            if not any(row['name'] == 'url' for row in con.execute('PRAGMA table_info(daily_work_entries)')):
                con.execute("ALTER TABLE daily_work_entries ADD COLUMN url TEXT NOT NULL DEFAULT ''")
        sync_diagnostics.migrate(con, 'sync_runs')
        github_rate.init_db(con)
        notifications.init_db(con)
        zulip_mentions.init_db(con)
        contributions.init_db(con)
        pr_dependencies.init_db(con)
        pr_readiness.init_db(con)
        for key, value in {
            'github_username': DEFAULT_USERNAME,
            'focus_orgs': DEFAULT_ORGS,
            'lookback_days': 365,
            'workspace_timezone': '',
            'workspace_timezone_location': '',
            'theme': 'system',
            'theme_configured': False,
            'view_filters': {},
        }.items():
            con.execute('INSERT OR IGNORE INTO settings (key,value) VALUES (?,?)', (key, json.dumps(value)))


def get_settings(con):
    return {r['key']: json.loads(r['value']) for r in con.execute('SELECT key,value FROM settings')}


def event(con, task_id, kind, msg):
    con.execute('INSERT INTO events (task_id,type,message,created_at) VALUES (?,?,?,?)',
                (task_id, kind, msg, utcnow()))


def github_token():
    if HOSTED_TOKEN_PROVIDER is not None:
        return HOSTED_TOKEN_PROVIDER()
    for var in ('GH_TOKEN', 'GITHUB_TOKEN'):
        if os.environ.get(var):
            return os.environ[var].strip()
    if not shutil.which('gh'):
        raise RuntimeError('GitHub CLI (gh) is not installed. Install it with: brew install gh; then run: gh auth login')
    proc = subprocess.run(['gh', 'auth', 'token', '--hostname', 'github.com'],
                          capture_output=True, text=True, timeout=25)
    if proc.returncode or not proc.stdout.strip():
        raise notifications.LoginRequired(notifications.LOGIN_MESSAGE)
    return proc.stdout.strip()


def remember_phone_comment(username, comment):
    push = PHONE_ACCESS.push
    if push and PHONE_ACCESS.verified:
        with closing(db_conn()) as con:
            if visibility.Scope(con).link(comment.get('html_url')):
                push.phone.remember(username, comment)


NOTIFICATIONS = notifications.Monitor(db_conn, github_token, preview=remember_phone_comment,
    mac_delivery=lambda: sys.platform == 'darwin' and HOSTED_TOKEN_PROVIDER is None)
ZULIP_MENTIONS = zulip_mentions.Monitor(db_conn, ZULIP, NOTIFICATIONS.mac_delivery)
BACKUPS = local_backups.Backups(db_conn, default_data_dir)


class GitHubAPIError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class GitHubClient:
    def __init__(self, token, *, timeout=35, text_matches=False, pace_search=False):
        self.token = token
        self.timeout = timeout
        self.accept = 'application/vnd.github.text-match+json' if text_matches else 'application/vnd.github+json'
        self.cooldown = github_rate.Cooldown(db_conn) if token else None
        self._detail_cache = {}
        self.search_pacer = github_rate.SearchPacer() if pace_search else None

    def get(self, route, params=None):
        key = (route, urlencode(sorted(params.items())) if params else '')
        if key in self._detail_cache:
            return self._detail_cache[key]
        url = 'https://api.github.com' + route
        if params:
            url += '?' + urlencode(params)
        data = self._request(url)
        if params is None or route == '/search/issues':
            self._detail_cache[key] = data
        return data

    def graphql(self, query):
        data = self._request('https://api.github.com/graphql', json.dumps({'query': query}).encode())
        if not isinstance(data, dict):
            raise ValueError('GitHub returned an unexpected GraphQL response.')
        return data

    def _request(self, url, body=None):
        pace = self.search_pacer if url.startswith('https://api.github.com/search/') else None
        if pace:
            pace.wait()
        if self.cooldown:
            self.cooldown.check()
        req = Request(url, data=body, headers={
            **({'Authorization': f'Bearer {self.token}'} if self.token else {}),
            'Accept': self.accept,
            'X-GitHub-Api-Version': '2022-11-28',
            'User-Agent': 'github-workdesk/1.0',
            **({'Content-Type': 'application/json'} if body is not None else {}),
        })
        try:
            with urlopen(req, timeout=self.timeout) as response:
                if pace:
                    pace.update(response.headers)
                data = json.load(response)
                if self.cooldown and body is not None and isinstance(data, dict) and any(
                    error.get('type') == 'RATE_LIMITED' or 'secondary rate limit' in str(error.get('message', '')).lower()
                    for error in data.get('errors') or [] if isinstance(error, dict)
                ):
                    raise self.cooldown.record(response.headers)
                return data
        except HTTPError as exc:
            try:
                msg = json.loads(exc.read().decode()).get('message', '')
            except (ValueError, UnicodeDecodeError):
                msg = exc.reason
            if self.cooldown and github_rate.is_rate_limit(exc.code, exc.headers, msg):
                raise self.cooldown.record(exc.headers) from None
            if exc.code in (401, 403):
                raise GitHubAPIError(exc.code, f'GitHub API {exc.code}: {msg}. Check your token/SSO/permissions.') from exc
            raise GitHubAPIError(exc.code, f'GitHub API {exc.code}: {msg}') from exc
        except URLError as exc:
            raise RuntimeError(f'Cannot connect to GitHub: {exc.reason}') from exc

    def search(self, query):
        """Return items, complete flag; incomplete must never clear a live review assignment."""
        found = []
        total = 0
        complete = True
        for page in range(1, 11):  # GitHub search caps at 1000 results.
            response = self.get('/search/issues', {
                'q': query, 'per_page': 100, 'page': page,
                'sort': 'updated', 'order': 'desc',
            })
            if page == 1:
                total = response.get('total_count', 0)
            found.extend(response.get('items', []))
            if response.get('incomplete_results'):
                complete = False
            if len(found) >= total or not response.get('items'):
                break
        return found, bool(complete and len(found) >= total and total <= 1000)


def chat_github_scopes():
    with closing(db_conn()) as con:
        scope = visibility.Scope(con)
        settings = scope.settings(get_settings(con))
        orgs = [f'org:{org.lower()}' for org in settings.get('focus_orgs', []) if chat_lookup.valid(org, chat_lookup.ORG)]
        repos = [f'repo:{repo.lower()}' for repo in settings.get('contribution_repos', [])
                 if chat_lookup.valid(repo, chat_lookup.REPO)]
        if not orgs:
            recent = con.execute("""SELECT repo FROM tasks WHERE source='github' AND repo <> ''
                                    GROUP BY repo ORDER BY MAX(updated_at) DESC LIMIT 10""")
            repos.extend(f'repo:{row[0].lower()}' for row in recent if chat_lookup.valid(row[0], chat_lookup.REPO) and scope.allows(row[0]))
    return orgs + repos


def lookup_public_github(plan):
    if plan.get('personal') in chat_lookup.PERSONAL_LOOKUPS:
        try:
            token = github_token()
        except (OSError, RuntimeError, subprocess.SubprocessError):
            token = ''
        client = GitHubClient(token, timeout=6, text_matches=True) if token else None
        return chat_lookup.personal_lookup(client, plan, chat_github_scopes)
    return chat_lookup.github_lookup(GitHubClient('', timeout=6, text_matches=True), plan, chat_github_scopes)


def ai_github_client():
    try:
        return GitHubClient(github_token(), timeout=10)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return None


def build_ai_work_profile(plan, messages, zulip_lookup):
    with closing(db_conn()) as con:
        zone = get_settings(con).get('workspace_timezone', '')
    return work_profile.collect(plan, messages, zone, ai_github_client, zulip_lookup)


def public_work_repositories(github, repos):
    found = set()
    for offset in range(0, min(80, len(repos)), 20):
        batch = repos[offset:offset + 20]
        fields = []
        for index, repo in enumerate(batch):
            owner, name = repo.split('/')
            fields.append(f'r{index}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ visibility }}')
        try:
            data = github.graphql('query WorkdeskReportVisibility { ' + ' '.join(fields) + ' }').get('data') or {}
        except (OSError, RuntimeError, ValueError):
            break
        found.update(repo for index, repo in enumerate(batch)
                     if (data.get(f'r{index}') or {}).get('visibility') == 'PUBLIC')
    return found


def query_workspace(plan, today, zone):
    with closing(db_conn()) as con:
        return work_queries.answer(con, ai_github_client(), get_settings(con), plan, today, zone,
                                   public_work_repositories)


def build_ai_work_report(plan):
    client = None
    verified_login = None

    def verified_client(account):
        nonlocal client, verified_login
        if not account or not chat_lookup.valid(account, chat_lookup.ORG):
            return None
        try:
            client = client or GitHubClient(github_token(), timeout=8)
            if verified_login is None:
                verified_login = str(client.get('/user').get('login', '')).lower()
            return client if verified_login == account else None
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            return None

    def public_repositories(account, repos):
        github = verified_client(account)
        if not github:
            return set()
        return public_work_repositories(github, repos)

    def public_issues(account, orgs, repos, start, end):
        github = verified_client(account)
        if not github:
            return [], 'GitHub account could not be verified.'
        qualifiers = [f'org:{org}' for org in sorted(orgs)] + [f'repo:{repo}' for repo in sorted(repos)]
        selected = {}
        partial = False
        days = f'{start - timedelta(days=1)}..{end + timedelta(days=1)}'
        for activity in ('created', 'closed'):
            query = ' '.join(['is:issue', 'is:public', f'author:{account}', f'{activity}:{days}', *qualifiers])
            for page in range(1, 4):
                try:
                    response = github.get('/search/issues', {'q': query, 'per_page': 100, 'page': page})
                except (OSError, RuntimeError, ValueError):
                    return list(selected.values()), 'Partial public issue search.'
                items = response.get('items', [])
                for item in items:
                    url = work_item_links.github_url(item)
                    match = work_item_links.WORK_LINK.fullmatch(url) if url else None
                    if match and match[2] == 'issues' and (item.get('user') or {}).get('login', '').lower() == account:
                        selected[url] = {'url': url, 'repo': match[1],
                                         'title': item['title'], 'state': item.get('state'),
                                         'created_at': item.get('created_at'), 'closed_at': item.get('closed_at')}
                partial |= bool(response.get('incomplete_results'))
                if response.get('total_count', 0) <= (page - 1) * 100 + len(items):
                    break
            else:
                partial = True
        return list(selected.values()), 'Partial public issue search.' if partial else 'Public issue search completed.'

    def discussions(account, orgs, repos, start, end, zone, topics):
        return work_profile.report_discussions(verified_client(account), account, orgs, repos, start, end, zone, topics)

    with closing(db_conn()) as con:
        return ai_work_report.build(con, get_settings(con), plan, public_repositories, public_issues,
                                    discussions=discussions)


def normalize_gh(item, role, client=None):
    full_repo = item.get('repository_url', '').split('/repos/')[-1]
    if not full_repo:
        parts = urlparse(item['html_url']).path.strip('/').split('/')
        full_repo = '/'.join(parts[:2])
    kind = 'pr' if 'pull_request' in item else 'issue'
    state = item.get('state', 'open')
    merged_at = (item.get('pull_request') or {}).get('merged_at')
    is_draft = item.get('draft')
    # Search/issues often omits the PR's draft flag and merged_at. Verify via
    # the dedicated PR endpoint instead of guessing the state.
    if kind == 'pr' and client and ((state == 'closed' and not merged_at) or is_draft is None):
        try:
            detail = client.get(f'/repos/{full_repo}/pulls/{item["number"]}')
            merged_at = detail.get('merged_at') or merged_at
            is_draft = detail.get('draft', is_draft)
        except github_rate.RateLimited:
            raise
        except Exception:
            if state == 'closed' and not merged_at:
                # We know it is closed, but cannot tell merged vs closed.
                state = 'closed_unknown'
    if merged_at:
        state = 'merged'
    return {
        'id': 'gh:' + full_repo + '#' + str(item['number']),
        'source': 'github', 'kind': kind,
        'title': item.get('title') or '(Untitled)',
        'description': (item.get('body') or '')[:12000],
        'repo': full_repo, 'url': item.get('html_url', ''),
        'github_state': state,
        'is_draft': int(bool(is_draft)),
        'created_at': item.get('created_at') or utcnow(),
        'updated_at': item.get('updated_at') or utcnow(),
        'closed_at': merged_at or item.get('closed_at'),
        'labels': json.dumps([l['name'] for l in item.get('labels', []) if isinstance(l, dict)]),
    }


def merge_gh_task(con, item, role, now, username=None):
    if username:
        # Global dashboard flags predate account switching. Record only roles observed for this login.
        con.execute('INSERT OR IGNORE INTO github_task_roles VALUES (?,?,?)', (username.lower(), item['id'], role))
    existing = con.execute('SELECT * FROM tasks WHERE id=?', (item['id'],)).fetchone()
    role_col = {'author': 'role_author', 'review': 'role_review', 'assigned': 'role_assigned'}[role]
    if not existing:
        con.execute('''INSERT INTO tasks
          (id,source,kind,title,description,repo,url,github_state,is_draft,created_at,updated_at,
           closed_at,first_seen_at,last_seen_at,labels,role_author,role_review,role_assigned,was_review_requested)
          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
          (item['id'], 'github', item['kind'], item['title'], item['description'], item['repo'],
           item['url'], item['github_state'], item['is_draft'], item['created_at'], item['updated_at'],
           item['closed_at'], now, now, item['labels'], int(role == 'author'),
           int(role == 'review'), int(role == 'assigned'), int(role == 'review')))
        event(con, item['id'], 'discovered', f'Added {item["repo"]} · {item["title"][:100]}')
        if role == 'review':
            event(con, item['id'], 'review_requested', 'Your review is requested')
        return 'new'
    updates = dict(item)
    updates.pop('id')
    updates.pop('source', None)
    updates['last_seen_at'] = now
    updates[role_col] = 1
    if role == 'review':
        updates['was_review_requested'] = 1
    if role == 'assigned':
        updates['local_status'] = 'todo'  # Reset locally archived unassignment when reassigned.
    changes = []
    for key in ('github_state', 'title', 'is_draft'):
        if existing[key] != updates[key]:
            changes.append(key)
    if role == 'review' and not existing['role_review']:
        event(con, item['id'], 'review_requested', 'Your review is requested')
    if 'github_state' in changes:
        event(con, item['id'], 'status_changed', f'GitHub status: {existing["github_state"] or "unknown"} → {updates["github_state"]}')
    if 'title' in changes or 'is_draft' in changes:
        event(con, item['id'], 'updated', 'GitHub PR/issue metadata changed')
    cols = ','.join(f'{key}=?' for key in updates)
    con.execute(f'UPDATE tasks SET {cols} WHERE id=?', (*updates.values(), item['id']))
    return 'updated' if changes or (role == 'review' and not existing['role_review']) else 'same'


def summary_counts(con, tasks=None):
    if tasks is None:
        tasks = [dict(r) for r in con.execute('SELECT * FROM tasks')]
    open_state = lambda t: t['github_state'] not in ('closed', 'merged', 'closed_unknown')
    return {
        'open_prs': sum(t['source'] == 'github' and t['kind'] == 'pr' and t['role_author'] and open_state(t) for t in tasks),
        'reviews': sum(t['source'] == 'github' and t['role_review'] and open_state(t) for t in tasks),
        'issues': sum(t['source'] == 'github' and t['kind'] == 'issue' and t['role_assigned'] and open_state(t) for t in tasks),
        'manual_open': sum(t['source'] == 'manual' and t['local_status'] != 'done' for t in tasks),
        'completed': sum((t['source'] == 'manual' and t['local_status'] == 'done') or
                         (t['source'] == 'github' and t['github_state'] in ('merged', 'closed', 'closed_unknown')) or
                         (t['source'] == 'github' and not t['role_review'] and not t['role_author'] and not t['role_assigned'] and (t['was_review_requested'] or t['local_status'] == 'unassigned'))
                         for t in tasks),
    }


def reconcile_missing_prs(client, username, tasks, current_ids, counts, errors, warnings):
    """Verify saved author PRs absent from a complete open search before running enrichment."""
    active, missing = [], []
    for task in tasks:
        if task['role_author'] and task['id'] not in current_ids:
            missing.append(task)
        else:
            active.append(task)
    if not missing:
        return tasks
    now = utcnow()
    # Bound direct lookups even if a large organization becomes inaccessible at once.
    budget = 8
    deferred = 0
    for task in sorted(missing, key=lambda task: task['attempted_at'] or ''):
        task_id = task['id']
        label = task_id.removeprefix('gh:')
        if not budget:
            deferred += 1
            continue
        match = pr_readiness.PR_ID.fullmatch(task_id)
        if not match or not contributions.REPO.fullmatch(task['repo']) or task['repo'] != f'{match[1]}/{match[2]}':
            errors.append(f'Invalid saved PR reference: {label}.')
            continue
        budget -= 1
        try:
            detail = client.get(f'/repos/{task["repo"]}/pulls/{match[3]}')
            if (not isinstance(detail, dict) or detail.get('state') not in ('open', 'closed')
                    or detail.get('number') != int(match[3])
                    or (detail.get('user') or {}).get('login', '').lower() != username.lower()):
                raise ValueError('Unexpected PR response.')
        except github_rate.RateLimited:
            raise
        except (RuntimeError, ValueError, OSError) as error:
            unavailable = isinstance(error, GitHubAPIError) and error.status in (404, 410)
            with db_conn() as con:
                pr_readiness.mark_unavailable(con, username, [task_id], now, now if unavailable else None)
            if unavailable:
                warnings.append(f'Saved PR {label} is unavailable on GitHub (HTTP {error.status}). '
                                'Local work kept. Checks will resume if it returns in search.')
            else:
                errors.append(f'Could not verify saved PR {label}: {error}')
            continue
        if detail['state'] == 'open':
            task['is_draft'] = detail.get('draft', task['is_draft'])
            active.append(task)
            continue
        # A missing search result alone never closes a saved task.
        state = 'merged' if detail.get('merged_at') or detail.get('merged') else 'closed'
        if state == 'closed' and detail.get('merged') is not False:
            state = 'closed_unknown'
        with db_conn() as con:
            con.execute('''UPDATE tasks SET github_state=?, closed_at=?, updated_at=COALESCE(?,updated_at),
                           last_seen_at=? WHERE id=?''', (state, detail.get('merged_at') or detail.get('closed_at'),
                                                        detail.get('updated_at'), now, task_id))
            event(con, task_id, 'status_changed', f'GitHub status: open → {state}')
        counts['updated'] += 1
    if deferred:
        label = 'PR' if deferred == 1 else 'PRs'
        warnings.append(f'Direct checks for {deferred} saved {label} deferred to a later sync.')
    return active


def sync_github(client=None):
    """Reconcile GitHub without ever deleting user notes, priorities or historical records."""
    if not SYNC_LOCK.acquire(blocking=False):
        raise RuntimeError('A sync is already in progress.')
    lock_handle = None
    run_id = None
    try:
        # Cross-process lock protects web sync vs. launchd sync.
        if os.name != 'nt':
            import fcntl
            lock_handle = open(default_data_dir() / 'sync.lock', 'a+')
            try:
                fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError('Another Workdesk process is already syncing.')
        with db_conn() as con:
            retry_at = github_rate.active(con)
            if retry_at:
                return {'status': 'waiting', 'retry_at': retry_at}
            started = utcnow()
            SYNC_STATE.update(running=True, started_at=started, error=None, warnings=[], message='Syncing with GitHub')
            opts = get_settings(con)
            cur = con.execute('INSERT INTO sync_runs(started_at,status) VALUES (?,?)', (started, 'running'))
            run_id = cur.lastrowid
        since = (date.today() - timedelta(days=int(opts['lookback_days']))).isoformat()
        client = client or GitHubClient(github_token(), pace_search=True)
        profile = client.get('/user')
        actual_user = str(profile.get('login', '')).strip()
        if not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?', actual_user):
            raise RuntimeError('Could not determine the authenticated GitHub account.')
        # Users can optionally pin an account, otherwise Workdesk follows gh auth login.
        username = str(opts.get('github_username') or '').strip() or actual_user
        if not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?', username):
            raise ValueError('Invalid GitHub username')
        if actual_user.lower() != username.lower():
            raise RuntimeError(f'Authenticated as {actual_user!r}, but Workdesk is configured for {username!r}. Change settings or gh account.')
        # Verify known repositories before bulk searches can exhaust the GitHub quota.
        if opts.get(visibility.KEY):
            visibility.refresh(db_conn, lambda: client)
        open_author_query = f'is:pr author:{username} is:open'
        searches = [
            ('author', open_author_query),
            ('review', f'is:pr review-requested:{username} is:open'),
            ('assigned', f'is:issue assignee:{username} is:open'),
            ('author', f'is:issue author:{username} is:open'),
            ('author', f'is:pr author:{username} is:closed updated:>={since}'),
            ('author', f'is:issue author:{username} is:closed updated:>={since}'),
        ]
        counts = {'new': 0, 'updated': 0}
        errors = []
        author_complete = False
        seen_pr_ids = set()
        review_ids = set()
        assigned_ids = set()
        review_complete = assigned_complete = False
        now = utcnow()
        for role, query in searches:
            try:
                results, complete = client.search(query.lower())
                items = [normalize_gh(raw, role, client) for raw in results]
                with db_conn() as con:
                    for item in items:
                        outcome = merge_gh_task(con, item, role, now, username)
                        if outcome in counts:
                            counts[outcome] += 1
                        if item['kind'] == 'pr':
                            seen_pr_ids.add(item['id'])
                        if role == 'review':
                            review_ids.add(item['id'])
                        if role == 'assigned':
                            assigned_ids.add(item['id'])
                if query == open_author_query:
                    author_complete = complete
                if role == 'review':
                    review_complete = complete
                if role == 'assigned':
                    assigned_complete = complete
                if not complete:
                    errors.append(f'Search incomplete or >1,000 results; preserved prior {role} assignments: {query}')
            except github_rate.RateLimited as exc:
                retry_at = exc.retry_at
                break
            except Exception as exc:
                errors.append(f'{query}: {exc}')
        warnings = []
        if not retry_at:
            try:
                with db_conn() as con:
                    # A search hit restores access even outside the readiness batch.
                    paused = con.execute('SELECT task_id FROM pr_readiness WHERE username=? AND missing_since IS NOT NULL',
                                         (username.lower(),)).fetchall()
                    con.executemany('UPDATE pr_readiness SET missing_since=NULL WHERE username=? AND task_id=?',
                                    ((username.lower(), row[0]) for row in paused if row[0] in seen_pr_ids))
                    open_prs = [dict(row) for row in con.execute(
                        """SELECT t.id,t.repo,t.role_author,t.role_review,t.is_draft,r.attempted_at
                           FROM tasks t LEFT JOIN pr_readiness r ON r.task_id=t.id AND r.username=?
                           WHERE t.source='github' AND t.kind='pr' AND t.github_state='open'
                           AND r.missing_since IS NULL
                           AND (t.role_author=1 OR t.role_review=1) ORDER BY t.updated_at DESC""", (username.lower(),)
                    ) if row['role_author'] or row['id'] in review_ids or not review_complete]
                if author_complete:
                    open_prs = reconcile_missing_prs(client, username, open_prs, seen_pr_ids, counts, errors, warnings)
                daily_errors, daily_warnings = sync_daily_review_requests(client, username, [
                    pr for pr in open_prs if not pr['is_draft'] and (pr['role_author'] or pr['id'] in review_ids)])
                errors.extend(daily_errors)
                warnings.extend(daily_warnings)
                SYNC_STATE['message'] = 'Checking PR tests, reviews and merge readiness'
                pr_errors, pr_warnings = pr_readiness.sync(db_conn, client, username, (pr['id'] for pr in open_prs), utcnow)
                errors.extend(pr_errors)
                warnings.extend(pr_warnings)
                errors.extend(pr_dependencies.sync(db_conn, client, username, (pr['id'] for pr in open_prs), utcnow))
                SYNC_STATE['message'] = 'Finding your contributions and checking commit evidence'
                contribution_report = contributions.sync(db_conn, client, profile, opts, since)
                retry_at = contribution_report.get('retry_at')
                errors.extend('Contributions: ' + error for error in contribution_report['errors'] if error != github_rate.MESSAGE)
                warnings.extend(contribution_report['warnings'])
            except github_rate.RateLimited as exc:
                retry_at = exc.retry_at
        if opts.get(visibility.KEY) and not retry_at:
            visibility.refresh(db_conn, lambda: client, missing_only=True)
        if retry_at:
            errors.append(github_rate.MESSAGE)
        with db_conn() as con:
            for role, complete, ids in (('review', review_complete, review_ids), ('assigned', assigned_complete, assigned_ids)):
                if complete:
                    saved = con.execute('SELECT task_id FROM github_task_roles WHERE username=? AND role=?',
                                        (username.lower(), role)).fetchall()
                    con.executemany('DELETE FROM github_task_roles WHERE username=? AND role=? AND task_id=?',
                                    ((username.lower(), role, row[0]) for row in saved if row[0] not in ids))
            old = con.execute("SELECT * FROM tasks WHERE source='github' AND (role_review=1 OR role_assigned=1)").fetchall()
            for task in old:
                if task['role_review'] and review_complete and task['id'] not in review_ids:
                    con.execute('UPDATE tasks SET role_review=0, closed_at=COALESCE(closed_at, ?) WHERE id=?', (utcnow(), task['id']))
                    event(con, task['id'], 'review_removed', 'Review no longer requested (reviewed or request withdrawn)')
                if task['role_assigned'] and assigned_complete and task['id'] not in assigned_ids:
                    con.execute("UPDATE tasks SET role_assigned=0, local_status='unassigned', closed_at=COALESCE(closed_at, ?) WHERE id=?", (utcnow(), task['id']))
                    event(con, task['id'], 'assignment_removed', 'No longer assigned on GitHub')
            con.execute('INSERT OR REPLACE INTO settings (key,value) VALUES (?,?)', ('last_synced_user', json.dumps(username)))
            counts_now = summary_counts(con)
            con.execute('''INSERT INTO snapshots(created_at,open_prs,reviews,issues,manual_open,completed)
                           VALUES (?,?,?,?,?,?)''', (utcnow(), *counts_now.values()))
            status = sync_diagnostics.outcome(errors, warnings)
            con.execute('''UPDATE sync_runs SET finished_at=?,status=?,added=?,changed=?,errors=?,warnings=? WHERE id=?''',
                        (utcnow(), status, counts['new'], counts['updated'], json.dumps(errors), json.dumps(warnings), run_id))
        result = {'status': status, 'added': counts['new'], 'changed': counts['updated'],
                  'errors': errors, 'warnings': warnings, 'counts': counts_now, 'retry_at': retry_at}
        SYNC_STATE.update(running=False, finished_at=utcnow(), error='; '.join(errors) if errors else None,
                          warnings=warnings, message=f'{counts["new"]} new · {counts["updated"]} updated')
        return result
    except Exception as exc:
        paused = isinstance(exc, github_rate.RateLimited)
        if run_id is not None:
            SYNC_STATE.update(running=False, finished_at=utcnow(), error=str(exc), message='Sync paused' if paused else 'Sync failed')
            with db_conn() as con:
                con.execute('UPDATE sync_runs SET finished_at=?,status=?,errors=? WHERE id=?',
                            (utcnow(), 'partial' if paused else 'failed', json.dumps([str(exc)]), run_id))
        if paused:
            return {'status': 'partial', 'retry_at': exc.retry_at, 'errors': [str(exc)]}
        raise
    finally:
        if lock_handle:
            lock_handle.close()
        SYNC_LOCK.release()


def scheduled_notification(result=None, error=None):
    if sys.platform != 'darwin':
        return
    if error:
        title, detail = 'Daily sync failed', str(error)
    else:
        c = result['counts']
        title = 'Daily Workdesk refresh'
        detail = f'{c["reviews"]} reviews · {c["open_prs"]} open PRs · {c["issues"]} issues · {c["manual_open"]} tasks'
    with db_conn() as con:
        opts = get_settings(con)
        if not opts['desktop_notifications'] or opts.get(visibility.KEY):
            return
        mac_alerts.enqueue(con, [{'title': title, 'repo': detail, 'url': 'http://127.0.0.1:8765/',
                                  'reason': 'sync_failed' if error else 'daily_sync',
                                  'updated_at': utcnow()}], '', opts['desktop_alert_mode'])
    mac_alerts.show_pending(db_conn)


def agent_path():
    return Path.home() / 'Library' / 'LaunchAgents' / f'{AGENT_LABEL}.plist'


def install_reminder(time_string):
    if sys.platform != 'darwin':
        raise RuntimeError('Automatic reminders are currently implemented for macOS only.')
    if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', time_string):
        raise ValueError('Time must be HH:MM (24-hour format).')
    import plistlib
    h, m = map(int, time_string.split(':'))
    target = agent_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    log_dir = default_data_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    env = {}
    # Do not persist bearer tokens in a plist. gh auth login uses OS credential store.
    if os.environ.get('WORKDESK_DATA_DIR'):
        env['WORKDESK_DATA_DIR'] = str(log_dir)
    config = {
        'Label': AGENT_LABEL,
        'ProgramArguments': [sys.executable, str(ROOT / 'app.py'), 'sync', '--notify'],
        'StartCalendarInterval': {'Hour': h, 'Minute': m},
        'StandardOutPath': str(log_dir / 'daily-sync.log'),
        'StandardErrorPath': str(log_dir / 'daily-sync-error.log'),
        'WorkingDirectory': str(ROOT),
        'EnvironmentVariables': {'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin', **env},
    }
    with target.open('wb') as fp:
        plistlib.dump(config, fp)
    target.chmod(0o600)
    uid = str(os.getuid())
    subprocess.run(['launchctl', 'bootout', f'gui/{uid}', str(target)], capture_output=True)
    proc = subprocess.run(['launchctl', 'bootstrap', f'gui/{uid}', str(target)], capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError(f'LaunchAgent saved, but could not be loaded: {proc.stderr.strip()}')
    return time_string


def remove_reminder():
    path = agent_path()
    if path.exists():
        subprocess.run(['launchctl', 'bootout', f'gui/{os.getuid()}', str(path)], capture_output=True)
        path.unlink()


def reminder_info():
    path = agent_path()
    if not path.exists():
        return {'installed': False, 'time': '09:00'}
    try:
        import plistlib
        with path.open('rb') as fp:
            contents = plistlib.load(fp)
        interval = contents['StartCalendarInterval']
        return {'installed': True, 'time': f'{interval["Hour"]:02d}:{interval["Minute"]:02d}'}
    except (OSError, KeyError, ValueError):
        return {'installed': True, 'time': '09:00'}


def watcher_path():
    return Path.home() / 'Library' / 'LaunchAgents' / f'{WATCHER_LABEL}.plist'


def install_watcher():
    if sys.platform != 'darwin':
        raise RuntimeError('Background notification scheduling is currently macOS only.')
    import plistlib
    target = watcher_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    folder = default_data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    config = {
        'Label': WATCHER_LABEL,
        'ProgramArguments': [sys.executable, str(ROOT / 'app.py'), 'check-notifications'],
        'StartInterval': 60, 'RunAtLoad': True,
        'WorkingDirectory': str(ROOT),
        'StandardOutPath': str(folder / 'notifications.log'),
        'StandardErrorPath': str(folder / 'notifications-error.log'),
        # Never save bearer tokens in the plist. The job uses gh's credential store.
        'EnvironmentVariables': {'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin',
                                 'WORKDESK_DATA_DIR': str(folder)},
    }
    with target.open('wb') as fp:
        plistlib.dump(config, fp)
    target.chmod(0o600)
    domain = f'gui/{os.getuid()}'
    subprocess.run(['launchctl', 'bootout', domain, str(target)], capture_output=True, timeout=15)
    proc = subprocess.run(['launchctl', 'bootstrap', domain, str(target)], capture_output=True, text=True, timeout=15)
    if proc.returncode:
        target.unlink(missing_ok=True)
        raise RuntimeError(f'Could not load background notifications: {proc.stderr.strip()}')
    with db_conn() as con:
        con.execute("UPDATE settings SET value='true' WHERE key='notifications_enabled'")


def remove_watcher():
    if sys.platform != 'darwin':
        raise RuntimeError('Background notification scheduling is currently macOS only.')
    target = watcher_path()
    if target.exists():
        subprocess.run(['launchctl', 'bootout', f'gui/{os.getuid()}', str(target)], capture_output=True, timeout=15)
        target.unlink()


def validate_http_url(value):
    if not value:
        return ''
    parsed = urlparse(value)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError('Link must start with http:// or https://')
    return value[:2000]


def validate_date(value):
    if value in (None, ''):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except (ValueError, TypeError):
        raise ValueError('Date must have format YYYY-MM-DD')


def task_to_json(row):
    task = dict(row)
    task['labels'] = json.loads(task['labels'])
    for key in ('role_author', 'role_review', 'role_assigned', 'was_review_requested', 'is_draft', 'bookmarked'):
        task[key] = bool(task[key])
    return task


def save_manual(payload, item_id=None):
    title = str(payload.get('title', '')).strip()
    if not title or len(title) > 300:
        raise ValueError('Title is required (max 300 characters).')
    state = payload.get('local_status', 'todo')
    if state not in ('todo', 'in_progress', 'blocked', 'done'):
        raise ValueError('Invalid status')
    priority = int(payload.get('priority', 2))
    if priority not in (1, 2, 3):
        raise ValueError('Priority must be 1, 2 or 3')
    now = utcnow()
    due = validate_date(payload.get('due_date'))
    with db_conn() as con:
        if item_id:
            old = con.execute("SELECT * FROM tasks WHERE id=? AND source='manual'", (item_id,)).fetchone()
            if not old:
                raise KeyError('Manual task not found')
            con.execute('''UPDATE tasks SET title=?, description=?, repo=?,url=?,local_status=?,priority=?,due_date=?,notes=?,updated_at=? WHERE id=?''',
                        (title, str(payload.get('description', ''))[:12000], str(payload.get('repo', ''))[:160],
                         validate_http_url(payload.get('url', '')), state, priority, due,
                         str(payload.get('notes', ''))[:10000], now, item_id))
            if old['local_status'] != state:
                con.execute('UPDATE tasks SET closed_at=? WHERE id=?', (now if state == 'done' else None, item_id))
                event(con, item_id, 'manual_status', f'Status: {old["local_status"]} → {state}')
            else:
                event(con, item_id, 'manual_updated', 'Manual task edited')
        else:
            item_id = 'manual:' + uuid.uuid4().hex
            con.execute('''INSERT INTO tasks (id,source,kind,title,description,repo,url,local_status,created_at,updated_at,first_seen_at,last_seen_at,priority,due_date,notes)
                           VALUES (?,'manual','task',?,?,?,?,?,?,?,?,?,?,?,?)''',
                        (item_id, title, str(payload.get('description', ''))[:12000], str(payload.get('repo', ''))[:160],
                         validate_http_url(payload.get('url', '')), state, now, now, now, now,
                         priority, due, str(payload.get('notes', ''))[:10000]))
            if state == 'done':
                con.execute('UPDATE tasks SET closed_at=? WHERE id=?', (now, item_id))
            event(con, item_id, 'manual_created', f'Created task: {title[:100]}')
        return task_to_json(con.execute('SELECT * FROM tasks WHERE id=?', (item_id,)).fetchone())


def update_task(item_id, payload):
    with db_conn() as con:
        old = con.execute('SELECT * FROM tasks WHERE id=?', (item_id,)).fetchone()
        if not old or not visibility.Scope(con).task(old):
            raise KeyError('Task not found')
        if old['source'] == 'manual' and 'title' in payload:
            return save_manual(payload, item_id)
        values = {}
        for field in ('priority', 'due_date', 'notes', 'snoozed_until', 'bookmarked'):
            if field in payload:
                v = payload[field]
                if field == 'priority':
                    v = int(v)
                    if v not in (1, 2, 3):
                        raise ValueError('Priority must be 1, 2 or 3')
                elif field == 'due_date':
                    v = validate_date(v)
                elif field == 'snoozed_until':
                    v = validate_date(v)
                elif field == 'bookmarked':
                    v = int(bool(v))
                elif field == 'notes':
                    v = str(v)[:10000]
                values[field] = v
        if old['source'] == 'manual' and 'local_status' in payload:
            if payload['local_status'] not in ('todo', 'in_progress', 'blocked', 'done'):
                raise ValueError('Invalid status')
            values['local_status'] = payload['local_status']
        if not values:
            raise ValueError('No supported changes provided')
        if old['source'] == 'manual':
            values['updated_at'] = utcnow()
            if 'local_status' in values and values['local_status'] != old['local_status']:
                values['closed_at'] = utcnow() if values['local_status'] == 'done' else None
        assignments = ', '.join(f'{name}=?' for name in values)
        con.execute(f'UPDATE tasks SET {assignments} WHERE id=?', (*values.values(), item_id))
        event(con, item_id, 'local_updated', 'Local task details updated')
        return task_to_json(con.execute('SELECT * FROM tasks WHERE id=?', (item_id,)).fetchone())


def dashboard(filters):
    with db_conn() as con:
        con.execute('BEGIN')
        scope = visibility.Scope(con)
        data = [task_to_json(r) for r in con.execute('SELECT * FROM tasks ORDER BY updated_at DESC') if scope.task(r)]
        settings = scope.settings(get_settings(con))
        repo_values = sorted(set(t['repo'] for t in data if t['repo']))
        visible_ids = {task['id'] for task in data}
        events = [dict(x) for x in con.execute('SELECT * FROM events ORDER BY created_at DESC LIMIT 100')
                  if not scope.hidden or x['task_id'] in visible_ids]
        runs = [dict(x) for x in con.execute('SELECT * FROM sync_runs ORDER BY id DESC LIMIT 10')]
        for run in runs:
            run['errors'] = json.loads(run['errors'])
            run['warnings'] = json.loads(run['warnings'])
        snapshots = [dict(x) for x in con.execute('SELECT * FROM snapshots ORDER BY id DESC LIMIT 90')][::-1]
        account = contributions.account(con)
        roles = work_queries.account_roles(con, account)
        for task in data:
            if task['source'] == 'github':
                task['account_roles'] = roles.get(task['id'], [])
        sync = {**SYNC_STATE, 'retry_at': github_rate.active(con)}
        if scope.hidden:
            # Historical totals and free-form diagnostics can include hidden work.
            snapshots = []
            sync.update(error='Sync failed. Check your connection.' if sync.get('error') else None,
                        warnings=[], message='')
            for run in runs:
                run.update(added=0, changed=0, errors=[], warnings=[])
        return {'tasks': data, 'events': events, 'runs': runs, 'snapshots': snapshots,
                'repositories': repo_values, 'settings': settings,
                'sync': sync,
                'summary': summary_counts(con, data), 'reminder': reminder_info(),
                'data_dir': str(default_data_dir()), 'platform': sys.platform,
                'notification_watcher': watcher_path().exists(),
                'desktop_alert_error': mac_alerts.error(default_data_dir()) if sys.platform == 'darwin' else '',
                'contributions': contributions.snapshot(con, scope),
                'pr_readiness': pr_readiness.snapshot(con, data, account),
                'pr_dependencies': pr_dependencies.snapshot(con, data, account, scope),
                'storage': BACKUPS.info() if HOSTED_TOKEN_PROVIDER is None else None}


def daily_work_day(value):
    if not isinstance(value, str):
        raise ValueError('Choose a report date.')
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise ValueError('Choose a valid report date.') from None
    if day.isoformat() != value:
        raise ValueError('Use YYYY-MM-DD for the report date.')
    return value


def review_request_identity(user, team):
    if user and user.get('login'):
        return ('user', str(user.get('id') or user['login'].lower()))
    if team and team.get('slug'):
        return ('team', str(team.get('id') or team['slug'].lower()))
    return None


def github_pages(client, route):
    for page in range(1, 6):
        batch = client.get(route, {'page': page, 'per_page': 100})
        if not isinstance(batch, list):
            raise ValueError('Unexpected GitHub list response.')
        yield from batch
        if len(batch) < 100:
            return
    raise ValueError('GitHub list exceeded the Daily Work page limit.')


def sync_daily_review_requests(client, username, tasks):
    errors = []
    teams = None
    teams_unavailable = False
    saved = []
    unavailable = 0
    for task in tasks:
        repo = task['repo']
        number = task['id'].rsplit('#', 1)[-1]
        if not contributions.REPO.fullmatch(repo) or not number.isascii() or not number.isdigit():
            continue
        try:
            pr = client.get(f'/repos/{repo}/pulls/{number}')
            reviewers = {review_request_identity(user, None): user['login']
                         for user in pr.get('requested_reviewers', []) if user.get('login')
                         and (task['role_author'] or user['login'].lower() == username.lower())}
            requested_teams = [team for team in pr.get('requested_teams', []) if team.get('slug')]
            if requested_teams and not task['role_author']:
                if teams_unavailable:
                    continue
                if teams is None:
                    try:
                        teams = {review_request_identity(None, team) for team in github_pages(client, '/user/teams')}
                    except github_rate.RateLimited:
                        raise
                    except (ValueError, RuntimeError, OSError) as error:
                        errors.append(f'Daily Work: could not verify team membership. {error}')
                        teams_unavailable = True
                        continue
                requested_teams = [team for team in requested_teams if review_request_identity(None, team) in teams]
            for team in requested_teams:
                reviewers[review_request_identity(None, team)] = repo.split('/')[0] + '/' + team['slug']
            requests = {}
            if reviewers:
                # Discard incomplete timelines and keep the last saved request dates.
                for event in github_pages(client, f'/repos/{repo}/issues/{number}/events'):
                    if event.get('event') not in ('review_requested', 'review_request_removed'):
                        continue
                    target = review_request_identity(event.get('requested_reviewer'), event.get('requested_team'))
                    timestamp = event.get('created_at')
                    if target in reviewers and timestamp and (
                        target not in requests or timestamp >= requests[target]['timestamp']
                    ):
                        requests[target] = {'timestamp': timestamp, 'active': event['event'] == 'review_requested'}
            active = []
            for target, name in reviewers.items():
                event = requests.get(target)
                timestamp = event['timestamp'] if event and event['active'] else None
                if not timestamp:
                    unavailable += 1
                active.append({'name': name, 'timestamp': timestamp})
            saved.append((username.lower(), task['id'], json.dumps(active)))
        except github_rate.RateLimited:
            raise
        except (ValueError, RuntimeError, OSError) as error:
            errors.append(f'Daily Work: could not verify review requests for {repo}#{number}. {error}')
    if saved:
        with db_conn() as con:
            con.executemany(
                """INSERT INTO daily_review_requests(username,task_id,requests) VALUES (?,?,?)
                   ON CONFLICT(username,task_id) DO UPDATE SET requests=excluded.requests""",
                saved,
            )
    warnings = ['Some Daily Work review request dates could not be verified.'] if unavailable else []
    return errors, warnings


def daily_work_snapshot(start, end):
    start, end = map(daily_work_day, (start, end))
    if start > end:
        raise ValueError('The range start must be on or before the end.')
    with db_conn() as con:
        username = contributions.account(con)
        scope = visibility.Scope(con)
        requests = con.execute('SELECT task_id,requests FROM daily_review_requests WHERE username=?', (username,))
        entries = con.execute(
            """SELECT * FROM daily_work_entries
               WHERE timestamp>=date(?, '-1 day') AND timestamp<date(?, '+2 days')
               ORDER BY timestamp,id""",
            (start, end),
        )
        return {'username': username, 'review_requests': {row['task_id']: json.loads(row['requests']) for row in requests
                                                             if scope.allows(visibility.task_repo(row['task_id']))},
                'entries': [dict(row) for row in entries if scope.link(row['url'])]}


def save_daily_work_status(payload):
    item_id, status = payload.get('id'), payload.get('status')
    if not isinstance(item_id, str) or not item_id.startswith('manual:') or status not in ('todo', 'doing', 'done'):
        raise ValueError('Choose a valid Daily Work status.')
    with db_conn() as con:
        updated = con.execute('UPDATE daily_work_entries SET status=? WHERE id=?', (status, item_id))
        if updated.rowcount != 1:
            raise KeyError('Daily Work item not found.')
    return {'ok': True}


def daily_work_values(payload):
    title = payload.get('title')
    timestamp = payload.get('timestamp')
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 300:
        raise ValueError('Enter a title of 1 to 300 characters.')
    if not isinstance(timestamp, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', timestamp):
        raise ValueError('Choose a date and time.')
    try:
        datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
    except ValueError:
        raise ValueError('Choose a valid date and time.') from None
    return title.strip(), timestamp


def daily_work_link(url):
    if not isinstance(url, str) or (url and not work_item_links.WORK_LINK.fullmatch(url)):
        raise ValueError('Use a GitHub issue or pull request link.')
    return url


def save_daily_work_entry(payload):
    title, timestamp = daily_work_values(payload)
    item_id = payload.get('id')
    with db_conn() as con:
        if item_id is None:
            item_id = 'manual:' + uuid.uuid4().hex
            con.execute('INSERT INTO daily_work_entries(id,title,timestamp) VALUES (?,?,?)',
                        (item_id, title, timestamp))
        else:
            if not isinstance(item_id, str):
                raise ValueError('Invalid Daily Work item.')
            updated = con.execute('UPDATE daily_work_entries SET title=?,timestamp=? WHERE id=?',
                                  (title, timestamp, item_id))
            if updated.rowcount != 1:
                raise KeyError('Daily Work item not found.')
        if 'url' in payload:
            con.execute('UPDATE daily_work_entries SET url=? WHERE id=?', (daily_work_link(payload['url']), item_id))
        return dict(con.execute('SELECT * FROM daily_work_entries WHERE id=?', (item_id,)).fetchone())


def add_daily_work_entries(payload):
    entries = payload.get('entries') if isinstance(payload, dict) else None
    if not isinstance(entries, list) or not 1 <= len(entries) <= 30:
        raise ValueError('Select 1 to 30 work items to add.')
    rows = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError('Invalid work item.')
        title, timestamp = daily_work_values(entry)
        status, url = entry.get('status', 'todo'), entry.get('url', '')
        if status not in ('todo', 'doing', 'done'):
            raise ValueError('Choose a valid Daily Work status.')
        rows.append((title, timestamp, daily_work_link(url), status))

    added = 0
    with db_conn() as con:
        con.execute('BEGIN IMMEDIATE')
        for title, timestamp, url, status in rows:
            if con.execute('SELECT 1 FROM daily_work_entries WHERE timestamp=? AND title=? AND url=?',
                           (timestamp, title, url)).fetchone():
                continue
            con.execute('INSERT INTO daily_work_entries(id,title,timestamp,url,status) VALUES (?,?,?,?,?)',
                        ('manual:' + uuid.uuid4().hex, title, timestamp, url, status))
            added += 1
    return {'added': added, 'existing': len(rows) - added}


def find_chat_work_entry(con, title, timestamp):
    return con.execute('''SELECT id,url FROM daily_work_entries WHERE title=? AND timestamp=?
                          ORDER BY url<>'' DESC, id LIMIT 1''', (title, timestamp)).fetchone()


def save_daily_work_from_chat(title, relative_day, today, zone):
    day = today - timedelta(days=1) if relative_day == 'yesterday' else today
    start = datetime(day.year, day.month, day.day, 7, tzinfo=zone)
    timestamp = start.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    title, timestamp = daily_work_values({'title': title, 'timestamp': timestamp})
    with db_conn() as con:
        previous = find_chat_work_entry(con, title, timestamp)
        scope = visibility.Scope(con)
        if previous and not scope.link(previous['url']):
            previous = None
        focus = get_settings(con)['focus_orgs']
    url = previous['url'] if previous else ''
    unavailable = False
    if not url:
        try:
            url = work_item_links.find(title, GitHubClient(github_token(), timeout=5), focus)
        except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired):
            unavailable = True
    with db_conn() as con:
        con.execute('BEGIN IMMEDIATE')
        previous = find_chat_work_entry(con, title, timestamp)
        scope = visibility.Scope(con)
        if previous and not scope.link(previous['url']):
            previous = None
        if not scope.link(url):
            url = ''
        if previous:
            if previous['url']:
                url = previous['url']
            elif url:
                con.execute('UPDATE daily_work_entries SET url=? WHERE id=?', (url, previous['id']))
        else:
            con.execute('INSERT INTO daily_work_entries(id,title,timestamp,url) VALUES (?,?,?,?)',
                        ('manual:' + uuid.uuid4().hex, title, timestamp, url))

    summary = 'Already in' if previous else 'Added to'
    prefix = f'{summary} **Daily Work** ({day}).'
    search_status = 'GitHub search is temporarily unavailable.' if unavailable else 'No clearly related GitHub issue or PR found.'
    match = work_item_links.WORK_LINK.fullmatch(url)
    if match:
        repo, _, number = match.groups()
        search_status = f'GitHub · [{repo}#{number}]({url})'
    escaped_title = re.sub(r'([\\\[\]*_~`<>])', r'\\\1', title)
    return f'{prefix}\n\n- [ ] {escaped_title}\n\n{search_status}'


class WorkdeskAPI:
    local_storage = False
    server_version = 'GitHub-Workdesk/1.0'

    def allowed_host(self):
        return False

    def log_message(self, fmt, *args):
        if not self.path.startswith(('/api/dashboard', '/api/notifications')):
            super().log_message(fmt, *args)

    def send_json(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode('utf-8')
        return self.send_content(body, 'application/json; charset=utf-8', 'no-store', code)

    def send_content(self, body, content_type, cache, code=200, headers=None):
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Cache-Control', cache)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_binary(self, data, name, content_type):
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Disposition', f'attachment; filename="{name}"')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def serve_static(self, file_name, content_type):
        path = ROOT / 'static' / file_name
        return self.send_content(path.read_bytes(), content_type, 'no-cache')

    def handle_error(self, exc):
        status = 404 if isinstance(exc, KeyError) else 400 if isinstance(exc, (ValueError, TypeError)) else 500
        messages = {
            400: 'Invalid Workdesk request. Check the values and try again.',
            404: 'Item not found.',
            500: 'The request could not be completed. Retry or check your GitHub connection.',
        }
        return self.send_json({'error': messages[status]}, status)

    def do_GET(self):
        if not self.allowed_host():
            return self.send_json({'error': 'Only localhost requests are accepted'}, 403)
        try:
            uri = urlparse(self.path)
            if uri.path == '/':
                return self.serve_static('index.html', 'text/html; charset=utf-8')
            if uri.path == '/static/sync-status.js':
                return self.serve_static('sync-status.js', 'text/javascript; charset=utf-8')
            if uri.path == '/static/local-data.js':
                return self.serve_static('local-data.js', 'text/javascript; charset=utf-8')
            if uri.path == '/static/contributions.js':
                return self.serve_static('contributions.js', 'text/javascript; charset=utf-8')
            if uri.path == '/static/daily-work.js':
                return self.serve_static('daily-work.js', 'text/javascript; charset=utf-8')
            if uri.path == '/static/time-zone.js':
                return self.serve_static('time-zone.js', 'text/javascript; charset=utf-8')
            if uri.path == '/static/time-zone-cities.js':
                return self.serve_static('time-zone-cities.js', 'text/javascript; charset=utf-8')
            if uri.path == '/static/pr-readiness.js':
                return self.serve_static('pr-readiness.js', 'text/javascript; charset=utf-8')
            if uri.path == '/static/app.js':
                return self.serve_static('app.js', 'text/javascript; charset=utf-8')
            if uri.path == '/static/styles.css':
                return self.serve_static('styles.css', 'text/css; charset=utf-8')
            mobile_assets = {'work-items.js': 'text/javascript', 'view-filters.js': 'text/javascript', 'phone-access.js': 'text/javascript', 'mobile.js': 'text/javascript', 'mobile.css': 'text/css',
                             'ai-assistant.js': 'text/javascript', 'ai-context.js': 'text/javascript', 'ai-assistant.css': 'text/css',
                             'ai-voice.js': 'text/javascript', 'ai-voice-worklet.js': 'text/javascript',
                             'ai-markdown.js': 'text/javascript', 'vendor/markdown-it.min.js': 'text/javascript',
                             'zulip.js': 'text/javascript',
                             'icon-192.png': 'image/png', 'icon-512.png': 'image/png'}
            name = uri.path.removeprefix('/static/')
            if uri.path.startswith('/static/') and name in mobile_assets:
                return self.serve_static(name, mobile_assets[name])
            if uri.path == '/favicon.ico':
                self.send_response(204); self.end_headers(); return
            if uri.path == '/api/dashboard':
                return self.send_json(dashboard(parse_qs(uri.query)))
            if uri.path == '/api/notifications':
                return self.send_json(NOTIFICATIONS.snapshot())
            if uri.path == '/api/daily-work':
                query = parse_qs(uri.query)
                return self.send_json(daily_work_snapshot(*(query.get(key, [None])[0] for key in ('start', 'end'))))
            if uri.path == '/api/health':
                return self.send_json({'ok': True, 'timestamp': utcnow()})
            if uri.path == '/api/export':
                with db_conn() as con:
                    data = {name: [dict(r) for r in con.execute(f'SELECT * FROM {name}')]
                            for name in ('tasks', 'events', 'sync_runs', 'snapshots', 'settings', 'notifications', 'notification_accounts', 'notification_monitor', 'contributions', 'contribution_sync')}
                    data['pr_dependencies'] = [dict(r) for r in con.execute(
                        'SELECT username, downstream_id, upstream_id FROM pr_dependencies WHERE username=?',
                        (contributions.account(con),))]
                data['exported_at'] = utcnow()
                return self.send_binary(json.dumps(data, ensure_ascii=False, indent=2).encode(),
                                        'workdesk-export.json', 'application/json')
            if uri.path == '/api/backup':
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / 'backup.sqlite3'
                    with closing(db_conn()) as con, closing(sqlite3.connect(path)) as target:
                        con.backup(target)
                    return self.send_binary(path.read_bytes(), 'workdesk-backup.sqlite3', 'application/vnd.sqlite3')
            if uri.path == '/api/export.csv':
                with db_conn() as con:
                    scope = visibility.Scope(con)
                    rows = [dict(r) for r in con.execute('SELECT * FROM tasks') if scope.task(r)]
                f = io.StringIO()
                if rows:
                    writer = csv.DictWriter(f, fieldnames=list(rows[0]))
                    writer.writeheader(); writer.writerows(rows)
                return self.send_binary(f.getvalue().encode('utf-8-sig'), 'workdesk-tasks.csv', 'text/csv; charset=utf-8')
            return self.send_json({'error': 'Not found'}, 404)
        except Exception as exc:
            return self.handle_error(exc)

    def read_payload(self):
        # Local command-line clients may omit Origin. Browser writes must be same-origin.
        origins = self.headers.get_all('Origin', [])
        if ((origins and origins != [f'http://{self.headers.get("Host", "")}'])
                or self.headers.get('Sec-Fetch-Site', 'same-origin') not in ('same-origin', 'none')):
            raise ValueError('Cross-origin request rejected')
        if self.headers.get_content_type() != 'application/json':
            raise ValueError('JSON requests are required.')
        lengths = self.headers.get_all('Content-Length', [])
        if self.headers.get('Transfer-Encoding') or len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,9}', lengths[0]):
            raise ValueError('A single valid Content-Length is required.')
        size = int(lengths[0])
        if size > 256 * 1024:
            raise ValueError('Request body too large')
        data = json.loads(self.rfile.read(size) or b'{}')
        if not isinstance(data, dict):
            raise ValueError('A JSON object is required.')
        return data

    def do_POST(self):
        if not self.allowed_host():
            return self.send_json({'error': 'Only localhost requests are accepted'}, 403)
        try:
            uri = urlparse(self.path)
            p = self.read_payload()
            if uri.path == '/api/local-backup':
                if not self.local_storage:
                    return self.send_json({'error': 'Local backups are available only on your computer.'}, 404)
                return self.send_json(BACKUPS.create())
            if uri.path == '/api/open-data-folder':
                if not self.local_storage:
                    return self.send_json({'error': 'This action is available only on your computer.'}, 404)
                folder = default_data_dir()
                if sys.platform == 'darwin':
                    subprocess.run(['open', str(folder)], check=True, timeout=10)
                elif os.name == 'nt':
                    os.startfile(str(folder))
                elif shutil.which('xdg-open'):
                    subprocess.run(['xdg-open', str(folder)], check=True, timeout=10)
                else:
                    raise ValueError('Open the data folder shown in Settings using your file manager.')
                return self.send_json({'opened': True})
            if uri.path == '/api/sync':
                if SYNC_STATE['running']:
                    return self.send_json({'error': 'Sync already in progress'}, 409)
                with closing(db_conn()) as con:
                    retry_at = github_rate.active(con)
                if retry_at:
                    return self.send_json({'started': False, 'retry_at': retry_at})
                def work():
                    try:
                        sync_github()
                    except Exception as exc:
                        print('GitHub sync failed:', exc, file=sys.stderr)
                threading.Thread(target=work, daemon=True).start()
                return self.send_json({'started': True}, 202)
            if uri.path in ('/api/daily-work/status', '/api/daily-work/entries'):
                if not isinstance(p, dict):
                    raise ValueError('Expected a Daily Work item.')
                save = save_daily_work_status if uri.path.endswith('/status') else save_daily_work_entry
                return self.send_json(save(p))
            if uri.path == '/api/daily-work/entries/batch':
                return self.send_json(add_daily_work_entries(p))
            if uri.path == '/api/contributions':
                with db_conn() as con:
                    contributions.update(con, p)
                return self.send_json({'ok': True})
            if uri.path == '/api/pr-dependencies':
                with db_conn() as con:
                    con.execute('BEGIN IMMEDIATE')
                    result = pr_dependencies.update(con, contributions.account(con), p, visibility.Scope(con))
                return self.send_json(result)
            if uri.path == '/api/notifications/read-resolved':
                client = GitHubClient(github_token(), timeout=10)
                return self.send_json(NOTIFICATIONS.mark_resolved_read(p, client))
            if uri.path == '/api/notifications/read':
                NOTIFICATIONS.mark_read(p)
                return self.send_json({'ok': True})
            if uri.path == '/api/notification-watcher':
                if p.get('action') == 'install':
                    install_watcher()
                elif p.get('action') == 'remove':
                    remove_watcher()
                else:
                    raise ValueError('Unknown watcher action')
                return self.send_json({'installed': watcher_path().exists()})
            if uri.path == '/api/tasks':
                return self.send_json(save_manual(p), 201)
            if uri.path == '/api/settings':
                with db_conn() as con:
                    con.execute('BEGIN IMMEDIATE')
                    if visibility.KEY in p:
                        hidden = p[visibility.KEY]
                        if not isinstance(hidden, bool):
                            raise ValueError('Choose whether to hide private repositories.')
                        if hidden != visibility.enabled(con):
                            con.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(hidden), visibility.KEY))
                            con.execute('DELETE FROM repository_visibility')
                    if visibility.enabled(con) and 'contribution_repos' in p:
                        raise ValueError('Show private repositories before editing extra repositories.')
                    if 'view_filters' in p and not visibility.enabled(con):
                        saved = view_filters.validate_saved(p['view_filters'])
                        con.execute("UPDATE settings SET value=? WHERE key='view_filters'", (json.dumps(saved),))
                    if 'workspace_timezone' in p:
                        zone = p['workspace_timezone']
                        location = p.get('workspace_timezone_location', '')
                        if not isinstance(zone, str) or (zone and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_+/-]{0,95}', zone)):
                            raise ValueError('Choose a valid time zone.')
                        if (not isinstance(location, str) or len(location) > 160
                                or any(ord(char) < 32 for char in location)):
                            raise ValueError('Choose a valid time zone city.')
                        if zone:
                            try:
                                ZoneInfo(zone)
                            except (ZoneInfoNotFoundError, ValueError):
                                if sys.platform != 'win32':
                                    raise ValueError('Choose a valid time zone.') from None
                        con.execute("UPDATE settings SET value=? WHERE key='workspace_timezone'", (json.dumps(zone),))
                        con.execute("UPDATE settings SET value=? WHERE key='workspace_timezone_location'",
                                    (json.dumps(location if zone else ''),))
                    if 'theme' in p:
                        theme = p['theme']
                        if not isinstance(theme, str) or theme not in THEMES:
                            raise ValueError('Choose a supported appearance theme.')
                        con.execute("UPDATE settings SET value=? WHERE key='theme'", (json.dumps(theme),))
                        con.execute("UPDATE settings SET value='true' WHERE key='theme_configured'")
                    for key, value in contributions.validate_settings(p).items():
                        con.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(value), key))
                    for key in ('notifications_enabled', 'desktop_notifications'):
                        if key in p:
                            if not isinstance(p[key], bool):
                                raise ValueError(f'{key} must be true or false')
                            con.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(p[key]), key))
                    if 'desktop_alert_mode' in p:
                        mode = p['desktop_alert_mode']
                        if mode not in mac_alerts.MODES:
                            raise ValueError('Choose a valid Mac alert display mode.')
                        con.execute("UPDATE settings SET value=? WHERE key='desktop_alert_mode'", (json.dumps(mode),))
                    if 'desktop_alert_opacity' in p:
                        opacity = p['desktop_alert_opacity']
                        if type(opacity) is not int or not 70 <= opacity <= 100:
                            raise ValueError('Mac alert opacity must be between 70% and 100%.')
                        con.execute("UPDATE settings SET value=? WHERE key='desktop_alert_opacity'", (json.dumps(opacity),))
                    if 'notification_interval' in p:
                        interval = p['notification_interval']
                        if type(interval) is not int or not 60 <= interval <= 3600:
                            raise ValueError('Notification interval must be 60–3600 seconds')
                        con.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(interval), 'notification_interval'))
                    if 'github_username' in p:
                        name = str(p['github_username']).strip()
                        if name and not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?', name):
                            raise ValueError('Invalid GitHub username')
                        con.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(name), 'github_username'))
                    if 'focus_orgs' in p:
                        orgs = p['focus_orgs']
                        if not isinstance(orgs, list) or len(orgs) > 20 or any(not isinstance(v, str) or len(v) > 60 for v in orgs):
                            raise ValueError('Invalid organization list')
                        con.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(orgs), 'focus_orgs'))
                    if 'lookback_days' in p:
                        days = int(p['lookback_days'])
                        if days < 30 or days > 1825:
                            raise ValueError('History sync window must be 30–1825 days')
                        con.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(days), 'lookback_days'))
                if p.get(visibility.KEY) is True:
                    if PHONE_ACCESS.push:
                        PHONE_ACCESS.push.phone.refresh(False)
                    visibility.refresh(db_conn, lambda: GitHubClient(github_token(), timeout=10))
                return self.send_json({'ok': True})
            if uri.path == '/api/reminder':
                if p.get('action') == 'install':
                    return self.send_json({'installed': True, 'time': install_reminder(p.get('time', '09:00'))})
                if p.get('action') == 'remove':
                    remove_reminder()
                    return self.send_json({'installed': False})
                raise ValueError('Unknown reminder action')
            return self.send_json({'error': 'Not found'}, 404)
        except Exception as exc:
            return self.handle_error(exc)

    def do_PATCH(self):
        if not self.allowed_host():
            return self.send_json({'error': 'Only localhost requests are accepted'}, 403)
        try:
            if not self.path.startswith('/api/tasks/'):
                return self.send_json({'error': 'Not found'}, 404)
            item_id = unquote(self.path[len('/api/tasks/'):])
            return self.send_json(update_task(item_id, self.read_payload()))
        except Exception as exc:
            return self.handle_error(exc)

    def do_DELETE(self):
        if not self.allowed_host():
            return self.send_json({'error': 'Only localhost requests are accepted'}, 403)
        try:
            if not self.path.startswith('/api/tasks/'):
                return self.send_json({'error': 'Not found'}, 404)
            self.read_payload()
            item_id = unquote(self.path[len('/api/tasks/'):])
            with db_conn() as con:
                task = con.execute('SELECT * FROM tasks WHERE id=?', (item_id,)).fetchone()
                if not task or task['source'] != 'manual':
                    raise ValueError('Only manual tasks can be deleted')
                con.execute('DELETE FROM tasks WHERE id=?', (item_id,))
                event(con, item_id, 'manual_deleted', f'Deleted manual task: {task["title"][:100]}')
            return self.send_json({'deleted': True})
        except Exception as exc:
            return self.handle_error(exc)


class Handler(WorkdeskAPI, BaseHTTPRequestHandler):
    """Local HTTP transport. Hosted mode supplies its own authenticated transport."""
    local_storage = True

    def allowed_host(self):
        hosts = self.headers.get_all('Host', [])
        port = self.server.server_address[1]
        return hosts in ([f'127.0.0.1:{port}'], [f'localhost:{port}'])

    def handle_error(self, exc):
        if isinstance(exc, (ValueError, TypeError)):
            return self.send_json({'error': str(exc)}, 400)
        if isinstance(exc, RuntimeError):
            return self.send_json({'error': str(exc)}, 500)
        return super().handle_error(exc)

    def end_headers(self):
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        super().end_headers()

    def log_message(self, fmt, *args):
        if not self.path.startswith(('/auth/callback', '/api/ai/', '/api/zulip/')):
            super().log_message(fmt, *args)

    def zulip_api(self, path, post=False):
        if (not self.allowed_host() or self.headers.get('Sec-Fetch-Site', 'same-origin') != 'same-origin'
                or (post and self.headers.get_all('Origin') != [f'http://{self.headers.get("Host")}'])):
            return self.send_json({'error': 'Open local Workdesk to use Zulip.'}, 403)
        try:
            if not post and path == '/api/zulip/settings':
                return self.send_json(ZULIP.settings())
            if not post and path == '/api/zulip/mentions':
                return self.send_json(ZULIP_MENTIONS.snapshot())
            if post:
                action = {'/api/zulip/connect': ZULIP.connect, '/api/zulip/disconnect': ZULIP_MENTIONS.disconnect,
                          '/api/zulip/mentions/read': ZULIP_MENTIONS.mark_read,
                          '/api/zulip/mentions/settings': ZULIP_MENTIONS.settings,
                          '/api/zulip/messages': ZULIP.messages, '/api/zulip/message': ZULIP.message}.get(path)
                if action:
                    try:
                        payload = self.read_payload()
                    except ValueError:
                        raise zulip_reader.ZulipError('A valid JSON request is required.') from None
                    return self.send_json(action(payload))
            return self.send_json({'error': 'Not found'}, 404)
        except zulip_reader.ZulipError as error:
            return self.send_json({'error': str(error)}, error.status)
        except (OSError, KeyError, TypeError, ValueError):
            return self.send_json({'error': 'Workdesk could not read or save the local Zulip connection.'}, 500)

    def handle_ai_error(self, error):
        if isinstance(error, ai_assistant.AIError):
            return self.send_json({'error': str(error)}, error.status)
        return self.send_json({'error': 'The AI connection could not complete this request. Check your settings and try again.'}, 500)

    def ai_get(self, uri):
        if not self.allowed_host():
            return self.send_json({'error': 'AI Assistant is available on this Workdesk computer.'}, 403)
        if uri.path == '/api/ai/local-models' and HOSTED_TOKEN_PROVIDER is None:
            return self.send_json(AI.local_models())
        if uri.path == '/api/ai/settings':
            return self.send_json(AI.settings())
        if uri.path == '/api/ai/prompts':
            return self.send_json(AI.prompt_history(parse_qs(uri.query, keep_blank_values=True)))
        if uri.path == '/api/ai/chats':
            return self.send_json(AI.history(parse_qs(uri.query, keep_blank_values=True).get('id', [None])[0]))
        if uri.path == '/api/ai/voice':
            return self.send_json(voice_dictation.status())
        if uri.path == ai_assistant.CALLBACK_PATH:
            AI.finish_oauth(parse_qs(uri.query))
            self.send_response(303)
            self.send_header('Location', '/auth/chatgpt/result')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if uri.path == '/auth/chatgpt/result':
            return self.serve_static('ai-sign-in.html', 'text/html; charset=utf-8')
        return self.send_json({'error': 'Not found'}, 404)

    def ai_post(self, path):
        if (not self.allowed_host() or self.headers.get_all('Origin') != [f'http://{self.headers.get("Host")}']
                or self.headers.get('Sec-Fetch-Site', 'same-origin') != 'same-origin'):
            return self.send_json({'error': 'Open local Workdesk to use AI Assistant.'}, 403)
        lengths = self.headers.get_all('Content-Length', [])
        if path == '/api/ai/voice':
            if (self.headers.get_content_type() != 'audio/wav' or self.headers.get('Transfer-Encoding')
                    or len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,8}', lengths[0])):
                raise ai_assistant.AIError('A WAV recording with a valid size is required.')
            size = int(lengths[0])
            if not 44 < size <= voice_dictation.MAX_AUDIO_BYTES:
                raise ai_assistant.AIError('The recording is empty or too large.', 413)
            self.connection.settimeout(15)
            try:
                audio = self.rfile.read(size)
            except OSError:
                raise ai_assistant.AIError('The recording could not be received. Try again.') from None
            finally:
                self.connection.settimeout(None)
            if len(audio) != size:
                raise ai_assistant.AIError('The recording did not finish uploading. Try again.')
            return self.send_json(voice_dictation.transcribe(audio, self.headers.get('X-Workdesk-Voice-Model')))
        if (self.headers.get_content_type() != 'application/json' or self.headers.get('Transfer-Encoding')
                or len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,6}', lengths[0])):
            raise ai_assistant.AIError('A JSON request with a valid size is required.')
        try:
            payload = self.read_payload()
        except ValueError:
            raise ai_assistant.AIError('A valid JSON request is required.') from None
        if not isinstance(payload, dict):
            raise ai_assistant.AIError('Expected a JSON object.')
        if path == '/api/ai/local-models' and HOSTED_TOKEN_PROVIDER is None:
            return self.send_json(AI.download_model(payload.get('provider')))
        if path == '/api/ai/settings':
            return self.send_json(AI.configure(payload))
        if path == '/api/ai/chats/delete':
            return self.send_json(AI.delete_chat(payload))
        if path == '/api/ai/disconnect':
            return self.send_json(AI.disconnect(payload.get('provider')))
        if path == '/api/ai/chatgpt/start':
            return self.send_json({'url': AI.begin_oauth(self.server.server_address[1])})
        if path == '/api/ai/chatgpt/models':
            return self.send_json({'models': AI.plan_models()})
        if path == '/api/ai/chat/interrupt':
            return self.send_json(AI.interrupt(payload))
        if path == '/api/ai/chat':
            if 'work_item' in payload:
                raise ai_assistant.AIError('Refresh Workdesk before adding a work item from chat.')
            if 'chat_id' in payload:
                with closing(db_conn()) as con:
                    settings = get_settings(con)
                workspace_zone = ai_work_report.workspace_zone(settings)
                today = datetime.now(workspace_zone).date()

                def add_work(title, day):
                    return save_daily_work_from_chat(title, day, today, workspace_zone)

                def search_zulip(plan):
                    zone = settings.get('workspace_timezone', '')
                    return zulip_search.search(ZULIP, payload.get('zulip_connection'), plan, zone)

                return self.send_json(AI.chat(payload, workspace=query_workspace, lookup=lookup_public_github, work_report=build_ai_work_report,
                                              zulip_lookup=search_zulip, profile_lookup=build_ai_work_profile,
                                              today=today, add_work=add_work, review_client=ai_github_client,
                                              zone=workspace_zone))
            return self.send_json(AI.chat(payload))
        return self.send_json({'error': 'Not found'}, 404)

    def do_GET(self):
        uri = urlparse(self.path)
        if uri.path.startswith('/api/zulip/'):
            return self.zulip_api(uri.path)
        if uri.path.startswith('/api/ai/') or uri.path in (ai_assistant.CALLBACK_PATH, '/auth/chatgpt/result'):
            try:
                return self.ai_get(uri)
            except Exception as error:
                return self.handle_ai_error(error)
        if uri.path == '/api/phone-access':
            if not self.allowed_host():
                return self.send_json({'error': 'Only localhost requests are accepted'}, 403)
            return self.send_json(PHONE_ACCESS.info())
        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        if path.startswith('/api/zulip/'):
            return self.zulip_api(path, post=True)
        if path.startswith('/api/ai/'):
            try:
                return self.ai_post(path)
            except Exception as error:
                return self.handle_ai_error(error)
        open_link_routes = ('/api/open-github-link', '/api/open-web-link')
        if path in (*open_link_routes, '/api/phone-access', '/api/notifications/check', '/api/notification-focus'):
            if not self.allowed_host():
                return self.send_json({'error': 'Only localhost requests are accepted'}, 403)
            try:
                if path in open_link_routes:
                    if sys.platform != 'darwin':
                        return self.send_json({'error': 'Browser tab reuse is available in local Workdesk on Mac.'}, 404)
                    # Opening a desktop app requires an explicit same-origin browser POST.
                    if self.headers.get_all('Origin') != [f'http://{self.headers.get("Host")}']:
                        return self.send_json({'error': 'This action requires a local Workdesk page.'}, 403)
                    payload = self.read_payload()
                    url = payload.get('url') if isinstance(payload, dict) else None
                    if path == '/api/open-github-link':
                        mac_alerts.open_github_link(default_data_dir(), url)
                    else:
                        connection = ZULIP.read() if isinstance(url, str) and '/#narrow/' in url else None
                        mac_alerts.open_web_link(default_data_dir(), url, zulip_site=connection and connection['site'])
                    return self.send_json({'ok': True})
                payload = self.read_payload()
                if path == '/api/notification-focus':
                    if sys.platform != 'darwin':
                        return self.send_json({'error': 'Focus Mode is available in local Workdesk on Mac.'}, 404)
                    with db_conn() as con:
                        focus = mac_alerts.set_focus(con, payload.get('enabled') if isinstance(payload, dict) else None)
                    if not focus['enabled']:
                        threading.Thread(target=mac_alerts.show_pending, args=(db_conn,), daemon=True).start()
                    return self.send_json({'focus': focus})
                if path == '/api/notifications/check':
                    return self.send_json(NOTIFICATIONS.poll(retry=True))
                action = payload.get('action')
                if action in ('enable-chat', 'disable-chat') and self.headers.get_all('Origin') != [f'http://{self.headers.get("Host")}']:
                    return self.send_json({'error': 'Use the local Workdesk page.'}, 403)
                if action in ('start-at-login', 'stop-at-login'):
                    if self.headers.get_all('Origin') != [f'http://{self.headers.get("Host")}']:
                        return self.send_json({'error': 'Use the local Workdesk page.'}, 403)
                    login_start.configure(action == 'start-at-login', default_data_dir(), self.server.server_port)
                    return self.send_json(PHONE_ACCESS.info())
                return self.send_json(PHONE_ACCESS.change(action))
            except Exception as exc:
                return self.handle_error(exc)
        return super().do_POST()


def phone_chat(path, query, payload):
    """Expose only the active model, saved text conversations and chat turns."""
    if path == '/api/ai/prompts':
        return AI.prompt_history(query)
    if path == '/api/ai/chats':
        return AI.history(query.get('id', [None])[0])
    if path == '/api/ai/phone-model':
        settings = AI.settings()
        provider = settings['provider']
        active = settings['providers'][provider]
        ready = (settings['chatgpt']['eligible'] if provider == 'chatgpt'
                 else provider in (*ai_assistant.LOCAL_MODELS, 'compatible') or active['has_key'])
        return {'provider': provider, 'model': active['model'], 'connection': active['connection'],
                'ready': bool(active['model'] and ready)}
    if path == '/api/ai/chat/interrupt':
        return AI.interrupt(payload, active_only=True)
    fields = {visibility.KEY, 'provider', 'connection', 'chat_id', 'revision', 'messages', 'context',
              'context_only', 'daily_summary', 'work_snapshot', 'work_queries', 'work_range', 'turn_id', 'refined'}
    if path != '/api/ai/chat' or not isinstance(payload, dict) or 'chat_id' not in payload or payload.keys() - fields:
        raise ai_assistant.AIError('Only text chat is available on this device.', 400)
    with closing(db_conn()) as con:
        zone = ai_work_report.workspace_zone(get_settings(con))
        today = datetime.now(zone).date()
    return AI.chat(payload, active_only=True, workspace=query_workspace, lookup=lookup_public_github,
                   work_report=build_ai_work_report, today=today, review_client=ai_github_client, zone=zone)


PHONE_ACCESS = phone_access.Access(default_data_dir, WorkdeskAPI, db_conn, phone_chat)


class LocalServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR can allow two listeners on the same port.
    allow_reuse_address = os.name != 'nt'


def workdesk_running(port):
    # Contact only the local listener, without proxies, redirects or credentials.
    try:
        with closing(HTTPConnection('127.0.0.1', port, timeout=2)) as connection:
            connection.request('GET', '/api/health')
            with connection.getresponse() as response:
                if (response.status != 200 or response.headers.get_content_type() != 'application/json'
                        or response.getheader('Server', '').partition(' ')[0] != Handler.server_version):
                    return False
                health = json.loads(response.read(1024))
                return isinstance(health, dict) and health.get('ok') is True
    except (OSError, HTTPException, ValueError, RecursionError):
        return False


def reopen_workdesk(port, url, no_browser):
    if not workdesk_running(port):
        # Port 8766 is reserved for the optional phone gateway.
        other = 8767 if port != 8767 else 8768
        command = 'py' if os.name == 'nt' else 'python3'
        print(f'Port {port} is in use. Could not confirm that GitHub Workdesk is running there.\n'
              f'Try another port with {command} app.py --port {other}', file=sys.stderr)
        return 1
    print(f'GitHub Workdesk is already running at {url}', flush=True)
    if no_browser:
        return 0
    if sys.platform == 'darwin':
        try:
            mac_alerts.open_web_link(default_data_dir(), url)
            return 0
        except (OSError, RuntimeError):
            pass
    try:
        if webbrowser.open(url):
            return 0
    except (OSError, webbrowser.Error):
        pass
    print(f'Open {url} in your browser.')
    return 0


def main():
    ap = argparse.ArgumentParser(description=APP_NAME)
    ap.add_argument('command', nargs='?', default='serve', choices=['serve', 'sync', 'backup', 'install-reminder', 'remove-reminder', 'check-notifications', 'install-notifications', 'remove-notifications'])
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--time', default='09:00')
    ap.add_argument('--notify', action='store_true')
    ap.add_argument('--retry', action='store_true', help='For check-notifications: skip local waiting time when safe.')
    ap.add_argument('--no-browser', action='store_true')
    args = ap.parse_args()
    if args.retry and args.command != 'check-notifications':
        ap.error('--retry is only supported with check-notifications')
    if args.command == 'serve':
        if not 1024 <= args.port <= 65535:
            ap.error('--port must be between 1024 and 65535')
        url = f'http://127.0.0.1:{args.port}/'
        try:
            httpd = LocalServer(('127.0.0.1', args.port), Handler)
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE and getattr(exc, 'winerror', None) != 10048:
                raise
            return reopen_workdesk(args.port, url, args.no_browser)
        with httpd:
            init_db()
            BACKUPS.maybe_create()
            return serve(httpd, url, args.no_browser)
    init_db()
    if args.command == 'backup':
        try:
            result = BACKUPS.create()
            print(json.dumps(result, ensure_ascii=False))
            return 0
        except Exception as exc:
            print(f'Could not save local backup: {exc}', file=sys.stderr)
            return 1
    if args.command in ('sync', 'check-notifications'):
        BACKUPS.maybe_create()
    if args.command == 'check-notifications':
        ZULIP_MENTIONS.check()
        result = NOTIFICATIONS.poll(retry=args.retry)
        if NOTIFICATIONS.mac_delivery():
            mac_alerts.show_pending(db_conn)
        print(json.dumps(result))
        return 1 if result['status'] == 'error' else 0
    if args.command == 'install-notifications':
        install_watcher()
        print('Background GitHub notifications enabled (macOS, while logged in).')
        return 0
    if args.command == 'remove-notifications':
        remove_watcher()
        print('Background GitHub notification watcher removed.')
        return 0
    if args.command == 'sync':
        try:
            result = sync_github()
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if args.notify and not result.get('retry_at'):
                scheduled_notification(result=result)
            return 0 if result['status'] in ('success', 'limited') else 2
        except Exception as exc:
            print(f'ERROR: {exc}', file=sys.stderr)
            if args.notify:
                scheduled_notification(error=exc)
            return 1
    if args.command == 'install-reminder':
        print(f'Daily reminder installed: {install_reminder(args.time)} local time')
        return 0
    if args.command == 'remove-reminder':
        remove_reminder(); print('Daily reminder removed'); return 0


def serve(httpd, url, no_browser):
    PHONE_ACCESS.start()
    threading.Thread(target=PHONE_ACCESS.monitor, args=(NOTIFICATIONS.stop,), daemon=True).start()
    print(f'\n  GitHub Workdesk  {url}\n  Database: {default_data_dir() / "workdesk.sqlite3"}\n  Ctrl+C to stop\n', flush=True)
    threading.Thread(target=NOTIFICATIONS.run, daemon=True).start()
    threading.Thread(target=ZULIP_MENTIONS.run, args=(NOTIFICATIONS.stop,), daemon=True).start()
    threading.Thread(target=BACKUPS.run, args=(NOTIFICATIONS.stop,), daemon=True).start()
    if not no_browser:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        NOTIFICATIONS.stop.set()
        PHONE_ACCESS.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
