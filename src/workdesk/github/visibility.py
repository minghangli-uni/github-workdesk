"""Reversible repository visibility for workspace reads and notification delivery."""
from contextlib import closing
import json
import subprocess
import threading
from urllib.parse import urlsplit

from .contributions import REPO

KEY = 'hide_private_repositories'
HIDING = "(SELECT value FROM settings WHERE key='hide_private_repositories') IS 'true'"
PUBLIC = "SELECT repo FROM repository_visibility WHERE public=1"
ALERT_SCOPE = f"""(NOT ({HIDING}) OR (username='' AND reason NOT IN ('daily_sync','sync_failed'))
                  OR lower(detail) IN ({PUBLIC}))"""
LOCK = threading.Lock()


def init_db(con):
    con.execute("INSERT OR IGNORE INTO settings VALUES (?, 'false')", (KEY,))
    con.execute("""CREATE TABLE IF NOT EXISTS repository_visibility (
        repo TEXT PRIMARY KEY, public INTEGER NOT NULL, observed INTEGER NOT NULL DEFAULT 0)""")
    con.execute(f"""CREATE VIEW IF NOT EXISTS visible_notifications AS SELECT * FROM notifications
                    WHERE NOT ({HIDING}) OR lower(repo) IN ({PUBLIC})""")


def enabled(con):
    return bool(con.execute(f"SELECT {HIDING}").fetchone()[0])


def linked_repo(url):
    try:
        parts = urlsplit(url or '')
    except ValueError:
        return ''
    if parts.hostname in ('github.com', 'www.github.com'):
        path = '/'.join(parts.path.strip('/').split('/')[:2])
        if REPO.fullmatch(path):
            return path.lower()
    return ''


def task_repo(task_id):
    return task_id[3:].split('#')[0].lower() if task_id.startswith('gh:') else ''


class Scope:
    def __init__(self, con):
        self.hidden = enabled(con)
        self.public = {r[0] for r in con.execute(PUBLIC)} if self.hidden else set()

    def allows(self, repo):
        return not self.hidden or repo.lower() in self.public

    def link(self, url):
        repo = linked_repo(url)
        return not repo or self.allows(repo)

    def task(self, row):
        if not self.hidden:
            return True
        repo = row['repo']
        if row['source'] == 'github' or REPO.fullmatch(repo):
            if not self.allows(repo):
                return False
        return self.link(row['url'])

    def settings(self, settings):
        if self.hidden:
            settings['view_filters'] = {}
            settings['contribution_repos'] = [r for r in settings.get('contribution_repos', []) if self.allows(r)]
        return settings


def observe(con, repository):
    """Prefer current notification metadata over a previous sync's classification."""
    repo = repository.get('full_name') or ''
    if not REPO.fullmatch(repo):
        return
    visibility = repository.get('visibility')
    public = (visibility == 'public' and repository.get('private') is not True) or (
        visibility is None and repository.get('private') is False)
    con.execute("""INSERT INTO repository_visibility VALUES (?,?,1)
                   ON CONFLICT(repo) DO UPDATE SET public=excluded.public,observed=1""", (repo.lower(), int(public)))


def repositories(con):
    names = {r[0].lower() for r in con.execute("""
        SELECT repo FROM tasks UNION SELECT repo FROM contributions UNION SELECT repo FROM notifications
        UNION SELECT detail FROM mac_alerts WHERE username<>''""")}
    names.update(linked_repo(r[0]) for r in con.execute('SELECT url FROM daily_work_entries UNION SELECT url FROM tasks'))
    names.update(task_repo(r[0]) for r in con.execute('SELECT upstream_id FROM pr_dependencies'))
    row = con.execute("SELECT value FROM settings WHERE key='contribution_repos'").fetchone()
    if row:
        names.update(r.lower() for r in json.loads(row[0]))
    return sorted(r for r in names if REPO.fullmatch(r))


def refresh(db_conn, get_client, *, missing_only=False):
    """Verify saved repositories on enable and sync. Never hold a write lock over network I/O."""
    with LOCK:
        with closing(db_conn()) as con, con:
            if not enabled(con):
                return
            repos = repositories(con)
            if missing_only:
                known = {row[0] for row in con.execute('SELECT repo FROM repository_visibility')}
                repos = [repo for repo in repos if repo not in known]
            else:
                con.execute('UPDATE repository_visibility SET observed=0')
        results = {}
        try:
            if repos:
                client = get_client()
                if client is None:
                    repos = []
            for offset in range(0, len(repos), 40):
                fields = []
                batch = repos[offset:offset + 40]
                for index, repo in enumerate(batch):
                    owner, name = repo.split('/')
                    fields.append(f'r{index}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) '
                                  '{ visibility }')
                data = client.graphql('query WorkdeskVisibility { ' + ' '.join(fields) + ' }').get('data') or {}
                for index, repo in enumerate(batch):
                    results[repo] = (data.get(f'r{index}') or {}).get('visibility') == 'PUBLIC'
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            pass  # Inaccessible or unverified repositories stay hidden.
        with closing(db_conn()) as con, con:
            con.execute('BEGIN IMMEDIATE')
            if enabled(con):
                if not missing_only:
                    con.execute('DELETE FROM repository_visibility WHERE observed=0')
                con.executemany('INSERT OR IGNORE INTO repository_visibility(repo,public) VALUES (?,?)',
                                results.items())
