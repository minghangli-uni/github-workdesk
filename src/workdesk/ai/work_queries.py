"""Account-scoped work lists. The model chooses a view, never the records or identity."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import json
import re

from . import chat_lookup, work_report
from .daily_summary import plain
from ..github import contributions, pr_readiness, visibility
from ..workspace.work_item_links import WORK_LINK

VIEWS = {
    'prs': 'Open PRs you authored', 'reviews': 'PRs requesting your review',
    'issues': 'Open issues assigned to you', 'authored_issues': 'Open issues you authored',
    'attention': 'PRs needing attention', 'priorities': 'Your priorities',
    'notifications': 'Notifications', 'completed': 'Completed work',
    'activity': 'Work activity', 'contributions': 'Contributions',
}
GUIDE = """Classify the latest user request in any language. Return JSON only.
Use {"view":"other"} for general chat, writing, saving work, how-to questions, other people,
specific item details, Zulip, mentions, profiles, project research or complex reports.
For a list, summary or count of the user's own work choose one view:
prs = my open pull requests (authored by me, including drafts)
reviews = only when someone specifically requested my review of their PR. My own open PRs are always prs.
issues = open issues assigned to me
authored_issues = open issues I created
attention = PRs needing attention, blockers or failing checks
priorities = what to prioritize or work on next
notifications = my GitHub inbox
completed = my finished or merged work
activity = what I did or accomplished, read-only summary of work including submitted reviews
contributions = my contributions
If the user wants to add, record or log a task, always choose other.
Use earlier questions ONLY for follow-ups. Never guess an account. Output fields:
view, repo (literal owner/name from request or ""), org (explicit organization or ""),
drafts ("all" even when asked to MARK drafts, "only" or "exclude" for explicit filtering),
period ("selected" for the selected date range or no dates, "all" for explicit all-time requests, today, yesterday, this_week, last_week, this_month, last_month,
last_7_days, last_14_days, last_30_days, year_to_date, previous_year, or range).
Set language to the ISO 639-1 code of the latest user message (for example en or zh).
Use range ONLY for explicit calendar dates. Use selected for current lists without a date filter. Set start and end to empty strings except for range (YYYY-MM-DD). Use other for unsupported filters.
"""
SCHEMA = {'type': 'object', 'properties': {
    'view': {'type': 'string', 'enum': [*VIEWS, 'other']},
    'repo': {'type': 'string'}, 'org': {'type': 'string'},
    'drafts': {'type': 'string', 'enum': ['all', 'only', 'exclude']},
    'period': {'type': 'string', 'enum': ['selected', 'all', 'today', 'yesterday', 'this_week', 'last_week',
        'this_month', 'last_month', 'last_7_days', 'last_14_days', 'last_30_days', 'year_to_date', 'previous_year', 'range']},
    'start': {'type': 'string'}, 'end': {'type': 'string'},
    'language': {'type': 'string'},
}, 'required': ['view', 'repo', 'org', 'drafts', 'period', 'language'], 'additionalProperties': False}
LIVE = {'prs': 'author', 'reviews': 'review-requested', 'issues': 'assignee', 'authored_issues': 'author'}
REPO_TEXT = re.compile(r'(?<![\w./-])([a-z0-9-]+/[a-z0-9_.-]+)', re.I | re.ASCII)


def dates(plan, today):
    period = plan.get('period', 'all')
    if period == 'range':
        result = work_report.report_range(plan, today)
    elif period in ('selected', 'all'):
        return None
    elif period == 'today':
        result = today, today
    elif period == 'yesterday':
        result = (today - timedelta(days=1),) * 2
    elif period in ('this_month', 'last_month'):
        end = today if period == 'this_month' else today.replace(day=1) - timedelta(days=1)
        result = end.replace(day=1), end
    elif period in ('this_week', 'last_week'):
        monday = today - timedelta(days=today.weekday())
        result = (monday, today) if period == 'this_week' else (monday - timedelta(days=7), monday - timedelta(days=1))
    else:
        result = work_report.report_range({'period': period}, today)
    if not result:
        raise ValueError
    return result


def interpret(generate, messages, today, selected=None):
    questions = [m['content'] for m in messages[-5:] if m['role'] == 'user']
    prompt = f'Workspace date {today}.\n' + '\n'.join('User: ' + q for q in questions)
    if selected is not None:
        if (not isinstance(selected, dict) or set(selected) != {'start', 'end'}
                or not work_report.report_range(selected, today)):
            raise ValueError
        # Exposing the picker values here makes small models copy them into unrelated open lists.
        prompt = ("The app handles the date picker. Use period selected for the selected range and "
                  "whenever no dates are requested. Never guess its dates or assume a rolling window.\n" + prompt)
    raw = generate([{'role': 'user', 'content': prompt}], GUIDE)
    plan = chat_lookup.read_json_object(raw)
    if not plan:
        raise ValueError
    if plan.get('view') == 'other':
        return None
    if (any(not isinstance(v, str) for v in plan.values()) or plan.get('view') not in VIEWS
            or plan.keys() - SCHEMA['properties'].keys() or plan.get('drafts', 'all') not in ('all', 'only', 'exclude')):
        raise ValueError
    repo, org = plan.get('repo', '').lower(), plan.get('org', '').lower()
    explicit = {r.lower().rstrip('.') for r in REPO_TEXT.findall(questions[-1])}
    if (repo and (not chat_lookup.valid(repo, chat_lookup.REPO) or repo == 'owner/repo'
                  or repo not in {r.lower().rstrip('.') for r in REPO_TEXT.findall(prompt)})
            or explicit and explicit != {repo}
            or org and (repo or not chat_lookup.valid(org, chat_lookup.ORG)
                        or not re.search(rf'(?<![\w-]){re.escape(org)}(?![\w-])', prompt, re.I))):
        raise ValueError
    if (selected is not None and plan.get('period', 'selected') == 'selected'
            and plan['view'] in ('activity', 'contributions', 'completed', 'notifications')):
        plan.update(period='range', **selected)
    return dict(view=plan['view'], repo=repo, org=org, drafts=plan.get('drafts', 'all'), dates=dates(plan, today),
                language=plan.get('language', 'en'))


def scoped(repo, plan):
    return (chat_lookup.valid(repo, chat_lookup.REPO) and (not plan['repo'] or repo.lower() == plan['repo'])
            and (not plan['org'] or repo.lower().split('/')[0] == plan['org']))


def instant(stamp):
    try:
        return datetime.fromisoformat(stamp.replace('Z', '+00:00'))
    except (ValueError, AttributeError):
        return None


def live_rows(client, user, plan):
    view = plan['view']
    pr = view in ('prs', 'reviews')
    terms = ['is:public', 'is:open', 'is:pr' if pr else 'is:issue', f'{LIVE[view]}:{user}']
    terms += [key + ':' + plan[key] for key in ('org', 'repo') if plan[key]]
    items, complete = client.search(' '.join(terms))
    rows = []
    for item in items:
        match = WORK_LINK.fullmatch(chat_lookup.github_url(item))
        if (not match or match[2] != ('pull' if pr else 'issues') or not scoped(match[1], plan)
                or item.get('state') != 'open' or str(item.get('number')) != match[3]
                or LIVE[view] == 'author' and (item.get('user') or {}).get('login', '').lower() != user
                or view == 'issues' and not any(a.get('login', '').lower() == user for a in item.get('assignees', []))):
            complete = False
            continue
        rows.append(dict(repo=match[1], title=item['title'], url=match[0], stamp=item.get('created_at'),
                         draft=item.get('draft') if pr else None, pr=pr, labels=[]))
    # Search can omit the draft field. One additional filtered search avoids a request per PR.
    if pr and any(type(row['draft']) is not bool for row in rows):
        try:
            drafts, exhaustive = client.search(' '.join(terms + ['draft:true']))
            urls = {chat_lookup.github_url(item).lower() for item in drafts}
            for row in rows:
                if type(row['draft']) is not bool:
                    row['draft'] = True if row['url'].lower() in urls else False if exhaustive else None
        except (OSError, RuntimeError, ValueError):
            complete = False
    return rows, complete


def blockers(snapshot, updated):
    data = snapshot.get('data') or {}
    checked = instant(snapshot.get('checked_at'))
    if (not checked or not checked.tzinfo or snapshot.get('missing_since') or snapshot.get('unavailable')
            or data.get('state') != 'OPEN' or datetime.now(timezone.utc) - checked > timedelta(days=1)
            or updated and updated.tzinfo and checked < updated):
        return []
    return [label for label, active in (
        ('Changes requested', data.get('review') == 'CHANGES_REQUESTED'),
        ('Merge conflict', data.get('mergeable') == 'CONFLICTING'),
        ('Checks failed', data.get('checks', {}).get('status') == 'failed'),
        ('Unresolved feedback', data.get('threads')),
    ) if active]


def account_roles(con, user):
    roles = defaultdict(list)
    for task_id, role in con.execute('SELECT task_id,role FROM github_task_roles WHERE username=?', (user,)):
        roles[task_id].append(role)
    return roles


def saved_rows(con, user, plan, today):
    view = plan['view']
    rows = []
    if view in ('activity', 'contributions'):
        for item in contributions.snapshot(con)['items']:
            for event in item.get('evidence', []):
                kind = {'author': 'Opened PR', 'review': 'Reviewed', 'commit': 'Commit'}.get(event.get('type'))
                if kind:
                    rows.append(dict(repo=item['repo'], url=item['url'], title=item['title'],
                                     stamp=event['date'], labels=[kind]))
    if view in ('priorities', 'notifications'):
        for item in con.execute('SELECT * FROM visible_notifications WHERE username=? ORDER BY updated_at DESC', (user,)):
            if view == 'priorities' and not item['unread']:
                continue
            rows.append(dict(repo=item['repo'], url=item['url'], title=item['title'], stamp=item['updated_at'],
                             labels=['Unread' if item['unread'] else 'Read', item['reason'].replace('_', ' ')]))
    if view in ('notifications', 'contributions'):
        return rows
    tasks = list(con.execute("SELECT * FROM tasks WHERE source='github' ORDER BY updated_at DESC"))
    readiness = pr_readiness.snapshot(con, tasks, user)
    roles = account_roles(con, user)
    for task in tasks:
        if task['id'] not in roles:
            continue
        task = dict(task)
        for role in ('author', 'review', 'assigned'):
            task['role_' + role] = role in roles[task['id']]
        pr = task['kind'] == 'pr'
        authored = task['role_author']
        requested = pr and task['role_review']
        state = task['github_state']
        stamp = task['created_at']
        labels = []
        if view in LIVE:
            if (state != 'open' or pr != (view in ('prs', 'reviews'))
                    or not task[{'author':'role_author', 'review-requested':'role_review',
                                 'assignee':'role_assigned'}[LIVE[view]]]):
                continue
        elif view in ('activity', 'completed'):
            if not authored:
                continue
            if state in ('merged', 'closed', 'closed_unknown'):
                stamp = task['closed_at']
                labels.append('Merged' if state == 'merged' else 'Closed')
            elif view == 'activity' and state == 'open':
                labels.append('Opened')
            else:
                continue
        else:
            if state != 'open' or not (requested or authored or task['role_assigned']):
                continue
            stamp = task['updated_at']
            if requested:
                labels.append('Review requested')
            if view == 'priorities':
                if task['due_date'] and task['due_date'] <= today.isoformat():
                    labels.append('Due ' + task['due_date'])
                if task['role_assigned']:
                    labels.append('Assigned')
        if authored and pr and state == 'open' and view in ('attention', 'priorities', 'prs'):
            labels.extend(blockers(readiness.get(task['id'], {}), instant(task['updated_at'])))
        if view in ('attention', 'priorities') and not labels:
            continue
        rows.append(dict(repo=task['repo'], url=task['url'], title=task['title'], stamp=stamp,
                         pr=pr and state == 'open', draft=bool(task['is_draft']), labels=labels))
    return rows


def rank(row):
    labels = row['labels']
    if any(label.startswith('Due ') for label in labels):
        return 0
    if any(label in labels for label in ('Review requested', 'review requested', 'Changes requested',
                                         'Checks failed', 'Merge conflict', 'mention')):
        return 1
    return 2 if 'Read' not in labels else 3


# Localize generated labels, never source titles, URLs, identities or counts.
ZH = {
    'Open PRs you authored': '你提交的开放 PR', 'PRs requesting your review': '等你审查的 PR',
    'Open issues assigned to you': '分配给你的开放 Issue', 'Open issues you authored': '你创建的开放 Issue',
    'PRs needing attention': '需要关注的 PR', 'Your priorities': '优先事项', 'Notifications': '通知',
    'Completed work': '已完成的工作', 'Work activity': '工作动态', 'Contributions': '贡献',
    'Drafts only': '仅草稿', 'Excluding drafts': '不含草稿', 'opened': '创建时间',
    'Draft status unknown': '草稿状态未知', 'Draft': '草稿', 'Changes requested': '需要修改',
    'Merge conflict': '合并冲突', 'Checks failed': '检查失败', 'Unresolved feedback': '有未解决的反馈',
    'Assigned': '已分配', 'Review requested': '待审查', 'review requested': '待审查',
    'Opened PR': '提交 PR', 'Opened': '已创建', 'Reviewed': '已审查', 'Commit': '提交',
    'Unread': '未读', 'Read': '已读', 'Merged': '已合并', 'Closed': '已关闭',
    'No matching items in this source.': '此来源中没有匹配的记录。',
    'Public GitHub · live search.': 'GitHub 公开数据 · 实时查询。',
    'Public GitHub. Partial results.': 'GitHub 公开数据 · 结果不完整。',
    'Saved public work only. Coverage may be incomplete.': '仅包含已保存的公开记录，结果可能不完整。',
    'Some records could not be verified.': '部分记录未能核实。',
}


def render(rows, plan, zone, coverage):
    view, period = plan['view'], plan['dates']
    unique = {}
    incomplete = False
    for row in rows:
        repo = row['repo']
        if not scoped(repo, plan):
            continue
        url = row['url'].split('#')[0]
        match = WORK_LINK.fullmatch(url)
        if (not url.lower().startswith('https://github.com/' + repo.lower() + '/') or
                not (match or re.fullmatch(r'https://github\.com/[\w.-]+/[\w.-]+/(?:commit/[a-f0-9]{7,64}|discussions/\d+)', url))):
            incomplete = True
            continue
        stamp = instant(row.get('stamp'))
        day = stamp.astimezone(zone).date() if stamp else None
        if period and (not day or not period[0] <= day <= period[1]):
            incomplete |= not day
            continue
        if plan['drafts'] != 'all' and (not row.get('pr') or row.get('draft') is not (plan['drafts'] == 'only')):
            incomplete |= row.get('draft') is None
            continue
        key = url.lower()
        if key in unique:
            row['labels'] = list(dict.fromkeys(unique[key]['labels'] + row['labels']))
            day = max(day or date.min, unique[key]['day'])
        unique[key] = dict(row, url=url, number=match[3] if match else '', day=day or date.min)
    ordered = sorted(unique.values(), key=lambda row: (rank(row), -row['day'].toordinal()))
    zh = plan.get('language', '').lower().split('-')[0] == 'zh'

    def label(value):
        return ZH.get(value, value) if zh else value

    title = label(VIEWS[view])
    if plan['drafts'] != 'all':
        title += ' · ' + label('Drafts only' if plan['drafts'] == 'only' else 'Excluding drafts')
    if plan['repo'] or plan['org']:
        title += ' · ' + plain(plan['repo'] or plan['org'])
    if period:
        if view in LIVE:
            title += ' · ' + label('opened')
        title += ' · ' + ' – '.join(dict.fromkeys(map(str, period)))
    counts = [str(len(ordered))]
    if view in ('prs', 'reviews', 'attention') and plan['drafts'] == 'all':
        drafts = sum(row.get('draft') is True for row in ordered)
        unknown = sum(row.get('draft') is None for row in ordered)
        counts.append(f'{drafts} 个草稿' if zh else f'{drafts} draft' + ('' if drafts == 1 else 's'))
        if unknown:
            counts.append(f'{unknown} ' + label('Draft status unknown'))
    blocks = [f"**{title}** · " + ' · '.join(counts)]
    if incomplete:
        coverage += ' Some records could not be verified.'
    if zh:
        for source, translated in ZH.items():
            if source.endswith('.'):
                coverage = coverage.replace(source, translated)
    blocks.append('_' + plain(coverage) + '_')
    if not ordered:
        return '\n\n'.join(blocks + [label('No matching items in this source.')])
    groups = defaultdict(list)
    budget = 10500
    shown = 0
    for row in ordered:
        labels = list(row['labels'])
        if row.get('pr') and row.get('draft') is not False:
            labels.insert(0, 'Draft' if row.get('draft') else 'Draft status unknown')
        prefix = ('#' + row['number'] + ' ') if row['number'] else ''
        title = plain(row['title'][:180]) or 'Untitled'
        line = f"- [{prefix}{title}]({row['url']})"
        if labels:
            line += ' · **' + plain(' · '.join(map(label, labels))) + '**'
        group = row['repo'].lower()
        budget -= len(line) + len(group) + 20
        if budget < 0:
            break
        groups[group].append(line)
        shown += 1
    if shown < len(ordered):
        blocks.append(f'Showing {shown} of {len(ordered)}. Narrow the repository or date range for more.')
    for repo, lines in groups.items():
        blocks.append(f'### {plain(repo)} ({len(lines)})\n' + '\n'.join(lines))
    return '\n\n'.join(blocks)


def answer(con, client, settings, plan, today, zone, public_repositories):
    try:
        login = chat_lookup.verified_profile(client).get('login') if client else None
    except (OSError, RuntimeError, ValueError):
        login = None
    if not chat_lookup.valid(login, chat_lookup.ORG):
        return 'I couldn’t verify your GitHub account. Check your connection and retry after any GitHub cooldown.'
    user = login.lower()
    if contributions.account(con) not in ('', user):
        return 'Your signed-in GitHub account differs from Workdesk. Check Settings and sync GitHub again.'
    view = plan['view']
    if view == 'priorities' and plan['dates'] == (today, today):
        # Today's queue includes overdue work and outstanding requests from previous days.
        plan = dict(plan, dates=None)
    if view in LIVE:
        try:
            rows, complete = live_rows(client, user, plan)
        except (OSError, RuntimeError, ValueError):
            pass
        else:
            coverage = 'Public GitHub' + ('. Partial results.' if not complete else ' · live search.')
            return render(rows, plan, zone, coverage)
    if settings.get('last_synced_user', '').lower() != user:
        return 'No matching account snapshot is available. Sync GitHub first.'
    rows = [row for row in saved_rows(con, user, plan, today) if scoped(row['repo'], plan)]
    if not rows and view not in ('notifications', 'contributions') and not account_roles(con, user):
        return 'Sync GitHub to verify saved task roles for this account.'
    scope = visibility.Scope(con)
    candidates = sorted({row['repo'].lower() for row in rows if scope.allows(row['repo'])})
    public = public_repositories(client, candidates)
    run = con.execute('SELECT status,finished_at FROM sync_runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1').fetchone()
    coverage = 'Saved public work only. Coverage may be incomplete.'
    if run:
        coverage += f" Last sync {run['finished_at']} ({run['status']})."
    if view in LIVE:
        coverage = 'Live search unavailable. ' + coverage
    if view in ('attention', 'priorities'):
        coverage += ' Checks and feedback use available PR snapshots from the last 24 hours.'
    if view == 'activity':
        coverage += ' Select Daily Work to include personal entries.'
    if len(public) < len(candidates):
        coverage += ' Private or unverified repositories omitted.'
    if candidates and not public:
        return 'No matching repositories could be verified as public. Retry after syncing or select a source in More sources.'
    return render([row for row in rows if row['repo'].lower() in public], plan, zone, coverage)


def snapshot_query(payload, generate, today, zone):
    """Read only the selected browser snapshot, including any explicitly shared private work."""
    data = json.loads(payload['context'])
    if not isinstance(data, dict) or not isinstance(data.get('groups'), dict):
        raise ValueError
    starter = data.get('starter')
    if starter in ('prs', 'reviews', 'issues', 'notifications'):
        plan = dict(view=starter, repo='', org='', drafts='all', dates=None)
    else:
        plan = interpret(generate, payload['messages'], today)
    if not plan or plan['view'] not in data['groups']:
        return None
    rows = data['groups'][plan['view']]
    if not isinstance(rows, list) or not isinstance(data.get('coverage'), str):
        raise ValueError
    for row in rows:
        if (not isinstance(row, dict) or any(not isinstance(row.get(k), str) for k in ('url', 'title', 'repo'))
                or not isinstance(row.get('labels'), list) or not all(isinstance(s, str) for s in row['labels'])
                or type(row.get('draft')) not in (bool, type(None))):
            raise ValueError
    return render(rows, plan, zone, data['coverage'])
