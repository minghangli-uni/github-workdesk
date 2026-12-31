"""Resolve the action and actor for a GitHub notification using bounded reads."""

from datetime import datetime
from http.client import HTTPException
import re
import time

from ..github import rate_limit as github_rate
from ..workspace.work_item_links import WORK_LINK


MAX_REQUESTS = 8
LOOKUP_SECONDS = 8
EVENT_SKEW_SECONDS = 30
REVIEW_LABELS = {
    'APPROVED': 'Approved',
    'CHANGES_REQUESTED': 'Changes requested',
    'COMMENTED': 'Commented',
    'DISMISSED': 'Review dismissed',
    'PENDING': 'Pending review',
}


def review_state(review):
    state = review.get('state')
    return state.strip().upper() if isinstance(state, str) else ''


def login(user):
    value = user.get('login') if isinstance(user, dict) else None
    if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}(?:\[bot\])?', value):
        return value
    return ''


def commit_identity(commit, role):
    account = login(commit.get(role))
    if account:
        return '@' + account
    git = commit.get('commit')
    identity = git.get(role) if isinstance(git, dict) else None
    name = identity.get('name') if isinstance(identity, dict) else None
    if isinstance(name, str) and name.strip() and '@' not in name:
        return ' '.join(name.split())[:60] + ' (Git name)'
    return ''


def time_distance(value, reference, *, past_only=False):
    if not isinstance(value, str):
        return float('inf')
    try:
        timestamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if past_only and timestamp > reference:
            return float('inf')
        return abs((timestamp - reference).total_seconds())
    except (ValueError, TypeError):
        return float('inf')


