"""Read-only snapshots of GitHub's PR checks, review threads and merge state."""
import json
import re
import time
from urllib.error import URLError
from . import rate_limit as github_rate


BATCH_SIZE = 8
MAX_PRS = 120
PAGE_SIZE = 50
RUNNING = {'EXPECTED', 'IN_PROGRESS', 'PENDING', 'QUEUED', 'REQUESTED', 'WAITING'}
PASSING = {'SUCCESS', 'NEUTRAL', 'SKIPPED'}
FAILING = {'FAILURE', 'ERROR', 'ACTION_REQUIRED', 'CANCELLED', 'STALE', 'STARTUP_FAILURE', 'TIMED_OUT'}
PR_ID = re.compile(r'gh:([\w.-]+)/([\w.-]+)#([1-9][0-9]{0,9})', re.ASCII)


def init_db(con):
    con.execute('''CREATE TABLE IF NOT EXISTS pr_readiness (
        username TEXT NOT NULL, task_id TEXT NOT NULL, data TEXT,
        checked_at TEXT, attempted_at TEXT NOT NULL, unavailable INTEGER NOT NULL,
        PRIMARY KEY (username, task_id)
    )''')
    columns = {row[1] for row in con.execute('PRAGMA table_info(pr_readiness)')}
    if 'missing_since' not in columns:
        con.execute('ALTER TABLE pr_readiness ADD COLUMN missing_since TEXT')
        if 'recheck_at' in columns:
            con.execute('UPDATE pr_readiness SET missing_since=attempted_at WHERE recheck_at IS NOT NULL')


def mark_unavailable(con, username, task_ids, attempted_at, missing_since=None):
    """Keep last verified checks and their timestamp separate from failed attempts."""
    con.executemany('''INSERT INTO pr_readiness(username,task_id,attempted_at,unavailable,missing_since)
                       VALUES(?,?,?,1,?) ON CONFLICT(username,task_id) DO UPDATE SET
                       attempted_at=excluded.attempted_at, unavailable=1, missing_since=excluded.missing_since''',
                    ((username.lower(), task_id, attempted_at, missing_since) for task_id in task_ids))


def query(batch):
    fields = []
    for index, (_, owner, repo, number) in enumerate(batch):
        required = f'isRequired(pullRequestNumber: {number})'
        commit = f'''oid statusCheckRollup {{ state contexts(first: {PAGE_SIZE}) {{
            totalCount pageInfo {{ hasNextPage }}
            nodes {{
                ... on CheckRun {{ name status conclusion detailsUrl {required} }}
                ... on StatusContext {{ context state targetUrl {required} }}
            }}
        }} }}'''
        fields.append(f'''pr{index}: repository(owner: {json.dumps(owner)}, name: {json.dumps(repo)}) {{
            pullRequest(number: {number}) {{
                state isDraft headRefOid mergeable mergeStateStatus reviewDecision
                reviewRequests(first: 1) {{ totalCount }}
                mergeQueueEntry {{ position }}
                baseRef {{
                    refUpdateRule {{ requiresConversationResolution requiredStatusCheckContexts }}
                    rules(first: 25) {{ nodes {{ type }} }}
                }}
                commits(last: 1) {{ nodes {{ commit {{ {commit} }} }} }}
                potentialMergeCommit {{ {commit} }}
                reviewThreads(first: {PAGE_SIZE}) {{
                    totalCount pageInfo {{ hasNextPage }}
                    nodes {{ isResolved isOutdated path comments(first: 1) {{ nodes {{ url }} }} }}
                }}
            }}
        }}''')
    return 'query WorkdeskPRs { ' + '\n'.join(fields) + ' }'


def check_status(value):
    if value in PASSING:
        return 'passed'
    if value in RUNNING:
        return 'pending'
    if value in FAILING:
        return 'failed'
    return 'unknown'


