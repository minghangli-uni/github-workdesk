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


def login(user):
    value = user.get('login') if isinstance(user, dict) else None
    if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}(?:\[bot\])?', value):
        return value
    return ''


def time_distance(value, reference):
    if not isinstance(value, str):
        return float('inf')
    try:
        timestamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return abs((timestamp - reference).total_seconds())
    except (ValueError, TypeError):
        return float('inf')


class Lookup:
    def __init__(self, client, username):
        self.client = client
        self.username = username
        self.teams = None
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

    def issue_events(self, repo, number):
        route = f'/repos/{repo}/issues/{number}/events'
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

    def closing_activity(self, events, kind, updated, comment_distance):
        actions = ('closed', 'reopened', 'merged') if kind == 'pull' else ('closed', 'reopened')
        nearest = []
        best = float('inf')
        for event in events:
            if not isinstance(event, dict) or event.get('event') not in actions:
                continue
            distance = time_distance(event.get('created_at'), updated)
            if distance > EVENT_SKEW_SECONDS or distance >= comment_distance:
                continue
            if distance < best:
                best, nearest = distance, []
            if distance == best:
                nearest.append(event)
        if not nearest or any(event['event'] == 'reopened' for event in nearest):
            return ''
        merged = any(event['event'] == 'merged' for event in nearest)
        action = 'merged' if merged else 'closed'
        actors = {login(event.get('actor')) for event in nearest if event['event'] == action}
        actor = next(iter(actors)) if len(actors) == 1 else ''
        if merged:
            return f'@{actor} merged this PR' if actor else 'PR merged'
        if kind == 'pull':
            return f'@{actor} closed this PR without merging' if actor else 'PR closed without merging'
        return f'@{actor} closed this issue' if actor else 'Issue closed'

    def comment_activity(self, repo, number, link, updated):
        anchor = link.partition('#')[2]
        for prefix, route, label in (
            ('issuecomment-', 'issues/comments', 'Comment by'),
            ('discussion_r', 'pulls/comments', 'Review comment by'),
            ('pullrequestreview-', f'pulls/{number}/reviews', 'PR review by'),
        ):
            if not anchor.startswith(prefix) or not anchor[len(prefix):].isdigit():
                continue
            comment, _ = self.get(f'/repos/{repo}/{route}/{anchor[len(prefix):]}')
            if not isinstance(comment, dict) or str(comment.get('html_url', '')).casefold() != link.casefold():
                break
            distance = time_distance(comment.get('submitted_at') or comment.get('created_at'), updated)
            actor = login(comment.get('user'))
            if actor:
                return f'{"Reply by" if comment.get("in_reply_to_id") else label} @{actor}', distance
            break
        return '', float('inf')

    def activity(self, item):
        match = WORK_LINK.fullmatch(item['url'])
        if not match:
            return ''
        repo, kind, number = match.groups()
        updated = datetime.fromisoformat(item['updated_at'].replace('Z', '+00:00'))
        reason = item['reason']
        if reason == 'contribution' and time_distance(item.get('followed_closed_at'), updated) > EVENT_SKEW_SECONDS:
            return ''
        link = item['comment_url']
        comment, distance = self.comment_activity(repo, number, link, updated) if link else ('', float('inf'))
        if distance == 0:
            return comment
        events = self.issue_events(repo, number)
        closure = self.closing_activity(events, kind, updated, distance)
        if closure:
            item['comment_url'] = ''
            return closure
        if reason == 'state_change':
            return ''
        if kind == 'pull' and reason == 'review_requested':
            request = self.review_request(events, updated)
            if request:
                return request
            # GitHub can retain a review-request reason on a later reply.
            link = item['latest_comment_link']
            comment, distance = self.comment_activity(repo, number, link, updated) if link else ('', float('inf'))
            if comment and distance <= EVENT_SKEW_SECONDS:
                item['comment_url'] = link
                return comment
            return ''
        if link:
            return comment
        if kind == 'pull' and reason != 'contribution':
            pr, _ = self.get(f'/repos/{repo}/pulls/{number}')
            if isinstance(pr, dict) and str(pr.get('html_url', '')).casefold() == item['url'].casefold():
                author = login(pr.get('user'))
                if author:
                    if time_distance(pr.get('created_at'), updated) <= EVENT_SKEW_SECONDS:
                        return f'@{author} opened this PR'
                    return f'PR author · @{author}'
        return ''