class Lookup:
    def __init__(self, client, username, preview=None):
        self.preview = preview
        self.client = client
        self.username = username
        self.teams = None
        self.pull_requests = {}
        self.remaining = MAX_REQUESTS
        self.deadline = time.monotonic() + LOOKUP_SECONDS

    def available(self):
        return self.remaining > 0 and time.monotonic() < self.deadline

    def get(self, route, params=None):
        if not self.available():
            return None, {}
        self.remaining -= 1
        try:
            return self.client.get(route, params, timeout=max(0.1, min(3, self.deadline - time.monotonic())))
        except github_rate.RateLimited:
            self.remaining = 0
        except (RuntimeError, OSError, ValueError, HTTPException):
            # The event is still useful if its optional metadata cannot be read.
            pass
        return None, {}

    def review_target(self, event):
        if login(event.get('requested_reviewer')).lower() == self.username:
            return 'your review'
        team = event.get('requested_team')
        if not isinstance(team, dict) or not isinstance(team.get('id'), int):
            return ''
        if self.teams is None:
            self.teams = {}
            for page in (1, 2):
                memberships, headers = self.get('/user/teams', {'per_page': 100, 'page': page})
                if not isinstance(memberships, list):
                    break
                for entry in memberships:
                    if not isinstance(entry, dict) or not isinstance(entry.get('id'), int):
                        continue
                    org = login(entry.get('organization'))
                    slug = entry.get('slug')
                    if org and isinstance(slug, str) and re.fullmatch(r'[A-Za-z0-9-]{1,100}', slug):
                        self.teams[entry.get('id')] = f'{org}/{slug}'
                if 'rel="next"' not in headers.get('Link', ''):
                    break
        name = self.teams.get(team['id'])
        return f'review from @{name}' if name else ''

    def issue_events(self, repo, number, *, timeline=False):
        route = f'/repos/{repo}/issues/{number}/' + ('timeline' if timeline else 'events')
        events, headers = self.get(route, {'per_page': 100})
        if not isinstance(events, list):
            return []
        if last := re.search(r'[?&]page=([1-9][0-9]{0,7})[^>]*>;\s*rel="last"', headers.get('Link', '')):
            latest, _ = self.get(route, {'per_page': 100, 'page': int(last[1])})
            if not isinstance(latest, list):
                return []
            events = [*events, *latest]
        return events

    def review_request(self, events, updated):
        candidates = set()
        exact = set()
        for event in events:
            if not isinstance(event, dict) or event.get('event') != 'review_requested':
                continue
            distance = time_distance(event.get('created_at'), updated)
            if distance > EVENT_SKEW_SECONDS:
                continue
            requester = login(event.get('review_requester')) or login(event.get('actor'))
            target = self.review_target(event) if requester else ''
            if target:
                label = f'@{requester} requested {target}'
                candidates.add(label)
                if distance == 0:
                    exact.add(label)
        matches = exact or candidates
        return next(iter(matches)) if len(matches) == 1 else ''

    def closing_activity(self, events, kind, updated, comment_distance, *, item=None):
        actions = ('closed', 'reopened', 'merged') if kind == 'pull' else ('closed', 'reopened')
        nearest = []
        merges = []
        best = float('inf')
        for event in events:
            if not isinstance(event, dict) or event.get('event') not in actions:
                continue
            distance = time_distance(event.get('created_at'), updated, past_only=event['event'] == 'merged')
            if distance > EVENT_SKEW_SECONDS or distance >= comment_distance:
                continue
            if event['event'] == 'merged':
                merges.append(event)
            if distance < best:
                best, nearest = distance, []
            if distance == best:
                nearest.append(event)
        if not nearest or any(event['event'] == 'reopened' for event in nearest):
            return ''
        # GitHub can emit "closed" a second after "merged". The nearest event
        # identifies a closure, but cannot by itself establish the merge outcome.
        pr = self.pull_request(item) if kind == 'pull' and item else {}
        merged_at = pr.get('merged_at') or (pr.get('closed_at') if pr.get('merged') is True else None)
        merge_distance = time_distance(merged_at, updated, past_only=True)
        if merges or (merge_distance <= EVENT_SKEW_SECONDS and merge_distance < comment_distance):
            actors = {login(event.get('actor')) for event in merges}
            actor = login(pr.get('merged_by')) or (next(iter(actors)) if len(actors) == 1 else '')
            return f'@{actor} merged this PR' if actor else 'PR merged'
        actors = {login(event.get('actor')) for event in nearest}
        actor = next(iter(actors)) if len(actors) == 1 else ''
        if kind == 'pull':
            closed = f'@{actor} closed this PR' if actor else 'PR closed'
            if pr.get('merged') is False and not pr.get('merged_at'):
                return closed + ' without merging'
            return closed
        return f'@{actor} closed this issue' if actor else 'Issue closed'

    def mentions_me(self, comment):
        body = comment.get('body')
        return isinstance(body, str) and bool(re.search(
            rf'(?<![\w@])@{re.escape(self.username)}(?![\w/-])', body, re.I))

    def comment_label(self, comment, prefix, reason):
        actor = login(comment.get('user'))
        mention = ' · mentioned you' if reason == 'mention' and self.mentions_me(comment) else ''
        if prefix == 'pullrequestreview-':
            # A review's outcome belongs to this submission, not the current PR head.
            state = review_state(comment)
            outcome = REVIEW_LABELS.get(state)
            if not actor:
                return outcome + mention if outcome else ''
            # A dismissed review names the reviewer, not the person who dismissed it.
            label = 'Review dismissed · reviewer' if state == 'DISMISSED' else (outcome or 'PR review') + ' by'
        elif not actor:
            return ''
        elif comment.get('in_reply_to_id'):
            label = 'Reply by'
        else:
            label = 'Review comment by' if prefix == 'discussion_r' else 'Comment by'
        if self.preview:
            self.preview(self.username, comment)
        return f'{label} @{actor}{mention}'

    def comment_activity(self, repo, number, link, updated, reason):
        anchor = link.partition('#')[2]
        for prefix, route in (
            ('issuecomment-', 'issues/comments'),
            ('discussion_r', 'pulls/comments'),
            ('pullrequestreview-', f'pulls/{number}/reviews'),
        ):
            if not anchor.startswith(prefix) or not anchor[len(prefix):].isdigit():
                continue
            comment, _ = self.get(f'/repos/{repo}/{route}/{anchor[len(prefix):]}')
            if not isinstance(comment, dict) or str(comment.get('html_url', '')).casefold() != link.casefold():
                break
            distance = min(time_distance(comment.get('submitted_at') or comment.get('created_at'), updated),
                           time_distance(comment.get('updated_at'), updated))
            # An undated or stale comment cannot prove a new personal mention.
            current = distance <= EVENT_SKEW_SECONDS
            activity = self.comment_label(comment, prefix, reason if current else '')
            if activity:
                return activity, distance
            break
        return '', float('inf')

    def recent_pr_comment(self, item, repo, number, updated, timeline):
        """Recover a missing or stale notification link without storing message bodies."""
        candidates = {}
        parent_reviews = {}

        def consider(comment, prefix):
            identifier = comment.get('id')
            if type(identifier) is not int or identifier <= 0:
                return
            link = f"{item['url']}#{prefix}{identifier}"
            if str(comment.get('html_url')).casefold() != link.casefold():
                return
            # A later reply can arrive between reading the feed and reading this PR.
            created = comment.get('submitted_at') or comment.get('created_at')
            distance = min(time_distance(created, updated, past_only=True),
                           time_distance(comment.get('updated_at'), updated, past_only=True))
            if distance > EVENT_SKEW_SECONDS:
                return
            activity = self.comment_label(comment, prefix, item['reason'])
            if activity:
                direct = item['reason'] == 'mention' and self.mentions_me(comment)
                # Approvals and change requests are meaningful even without prose.
                empty_review = prefix == 'pullrequestreview-' and not comment.get('body')
                placeholder = empty_review and review_state(comment) not in ('APPROVED', 'CHANGES_REQUESTED', 'DISMISSED')
                check_inline = (empty_review and (placeholder or distance > 0)) or (item['reason'] == 'mention' and not direct)
                candidates[link] = ((not direct, placeholder, distance), activity, check_inline)
                parent = comment.get('pull_request_review_id')
                if prefix == 'discussion_r' and type(parent) is int:
                    parent_reviews[link] = f"{item['url']}#pullrequestreview-{parent}"

        for event in timeline:
            if not isinstance(event, dict):
                continue
            if event.get('event') == 'commented':
                consider(event, 'issuecomment-')
            elif event.get('event') == 'reviewed':
                consider(event, 'pullrequestreview-')

        # Inline replies are separate from the review summary in GitHub's timeline.
        if all(check_inline for _, _, check_inline in candidates.values()):
            comments, _ = self.get(f'/repos/{repo}/pulls/{number}/comments',
                                   {'sort': 'updated', 'direction': 'desc', 'per_page': 30})
            if isinstance(comments, list):
                for comment in comments:
                    if isinstance(comment, dict):
                        consider(comment, 'discussion_r')
        if not candidates:
            return ''
        best = min(rank for rank, _, _ in candidates.values())
        matches = [(link, label) for link, (rank, label, _) in candidates.items() if rank == best]
        if len(matches) != 1:
            # Inline comments published together often share the exact timestamp.
            # Link to their verified submission instead of picking a random line.
            parents = {parent_reviews.get(link, link) for link, _ in matches}
            if len(parents) != 1:
                return ''
            parent = parents.pop()
            if parent not in candidates or '#pullrequestreview-' not in parent:
                return ''
            matches = [(parent, candidates[parent][1])]
        item['comment_url'], activity = matches[0]
        return activity

    def push_actor(self, head, sha, updated):
        # The author and committer fields do not identify who pushed a branch.
        source = head.get('repo')
        repo = source.get('full_name') if isinstance(source, dict) else None
        branch = head.get('ref')
        if (not isinstance(repo, str) or not re.fullmatch(r'[\w.-]+/[\w.-]+', repo, re.ASCII)
                or any(part in ('.', '..') for part in repo.split('/'))
                or not isinstance(branch, str) or not branch):
            return '', False
        ref = 'refs/heads/' + branch
        events, _ = self.get(f'/repos/{repo}/activity', {'ref': ref, 'per_page': 20, 'direction': 'desc'})
        if isinstance(events, list):
            for event in events:
                if not isinstance(event, dict) or event.get('ref') != ref:
                    continue
                # An older push of the same SHA may belong to a previous branch incarnation.
                if event.get('activity_type') in ('push', 'force_push') and event.get('after') == sha:
                    distance = time_distance(event.get('timestamp'), updated, past_only=True)
                    return login(event.get('actor')), distance <= EVENT_SKEW_SECONDS
                break
        return '', False

    def pull_request(self, item):
        url = item['url']
        match = WORK_LINK.fullmatch(url)
        if not match or match[2] != 'pull' or any(part in ('.', '..') for part in match[1].split('/')):
            return {}
        pr = item.get('followed_pr')
        if pr is None:
            if url in self.pull_requests:
                return self.pull_requests[url]
            pr, _ = self.get(f'/repos/{match[1]}/pulls/{match[3]}')
        if not isinstance(pr, dict) or str(pr.get('html_url', '')).casefold() != url.casefold():
            pr = {}
        self.pull_requests[url] = pr
        return pr

    def with_opener(self, item, activity):
        if not activity:
            return activity
        opener = login(self.pull_request(item).get('user'))
        if opener and item.get('comment_url'):
            return f'{activity}\nPR opened by @{opener}'
        return f'PR opened by @{opener}\n{activity}' if opener else activity

    def pr_activity(self, item, repo, updated):
        pr = self.pull_request(item)
        opener = login(pr.get('user'))
        head = pr.get('head')
        sha = head.get('sha') if isinstance(head, dict) else None
        if not isinstance(sha, str) or not re.fullmatch('[0-9a-f]{40}', sha):
            if opener and time_distance(pr.get('created_at'), updated) <= EVENT_SKEW_SECONDS:
                return f'@{opener} opened this PR'
            return f'PR author · @{opener}' if opener else ''

        # A thread can retain a mention reason across updates. Its head alone
        # cannot tell us that the mention was a push.
        pusher, recent_push = self.push_actor(head, sha, updated)
        if item['reason'] in ('mention', 'team_mention') and not recent_push:
            return f'PR opened by @{opener}' if opener else ''

        # Pin this card to the head observed during polling, including after Focus Mode replay.
        item['commit_url'] = f"{item['url']}/commits/{sha}"
        item['comment_url'] = ''
        commits, _ = self.get(f'/repos/{repo}/commits', {'sha': sha, 'per_page': 1})
        commit = commits[0] if isinstance(commits, list) and commits else None
        if not isinstance(commit, dict) or commit.get('sha') != sha:
            commit = {}
        author = commit_identity(commit, 'author')
        committer = commit_identity(commit, 'committer')
        lines = [f'PR opened by @{opener}'] if opener else []
        lines.append(f'Latest commit {sha[:7]}' + (f' by {author}' if author else ''))
        if committer and committer != author:
            lines.append(f'Committed by {committer}')
        if pusher:
            lines.append(f'Pushed by @{pusher}')
        return '\n'.join(lines)

    def activity(self, item):
        match = WORK_LINK.fullmatch(item['url'])
        if not match:
            return ''
        repo, kind, number = match.groups()
        updated = datetime.fromisoformat(item['updated_at'].replace('Z', '+00:00'))
        reason = item['reason']
        if reason == 'contribution' and time_distance(item.get('followed_closed_at'), updated) > EVENT_SKEW_SECONDS:
            return self.pr_activity(item, repo, updated) if kind == 'pull' else ''
        link = item['comment_url']
        comment, distance = self.comment_activity(repo, number, link, updated, reason) if link else ('', float('inf'))
        if distance == 0:
            return self.with_opener(item, comment)
        timeline = (kind == 'pull' and reason in ('mention', 'team_mention', 'comment', 'author', 'subscribed', 'manual')
                    and (not link or EVENT_SKEW_SECONDS < distance < float('inf')))
        events = self.issue_events(repo, number, timeline=timeline)
        closure = self.closing_activity(events, kind, updated, distance, item=item)
        if closure:
            item['comment_url'] = ''
            return self.with_opener(item, closure)
        if reason in ('state_change', 'contribution'):
            return ''
        if kind == 'pull' and reason == 'review_requested':
            request = self.review_request(events, updated)
            if request:
                return self.with_opener(item, request)
            # GitHub can retain a review-request reason on a later reply.
            link = item['latest_comment_link']
            comment, distance = self.comment_activity(repo, number, link, updated, reason) if link else ('', float('inf'))
            if comment and distance <= EVENT_SKEW_SECONDS:
                item['comment_url'] = link
                return self.with_opener(item, comment)
        # A push can carry the previous conversation's latest_comment_url.
        # Keep the original link if GitHub did not supply a usable comment timestamp.
        if kind != 'pull' or (link and (distance == float('inf') or distance <= EVENT_SKEW_SECONDS)):
            return self.with_opener(item, comment)
        if timeline or reason == 'review_requested':
            item['comment_url'] = ''
            history = events if timeline else self.issue_events(repo, number, timeline=True)
            recovered = self.recent_pr_comment(item, repo, number, updated, history)
            if recovered:
                return self.with_opener(item, recovered)
        activity = self.pr_activity(item, repo, updated)
        return self.with_opener(item, comment) if item['comment_url'] else activity
