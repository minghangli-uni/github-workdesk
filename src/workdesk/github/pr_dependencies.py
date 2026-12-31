"""Workdesk-local PR dependencies and their last verified GitHub state."""
import json
import re
from urllib.parse import urlsplit

from . import rate_limit as github_rate
from .pr_readiness import PR_ID


PR_PATH = re.compile(r'/([\w.-]+)/([\w.-]+)/pull/([1-9][0-9]{0,9})(?:/(?:files|commits|checks))?/?', re.ASCII)
STATES = {'OPEN', 'MERGED', 'CLOSED'}
BATCH_SIZE = 20


def init_db(con):
    con.execute('''CREATE TABLE IF NOT EXISTS pr_dependencies (
        username TEXT NOT NULL, downstream_id TEXT NOT NULL, upstream_id TEXT NOT NULL,
        state TEXT, title TEXT, checked_at TEXT, unavailable INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (username, downstream_id, upstream_id)
    )''')


def location(task_id):
    match = PR_ID.fullmatch(task_id) if isinstance(task_id, str) else None
    if not match or int(match[3]) > 2147483647 or any(part in ('.', '..') for part in match.groups()[:2]):
        raise ValueError('Use a valid GitHub pull request link.')
    return match[1].lower(), match[2].lower(), int(match[3])


def upstream_id(url):
    if not isinstance(url, str) or len(url) > 2048:
        raise ValueError('Paste a GitHub pull request link.')
    target = urlsplit(url.strip())
    match = PR_PATH.fullmatch(target.path)
    if target.scheme != 'https' or target.netloc.lower() != 'github.com' or not match:
        raise ValueError('Paste an https://github.com pull request link.')
    owner, repo, number = location(f'gh:{match[1]}/{match[2]}#{match[3]}')
    return f'gh:{owner}/{repo}#{number}'


def active(task):
    return (task['kind'] == 'pr' and task['github_state'] == 'open'
            and (task['role_author'] or task['role_review']))


def serialise(row):
    owner, repo, number = location(row['upstream_id'])
    return {'id': row['upstream_id'], 'label': f'{owner}/{repo}#{number}',
            'url': f'https://github.com/{owner}/{repo}/pull/{number}',
            'state': row['state'], 'title': row['title'], 'checked_at': row['checked_at'],
            'unavailable': bool(row['unavailable'])}


def snapshot(con, tasks, username, scope=None):
    tracked = {task['id'].lower(): task['id'] for task in tasks if active(task)}
    results = {}
    for row in con.execute('SELECT * FROM pr_dependencies WHERE username=? ORDER BY upstream_id', (username,)):
        task_id = tracked.get(row['downstream_id'])
        if task_id and (scope is None or scope.allows('/'.join(location(row['upstream_id'])[:2]))):
            results.setdefault(task_id, []).append(serialise(row))
    return results


def add(con, username, downstream, upstream):
    """Insert an edge inside the caller's write transaction."""
    location(downstream)
    location(upstream)
    downstream, upstream = downstream.lower(), upstream.lower()
    cycle = con.execute('''WITH RECURSIVE ancestors(id) AS (
        VALUES (?) UNION
        SELECT d.upstream_id FROM pr_dependencies d JOIN ancestors a ON d.downstream_id=a.id
        WHERE d.username=?
    ) SELECT 1 FROM ancestors WHERE id=?''', (upstream, username, downstream)).fetchone()
    if cycle:
        raise ValueError('This dependency would create a loop.')
    con.execute('INSERT OR IGNORE INTO pr_dependencies (username,downstream_id,upstream_id) VALUES (?,?,?)',
                (username, downstream, upstream))


def update(con, username, payload, scope=None):
    if not isinstance(payload, dict) or payload.get('action') not in ('add', 'remove'):
        raise ValueError('Choose whether to add or remove a dependency.')
    if not username:
        raise ValueError('Sync GitHub before adding PR dependencies.')
    task_id = payload.get('task_id')
    location(task_id)
    task = con.execute("SELECT * FROM tasks WHERE id=? AND source='github'", (task_id,)).fetchone()
    if not task or not active(task):
        raise ValueError('Choose an open Workdesk PR.')
    upstream = upstream_id(payload.get('url'))
    if scope and (not scope.task(task) or not scope.link(payload['url'])):
        raise ValueError('Only verified public dependencies are available while private repositories are hidden.')
    if payload['action'] == 'add':
        add(con, username, task_id, upstream)
    else:
        con.execute('DELETE FROM pr_dependencies WHERE username=? AND downstream_id=? AND upstream_id=?',
                    (username, task_id.lower(), upstream))
    return snapshot(con, [task], username, scope).get(task_id, [])


def sync(db_conn, client, username, task_ids, utcnow):
    if not callable(getattr(client, 'graphql', None)):
        return []
    username = username.lower()
    tracked = {task_id.lower() for task_id in task_ids}
    with db_conn() as con:
        upstream = sorted({row['upstream_id'] for row in con.execute(
            '''SELECT downstream_id, upstream_id FROM pr_dependencies
               WHERE username=? AND (state IS NULL OR state<>'MERGED')''', (username,))
            if row['downstream_id'] in tracked})
    errors = []
    failures = 0
    for start in range(0, len(upstream), BATCH_SIZE):
        batch = upstream[start:start + BATCH_SIZE]
        fields = []
        for index, task_id in enumerate(batch):
            owner, repo, number = location(task_id)
            fields.append(f'dep{index}: repository(owner: {json.dumps(owner)}, name: {json.dumps(repo)}) '
                          f'{{ pullRequest(number: {number}) {{ state title }} }}')
        try:
            response = client.graphql('query WorkdeskDependencies { ' + '\n'.join(fields) + ' }')
            data = response.get('data') or {}
        except github_rate.RateLimited:
            raise
        except (ValueError, RuntimeError) as error:
            errors.append(f'PR dependencies: could not refresh upstream PRs. {error}')
            # Keep the last verified result, but flag every upstream skipped after a failed request.
            with db_conn() as con:
                con.executemany('''UPDATE pr_dependencies SET unavailable=1
                                   WHERE username=? AND upstream_id=? AND (state IS NULL OR state<>'MERGED')''',
                                ((username, task_id) for task_id in upstream[start:]))
            break
        checked_at = utcnow()
        with db_conn() as con:
            for index, task_id in enumerate(batch):
                pr = (data.get(f'dep{index}') or {}).get('pullRequest') or {}
                if pr.get('state') in STATES:
                    con.execute('''UPDATE pr_dependencies SET state=?, title=?, checked_at=?, unavailable=0
                                   WHERE username=? AND upstream_id=?''',
                                (pr['state'], pr.get('title'), checked_at, username, task_id))
                else:
                    failures += 1
                    con.execute('''UPDATE pr_dependencies SET unavailable=1
                                   WHERE username=? AND upstream_id=? AND (state IS NULL OR state<>'MERGED')''',
                                (username, task_id))
    if failures:
        errors.append(f'PR dependencies: GitHub did not return the status of {failures} upstream PR(s). Saved links were kept.')
    return errors