def normalise_check(node):
    if 'context' in node:
        name, value, url = node['context'], node.get('state'), node.get('targetUrl')
    else:
        name = node.get('name')
        value = node.get('status') if node.get('status') in RUNNING else node.get('conclusion')
        url = node.get('detailsUrl')
    return {'name': name, 'result': check_status(value), 'state': value, 'url': url,
            'required': node.get('isRequired') is True}


def check_results(pr, required_names):
    head = next(iter((pr.get('commits') or {}).get('nodes') or []), {}) or {}
    head = head.get('commit') or {}
    merge_commit = pr.get('potentialMergeCommit') or {}
    merge_rollup = merge_commit.get('statusCheckRollup') or {}
    use_merge = bool((merge_rollup.get('contexts') or {}).get('totalCount'))
    source = 'test merge commit' if use_merge else 'PR head commit'
    commit = merge_commit if use_merge else head
    rollup = (commit.get('statusCheckRollup') or {}) if use_merge or commit.get('oid') == pr.get('headRefOid') else {}
    contexts = rollup.get('contexts') or {}
    checks = [normalise_check(node) for node in (contexts.get('nodes') or []) if node]
    names = {item['name'] for item in checks}
    checks = [item for item in checks if item['name']]
    more = bool((contexts.get('pageInfo') or {}).get('hasNextPage'))
    status = check_status(rollup.get('state'))
    if not rollup:
        status = 'none' if commit.get('oid') and (use_merge or commit['oid'] == pr.get('headRefOid')) else 'unknown'
    missing = sorted(set(required_names) - names) if not more and status != 'unknown' else []
    return {'items': checks, 'status': status, 'source': source, 'sha': commit.get('oid'),
            'more': more, 'total': contexts.get('totalCount') or len(checks), 'missing': missing}


def normalise(pr, partial):
    base = pr.get('baseRef') or {}
    protection = base.get('refUpdateRule') or {}
    rules = {rule.get('type') for rule in ((base.get('rules') or {}).get('nodes') or []) if rule}
    thread_connection = pr.get('reviewThreads')
    threads = []
    for thread in (thread_connection or {}).get('nodes') or []:
        if not thread or thread.get('isResolved') is not False:
            continue
        first_comment = next(iter((thread.get('comments') or {}).get('nodes') or []), {}) or {}
        threads.append({'path': thread.get('path'), 'outdated': thread.get('isOutdated') is True,
                        'url': first_comment.get('url')})
    queue = pr.get('mergeQueueEntry')
    checks = check_results(pr, protection.get('requiredStatusCheckContexts') or [])
    if partial and checks['status'] == 'none':
        checks.update(status='unknown', missing=[])
    return {
        'state': pr.get('state'), 'draft': pr.get('isDraft'), 'merge_state': pr.get('mergeStateStatus'),
        'mergeable': pr.get('mergeable'), 'review': pr.get('reviewDecision'),
        'checks': checks, 'pending_reviews': (pr.get('reviewRequests') or {}).get('totalCount'),
        'threads': threads, 'threads_known': thread_connection is not None,
        'more_threads': bool(((thread_connection or {}).get('pageInfo') or {}).get('hasNextPage')),
        'requires_resolution': (protection.get('requiresConversationResolution') is True
                                or 'REQUIRED_REVIEW_THREAD_RESOLUTION' in rules),
        'requires_queue': 'MERGE_QUEUE' in rules,
        'queue_position': queue.get('position') if queue else None,
        'partial': partial,
    }


def snapshot(con, tasks, username):
    active = {task['id'] for task in tasks if task['kind'] == 'pr' and task['github_state'] == 'open'}
    result = {}
    for row in con.execute('SELECT * FROM pr_readiness WHERE username=?', (username.lower(),)):
        if row['task_id'] in active:
            result[row['task_id']] = {'checked_at': row['checked_at'], 'unavailable': bool(row['unavailable']),
                                      'missing_since': row['missing_since'],
                                      'data': json.loads(row['data']) if row['data'] else None}
    return result


