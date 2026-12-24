"""Recheck review candidates against current public threads and dated activity."""

from datetime import date, datetime, timezone
import json
import re

from . import chat_lookup, work_profile
from ..workspace.work_item_links import WORK_LINK


BATCH_SIZE = 10
MAX_THREADS = 80


def query(keys):
    # Only validated repository names and numbers cross this boundary, never chat text.
    fields = []
    for i, (repo, number) in enumerate(keys):
        owner, name = repo.split('/')
        shared = '''url title createdAt bodyText author { login }
            comments(last: 15) { nodes { url bodyText createdAt author { login } } }'''
        fields.append(f'''r{i}: repository(owner:{json.dumps(owner)}, name:{json.dumps(name)}) {{
            visibility
            issueOrPullRequest(number:{number}) {{
                ... on Issue {{ state {shared} }}
                ... on PullRequest {{
                    state {shared}
                    reviewRequests(first:30) {{ nodes {{ requestedReviewer {{
                        ... on User {{ login }} ... on Team {{ slug }}
                    }} }} }}
                    timelineItems(last:30, itemTypes:[REVIEW_REQUESTED_EVENT]) {{ nodes {{
                        ... on ReviewRequestedEvent {{ createdAt actor {{ login }} requestedReviewer {{
                            ... on User {{ login }} ... on Team {{ slug }}
                        }} }}
                    }} }}
                    reviews(last:15) {{ nodes {{ state submittedAt author {{ login }} }} }}
                }}
            }}
        }}''')
    return 'query ReviewState { viewer { login } ' + ' '.join(fields) + ' }'


def key_for(match):
    if match and chat_lookup.valid(match[1], chat_lookup.REPO) and int(match[3]) <= 2147483647:
        return match[1].lower(), int(match[3])


def snapshots(client, viewer, keys):
    threads = {}
    if not client or not viewer:
        return threads
    for offset in range(0, min(MAX_THREADS, len(keys)), BATCH_SIZE):
        batch = keys[offset:offset + BATCH_SIZE]
        try:
            data = client.graphql(query(batch)).get('data') or {}
        except (OSError, RuntimeError, ValueError):
            break
        if (data.get('viewer') or {}).get('login', '').lower() != viewer:
            return {}
        for i, key in enumerate(batch):
            repo = data.get(f'r{i}') or {}
            thread = repo.get('issueOrPullRequest') or {}
            if repo.get('visibility') == 'PUBLIC' and key_for(WORK_LINK.fullmatch(thread.get('url') or '')) == key:
                threads[key] = thread
    return threads


def nodes(thread, field):
    return [node for node in (thread.get(field) or {}).get('nodes') or [] if node]


def author(row):
    return (row.get('author') or {}).get('login', '').lower()


def last_review(thread, viewer):
    return max((r['submittedAt'] for r in nodes(thread, 'reviews') if author(r) == viewer
                and r.get('submittedAt') and r.get('state') in ('APPROVED', 'CHANGES_REQUESTED', 'COMMENTED')),
               default='')


def current_request(thread, labels, viewer):
    # A formal re-request supersedes an earlier review. Match the active target
    # to its own event, never to the PR creation or last update date.
    targets = [row.get('requestedReviewer') or {} for row in nodes(thread, 'reviewRequests')]
    direct = any(t.get('login', '').lower() == viewer for t in targets)
    teams = {t['slug'] for t in targets if t.get('slug')}
    if not direct and ('review requests including teams' not in labels or len(teams) != 1):
        return None
    for event in reversed(nodes(thread, 'timelineItems')):
        target = event.get('requestedReviewer') or {}
        if (target.get('login', '').lower() == viewer if direct else target.get('slug') in teams):
            return {'at': event.get('createdAt'), 'by': (event.get('actor') or {}).get('login'),
                    'target': 'direct' if direct else 'team', 'team': target.get('slug')}