def fetch_batch(client, batch):
    document = query(batch)
    try:
        return client.graphql(document)
    except github_rate.RateLimited:
        raise
    except (RuntimeError, OSError) as error:
        cause = error.__cause__
        transport = cause.reason if isinstance(cause, URLError) else cause
        if (getattr(error, 'status', None) not in (502, 503, 504)
                and not isinstance(error, (TimeoutError, ConnectionError))
                and not isinstance(transport, (TimeoutError, ConnectionError))):
            raise
    # One retry for a transient read failure. The client checks the shared cooldown again.
    time.sleep(1)
    return client.graphql(document)


def sync(db_conn, client, username, task_ids, utcnow):
    if not callable(getattr(client, 'graphql', None)):
        return [], []
    username = username.lower()
    items = []
    for task_id in task_ids:
        match = PR_ID.fullmatch(task_id)
        if match and int(match[3]) <= 2147483647:
            items.append((task_id, match[1], match[2], int(match[3])))
    if not items:
        return [], []
    with db_conn() as con:
        attempts = dict(con.execute('SELECT task_id, attempted_at FROM pr_readiness WHERE username=?', (username,)))
    items.sort(key=lambda item: attempts.get(item[0], ''))
    warnings, errors = [], []
    if len(items) > MAX_PRS:
        warnings.append(f'PR readiness: checks refreshed for {MAX_PRS} of {len(items)} tracked open PRs. Later syncs rotate coverage.')
    selected = items[:MAX_PRS]
    partial_count = 0
    for start in range(0, len(selected), BATCH_SIZE):
        batch = selected[start:start + BATCH_SIZE]
        try:
            response = fetch_batch(client, batch)
            data = response.get('data') or {}
            source_errors = response.get('errors') or []
            if source_errors and not data:
                raise ValueError(source_errors[0].get('message') or 'GitHub returned a GraphQL error.')
        except github_rate.RateLimited:
            raise
        except (ValueError, RuntimeError, OSError) as error:
            remaining = selected[start:]
            with db_conn() as con:
                mark_unavailable(con, username, (item[0] for item in batch), utcnow())
                # Unsent batches must retain their place ahead of the failed batch.
                con.executemany('UPDATE pr_readiness SET unavailable=1 WHERE username=? AND task_id=?',
                                ((username, item[0]) for item in remaining[len(batch):]))
            first = batch[0][0].removeprefix('gh:')
            affected_count = len(remaining)
            label = 'PR' if affected_count == 1 else 'PRs'
            errors.append(f'PR readiness: batch starting at {first} failed. '
                          f'Checks unavailable for {affected_count} {label}. {error}')
            break
        affected = {error['path'][0] for error in source_errors if error.get('path')}
        batch_partial = any(not error.get('path') for error in source_errors)
        checked_at = utcnow()
        with db_conn() as con:
            for index, (task_id, *_location) in enumerate(batch):
                alias = f'pr{index}'
                pr = (data.get(alias) or {}).get('pullRequest')
                if not pr or not pr.get('state'):
                    reason = next((err.get('type') for err in source_errors
                                   if (err.get('path') or [None])[0] == alias and err.get('type')), 'no PR data')
                    errors.append(f'PR readiness: {task_id.removeprefix("gh:")} could not be refreshed ({reason}).')
                    mark_unavailable(con, username, [task_id], checked_at)
                    continue
                partial = batch_partial or alias in affected
                partial_count += partial
                details = json.dumps(normalise(pr, partial))
                con.execute('''INSERT INTO pr_readiness(username,task_id,data,checked_at,attempted_at,unavailable)
                               VALUES(?,?,?,?,?,0) ON CONFLICT(username,task_id) DO UPDATE SET
                               data=excluded.data, checked_at=excluded.checked_at, attempted_at=excluded.attempted_at,
                               unavailable=0, missing_since=NULL''',
                            (username, task_id, details, checked_at, checked_at))
    if partial_count:
        warnings.append(f'PR readiness: GitHub limited some details for {partial_count} PRs.')
    return errors, warnings