def github_candidate(thread, item, viewer, start, end, zone):
    reviewed = last_review(thread, viewer)
    request = current_request(thread, item.get('matched_by', []), viewer)
    row = {'url': thread['url'], 'title': thread['title'][:250]}
    if request and request['at'] and request['at'] > reviewed:
        day = work_profile.local_date(request['at'], zone)
        if day and start <= day <= end:
            return {**row, 'request': request, 'date': day.isoformat()}
    # Search fragments can be years older than the latest update.
    mention = re.compile(r'(?<![\w@])@' + re.escape(viewer) + r'(?![\w-])', re.I)
    comments = nodes(thread, 'comments')
    for entry in reversed([thread, *comments]):
        day = work_profile.local_date(entry.get('createdAt'), zone)
        text = entry.get('bodyText') or ''
        match = mention.search(text)
        if not match or not day or not start <= day <= end or author(entry) == viewer:
            continue
        if reviewed >= entry['createdAt']:
            return None
        later = [c for c in comments if c.get('createdAt', '') > entry['createdAt']]
        if any(author(c) == viewer for c in later):
            return None
        return {**row, 'date': day.isoformat(), 'mention': text[max(0, match.start()-180):match.end()+320],
                'by': author(entry), 'comment_url': entry.get('url'),
                'follow_up': [(c.get('bodyText') or '')[:240] for c in later[-2:]]}
    return None


def verify(report, client, zone, scope=None):
    github = report['github']
    viewer = github.get('viewer', '').lower()
    start, end = (date.fromisoformat(report[key]) for key in ('start', 'end'))
    candidates = github.get('results', [])
    links = {}
    for message in report['zulip']['matches']:
        text = '\n'.join([message.get('content', ''), *message.pop('additional_links', [])])
        links[message['id']] = list(dict.fromkeys(key for match in WORK_LINK.finditer(text)
                                                 if (key := key_for(match))))
    keys = [key_for(WORK_LINK.fullmatch(item['url'])) for item in candidates]
    order = dict.fromkeys([*keys, *(key for group in links.values() for key in group)])
    order.pop(None, None)
    if scope:
        order = {k: None for k in order if
                 ('repo' not in scope or k[0] == scope['repo'].lower()) and
                 ('org' not in scope or k[0].split('/')[0] == scope['org'].lower())}
    threads = snapshots(client, viewer, list(order))
    skipped = len(order) - len(threads)
    verified = []
    for key, item in zip(keys, candidates):
        thread = threads.get(key)
        if thread and thread.get('state') == 'OPEN':
            row = github_candidate(thread, item, viewer, start, end, zone)
            if row:
                verified.append(row)
    # Search totals are candidate counts, not the size of the pending queue.
    github['results'] = verified
    for check in github.get('checks', {}).values():
        check.pop('count', None)
    if skipped:
        github['unverified_threads'] = skipped
        if viewer:
            github['status'] = 'partial'
    elif github.get('status') == 'matches' and not verified:
        github['status'] = 'no remaining verified candidates'
    remaining = []
    for message in report['zulip']['matches']:
        linked = links[message['id']]
        if not linked:
            remaining.append(message)
            continue
        sent = datetime.fromtimestamp(message['timestamp'], timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
        # One message can request several reviews. A merged, reviewed or
        # inaccessible PR must not discard the other independent requests.
        eligible = []
        for key in linked:
            thread = threads.get(key)
            if not thread or thread.get('state') != 'OPEN' or last_review(thread, viewer) >= sent:
                continue
            if '/pull/' in thread['url'] and author(thread) == viewer:
                continue
            if any(author(c) == viewer and c.get('createdAt', '') >= sent for c in nodes(thread, 'comments')):
                continue
            eligible.append(thread['url'])
        if eligible:
            message['verified_open'] = eligible
            remaining.append(message)
    report['zulip']['matches'] = remaining
    if not remaining and report['zulip'].get('status') == 'matches':
        report['zulip']['status'] = 'no remaining candidates'
