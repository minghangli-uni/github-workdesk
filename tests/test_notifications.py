import io
import json
import os
import re
from datetime import datetime, timedelta, timezone
from email.message import Message
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from src.workdesk import app
from src.workdesk.notifications.service import mac_alerts
from src.workdesk.notifications import service as n


def thread(identifier='1', updated='2026-11-10T00:00:00Z', **overrides):
    return {'id': identifier, 'updated_at': updated, 'unread': True, 'reason': 'mention',
            'repository': {'full_name': 'example/demo'},
            'subject': {'title': 'Please review this change', 'type': 'PullRequest',
                        'url': 'https://api.github.com/repos/example/demo/pulls/42',
                        'latest_comment_url': 'https://api.github.com/repos/example/demo/issues/comments/11'}, **overrides}


class FakeClient:
    interval = 60
    def __init__(self, items=None, username='sample-user', detail=None):
        self.items = items or []
        self.username = username
        self.accounts = []
        self.detail = detail or {}
        self.lookups = []
    def get(self, route, params=None, *, timeout=35):
        if route == '/user':
            return {'login': self.username}, {}
        self.lookups.append((route, params))
        result = self.detail.get(route)
        if isinstance(result, Exception):
            raise result
        return result, {}
    def fetch(self, account):
        self.accounts.append(dict(account) if account else None)
        return self.items, {}


class TestNotifications(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, {'WORKDESK_DATA_DIR': self.temp.name})
        env.start(); self.addCleanup(env.stop)
        app.init_db()
        self.clock = datetime(2026, 11, 10, 0, 1, tzinfo=timezone.utc)
        clock = patch.object(n, 'now', side_effect=lambda: self.clock)
        clock.start(); self.addCleanup(clock.stop)
        self.monitor = n.Monitor(app.db_conn, lambda: 'test-token', mac_delivery=lambda: True)

    def cards(self):
        with app.db_conn() as con:
            return [dict(row) for row in con.execute('SELECT * FROM visible_mac_alerts ORDER BY id DESC')]

    def advance(self, seconds=120):
        self.clock += timedelta(seconds=seconds)

    def test_github_opener_accepts_only_github_and_preserves_the_exact_destination(self):
        target = 'https://github.com/example/demo/pull/42#issuecomment-11'
        helper = Path('/tmp/Workdesk Notifications.app/Contents/MacOS/workdesk-notifications')

        def launch(command, **kwargs):
            self.assertEqual(command[:-1], ['/usr/bin/open', '-gn', '-W', '-a', str(helper.parents[2]),
                                            '--args', '--open-github-link', target])
            Path(command[-1]).touch()

        with patch.object(mac_alerts, 'build', return_value=helper) as build, \
                patch.object(mac_alerts.subprocess, 'run', side_effect=launch) as run:
            for url in ('file:///tmp/secret', 'https://github.com@example.net/pull/42',
                        'https://github.com:443/example/demo', 'https://github.com\\example.net',
                        'https://github.com/example/demo/\n', None):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    mac_alerts.open_github_link(Path(self.temp.name), url)
            build.assert_not_called()
            mac_alerts.open_github_link(Path(self.temp.name), target)
            run.assert_called_once()

    def test_web_opener_accepts_external_web_destinations_only(self):
        target = 'https://example.net/guide?q=workdesk#alerts'
        helper = Path('/tmp/Workdesk Notifications.app/Contents/MacOS/workdesk-notifications')

        def launch(_helper, command, url, result, *, wait):
            self.assertEqual((command, url, wait), ('--open-web-link', target, True))
            Path(result).touch()

        with patch.object(mac_alerts, 'build', return_value=helper) as build, \
                patch.object(mac_alerts, 'launch', side_effect=launch):
            for url in ('javascript:alert(0)', 'file:///tmp/secret', 'https://user@example.net', 'https:///missing-host',
                        'https://example.net:65536/'):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    mac_alerts.open_web_link(Path(self.temp.name), url)
            build.assert_not_called()
            mac_alerts.open_web_link(Path(self.temp.name), target)

    def test_only_connected_zulip_message_links_launch_the_desktop_helper(self):
        origin = 'https://chat.example.test'
        helper = Path('/tmp/Workdesk Notifications.app/Contents/MacOS/workdesk-notifications')
        url = origin + '/#narrow/dm/1,2/near/42'
        with patch.object(mac_alerts, 'build', return_value=helper), patch.object(mac_alerts, 'launch') as launch:
            mac_alerts.open_web_link(Path(self.temp.name), url, zulip_site=origin)
            launch.assert_called_once_with(helper, '--open-zulip-link', url)
            for other in [url.replace(origin, origin + '.other.test'), origin + '/help', origin + '/#settings']:
                with self.assertRaises(RuntimeError):
                    mac_alerts.open_web_link(Path(self.temp.name), other, zulip_site=origin)
                self.assertEqual(launch.call_args.args[1], '--open-web-link')

    def test_github_opener_reports_failure_when_app_exits_without_reusing_a_tab(self):
        helper = Path('/tmp/Workdesk Notifications.app/Contents/MacOS/workdesk-notifications')
        with patch.object(mac_alerts, 'build', return_value=helper), patch.object(mac_alerts.subprocess, 'run'):
            with self.assertRaisesRegex(RuntimeError, 'could not reuse a window'):
                mac_alerts.open_github_link(Path(self.temp.name), 'https://github.com/example/demo/pull/42')

    def setting(self, key, value):
        with app.db_conn() as con:
            con.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(value), key))

    def test_resolved_read_confirms_only_displayed_merged_prs_and_closed_issues(self):
        def subject(kind, number):
            path = 'pulls' if kind == 'PullRequest' else 'issues'
            return {'type': kind, 'url': f'https://api.github.com/repos/example/demo/{path}/{number}'}

        rows = [thread(str(i), subject=subject(kind, i)) for i, kind in enumerate(
            ['PullRequest', 'PullRequest', 'Issue', 'Issue', 'PullRequest', 'Issue'], 1)]
        rows.extend([thread('hidden', subject=subject('Issue', 7)),
                     thread('read', subject=subject('Issue', 8), unread=False),
                     thread('other', subject=subject('Discussion', 9))])
        self.monitor.poll(FakeClient(rows))
        items = [item for item in self.monitor.snapshot()['items'] if item['thread_id'] != 'hidden']
        for item in items:
            item['url'] = 'https://github.com/other/repo/issues/99'
        client = Mock()
        client.get.return_value = {'login': 'Sample-User'}

        def statuses(query):
            self.assertTrue(query.startswith('query WorkdeskInboxStates'))
            self.assertNotIn('other', query)
            states = ['MERGED', 'CLOSED', 'CLOSED', 'OPEN', 'OPEN', None]
            matches = re.findall(r'(r[0-9]+): repository.*?\{ (pullRequest|issue)\(number: ([0-9]+)\)', query)
            self.assertEqual(sorted(int(number) for _, _, number in matches), list(range(1, 7)))
            return {'data': {alias: {field: {'state': states[int(number) - 1]}} if number != '6' else None
                             for alias, field, number in matches}, 'errors': [{'type': 'NOT_FOUND'}]}

        client.graphql.side_effect = statuses
        result = self.monitor.mark_resolved_read({'username': 'sample-user', 'items': items}, client)
        self.assertEqual(result, {'marked': 2, 'unverified': 1})
        client.graphql.assert_called_once()
        self.assertEqual({row['thread_id'] for row in self.monitor.snapshot()['items'] if not row['unread']},
                         {'1', '3', 'read'})

    def test_resolved_read_does_not_mark_new_replies_or_another_account(self):
        self.monitor.poll(FakeClient([thread()]))
        payload = self.monitor.snapshot()
        client = Mock()
        client.get.return_value = {'login': 'another-user'}
        with self.assertRaises(ValueError):
            self.monitor.mark_resolved_read(payload, client)
        client.graphql.assert_not_called()
        client.get.return_value = {'login': 'sample-user'}

        def new_reply(query):
            self.advance()
            self.monitor.poll(FakeClient([thread(updated='2026-11-10T00:02:00Z')]))
            return {'data': {'r0': {'pullRequest': {'state': 'MERGED'}}}}

        client.graphql.side_effect = new_reply
        self.assertEqual(self.monitor.mark_resolved_read(payload, client)['marked'], 0)
        self.assertEqual(self.monitor.mark_resolved_read(payload, client)['marked'], 0)
        client.graphql.assert_called_once()
        self.assertEqual(self.monitor.snapshot()['unread'], 1)

    def test_resolved_read_does_not_commit_partial_batches_after_a_rate_limit(self):
        self.monitor.poll(FakeClient([thread(str(i)) for i in range(41)]))
        client = Mock()
        client.get.return_value = {'login': 'sample-user'}
        client.graphql.side_effect = [
            {'data': {f'r{i}': {'pullRequest': {'state': 'MERGED'}} for i in range(40)}},
            n.github_rate.RateLimited('2026-11-10T00:02:00Z'),
        ]
        with self.assertRaises(n.github_rate.RateLimited):
            self.monitor.mark_resolved_read(self.monitor.snapshot(), client)
        self.assertEqual(self.monitor.snapshot()['unread'], 41)

    def test_hidden_updates_are_saved_without_queueing_alerts_or_replaying_them(self):
        self.monitor.poll(FakeClient())
        self.setting('hide_private_repositories', True)
        self.advance()
        rows = []
        for name, private in [('public', False), ('private', True)]:
            raw = thread(name, updated='2026-11-10T00:02:00Z',
                         repository={'full_name':'example/' + name, 'private':private})
            raw['subject']['url'] = f'https://api.github.com/repos/example/{name}/pulls/42'
            rows.append(raw)
        self.assertEqual(self.monitor.poll(FakeClient(rows))['new'], 1)
        self.assertEqual([r['detail'] for r in self.cards()], ['example/public'])
        self.assertEqual(self.monitor.snapshot()['unread'], 1)
        self.setting('hide_private_repositories', False)
        restored = self.monitor.snapshot()
        self.assertEqual(restored['unread'], 2)
        self.assertEqual(next(r['alert_seq'] for r in restored['items'] if r['thread_id'] == 'private'), 0)

    def test_baseline_is_quiet_then_new_and_changed_threads_alert_once(self):
        client = FakeClient([thread()])
        self.assertEqual(self.monitor.poll(client)['new'], 0)
        self.assertEqual(self.monitor.snapshot()['unread'], 1)
        self.assertEqual(self.cards(), [])
        self.advance()
        client.items = [thread(), thread('2')]
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        self.assertEqual(len(self.cards()), 1)
        self.advance()
        # Simulate an app restart: deduplication must live in SQLite.
        other = n.Monitor(app.db_conn, lambda: 'test-token')
        self.assertEqual(other.poll(client)['new'], 0)
        old = other.snapshot()['items']
        other.mark_read({'username': 'sample-user', 'items': old})
        self.assertEqual(other.snapshot()['unread'], 0)
        self.advance()
        reply = thread(updated='2026-11-10T00:06:00Z', unread=False)
        reply['subject']['latest_comment_url'] = 'https://api.github.com/repos/example/demo/issues/comments/12'
        client.items = [reply]
        self.assertEqual(other.poll(client)['new'], 1)
        self.assertEqual(other.snapshot()['unread'], 1)
        # Marking the old revision read cannot consume a new reply.
        other.mark_read({'username': 'sample-user', 'items': old})
        self.assertEqual(other.snapshot()['unread'], 1)

    def test_comment_edit_keeps_one_card_and_new_comment_still_alerts(self):
        self.monitor.poll(FakeClient())
        self.advance()
        first_at = '2026-11-10T00:02:13Z'
        client = FakeClient([thread(updated=first_at, reason='comment')])
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        first_cards = self.cards()
        first = self.monitor.snapshot()['items'][0]
        self.monitor.mark_read({'username': 'sample-user', 'items': [first]})

        self.advance()
        edited_at = '2026-11-10T00:02:53Z'
        client.items = [thread(updated=edited_at, reason='comment')]
        self.assertEqual(self.monitor.poll(client)['new'], 0)
        edited = self.monitor.snapshot()['items'][0]
        self.assertEqual((edited['updated_at'], edited['unread'], edited['alert_seq']),
                         (edited_at, 0, first['alert_seq']))
        self.assertEqual(self.cards(), first_cards)

        with app.db_conn() as con:
            con.execute('DELETE FROM mac_alerts WHERE id=?', (first_cards[0]['id'],))
        self.advance()
        client.items = [thread(updated='2026-11-10T00:04:00Z', reason='comment')]
        self.assertEqual(self.monitor.poll(client)['new'], 0)
        self.assertEqual(self.cards(), [])

        self.advance()
        reply = thread(updated='2026-11-10T00:06:00Z', reason='comment')
        reply['subject']['latest_comment_url'] = 'https://api.github.com/repos/example/demo/issues/comments/12'
        client.items = [reply]
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        self.assertTrue(self.cards()[0]['comment_url'].endswith('#issuecomment-12'))
        self.assertEqual(self.monitor.snapshot()['unread'], 1)

        self.advance()
        client.items = [thread(updated='2026-11-10T00:08:00Z', reason='state_change', subject=reply['subject'])]
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        self.assertEqual(self.cards()[0]['comment_url'], '')

    def test_focus_hides_open_cards_and_keeps_ingesting_github_updates(self):
        self.monitor.poll(FakeClient())
        self.advance()
        self.monitor.poll(FakeClient([thread('shown')]))
        with app.db_conn() as con:
            self.assertEqual(mac_alerts.set_focus(con, True), {'enabled': True, 'queued': 0})
        self.assertEqual(self.cards(), [])
        with patch.object(mac_alerts, 'build') as build:
            mac_alerts.show_pending(app.db_conn)
            build.assert_not_called()

        self.advance()
        self.monitor.poll(FakeClient([thread('queued', '2026-11-10T00:02:00Z')]))
        self.assertEqual(self.cards(), [])
        self.assertEqual(self.monitor.snapshot()['unread'], 2)
        self.assertEqual(self.monitor.snapshot()['focus'], {'enabled': True, 'queued': 1})

        app.init_db()
        with app.db_conn() as con:
            self.assertEqual(mac_alerts.set_focus(con, False), {'enabled': False, 'queued': 1})
        self.assertEqual([card['focus_number'] for card in self.cards()], [0, None])

        self.advance()
        self.monitor.poll(FakeClient([thread('arrived-during-replay', '2026-11-10T00:04:00Z')]))
        self.assertEqual(self.monitor.snapshot()['focus'], {'enabled': False, 'queued': 2})
        with app.db_conn() as con:
            con.execute("UPDATE mac_alerts SET focus_number=1 WHERE focus_number=0 AND updated_at='2026-11-10T00:02:00Z'")
        with app.db_conn() as con:
            # A second Focus session keeps the unreplayed card and clears the previous sequence.
            self.assertEqual(mac_alerts.set_focus(con, True), {'enabled': True, 'queued': 1})
        with app.db_conn() as con:
            self.assertEqual([row[0] for row in con.execute('SELECT focus_number FROM mac_alerts ORDER BY id')],
                             [None, None, 0])

    def test_new_versions_stack_above_old_cards_and_capture_their_display_mode(self):
        self.monitor.poll(FakeClient())
        self.advance()
        self.monitor.poll(FakeClient([thread(updated='2026-11-10T00:02:00Z')]))
        self.setting('desktop_alert_mode', 'brief')
        self.advance()
        self.monitor.poll(FakeClient([thread(updated='2026-11-10T00:04:00Z', reason='review_requested')]))
        cards = self.cards()
        self.assertEqual([card['mode'] for card in cards], ['brief', 'persistent'])
        self.assertEqual([card['url'] for card in cards], ['https://github.com/example/demo/pull/42'] * 2)
        self.assertEqual([card['reason'] for card in cards], ['review_requested', 'mention'])
        self.assertEqual([card['comment_url'] for card in cards],
                         ['', 'https://github.com/example/demo/pull/42#issuecomment-11'])
        self.assertEqual([card['updated_at'] for card in cards], ['2026-11-10T00:04:00Z', '2026-11-10T00:02:00Z'])
        self.assertEqual([card['kind'] for card in cards], ['PullRequest', 'PullRequest'])
        with app.db_conn() as con:
            con.execute('DELETE FROM mac_alerts WHERE id=?', (cards[0]['id'],))
        self.assertEqual(self.cards(), cards[1:])
        self.assertEqual(self.monitor.snapshot()['unread'], 1)

    def test_popup_records_openers_and_comment_authors_without_reloading_old_revisions(self):
        self.monitor.poll(FakeClient())
        self.advance()
        opened_at = '2026-11-10T00:02:00Z'
        new_pr = thread('opened', updated=opened_at, reason='subscribed')
        new_pr['subject']['latest_comment_url'] = new_pr['subject']['url']
        pr_url = 'https://github.com/example/demo/pull/42'
        client = FakeClient([new_pr, thread('comment', updated='2026-11-10T00:03:00Z')], detail={
            '/repos/example/demo/pulls/42': {'html_url': pr_url, 'created_at': opened_at, 'user': {'login': 'pr-author'}},
            '/repos/example/demo/issues/comments/11': {'html_url': pr_url + '#issuecomment-11',
                                                      'created_at': '2026-11-10T00:03:00Z',
                                                      'user': {'login': 'comment-author'}},
        })
        self.assertEqual(self.monitor.poll(client)['new'], 2)
        labels = ['Comment by @comment-author\nPR opened by @pr-author', '@pr-author opened this PR']
        self.assertEqual(client.lookups.count(('/repos/example/demo/pulls/42', None)), 1)
        self.assertEqual([card['activity'] for card in self.cards()], labels)
        self.assertEqual([item['activity'] for item in self.monitor.snapshot()['items']], labels)
        self.advance()
        client.lookups.clear()
        self.assertEqual(self.monitor.poll(client)['new'], 0)
        self.assertEqual(client.lookups, [])

    def test_review_comments_replies_and_reviews_include_the_opener_without_changing_the_anchor(self):
        for route, anchor, label, reply in [
            ('pulls/comments/31', 'discussion_r31', 'Review comment by', False),
            ('pulls/comments/32', 'discussion_r32', 'Reply by', True),
            ('pulls/42/reviews/33', 'pullrequestreview-33', 'PR review by', False),
        ]:
            with self.subTest(route=route):
                item = n.normalize(thread())
                link = item['url'] + '#' + anchor
                item['comment_url'] = link
                item['followed_pr'] = {'html_url': item['url'], 'user': {'login': 'creator'}}
                client = FakeClient(detail={'/repos/example/demo/' + route: {
                    'html_url': link, 'user': {'login': 'reviewer'}, 'created_at': item['updated_at'],
                    'in_reply_to_id': 31 if reply else None}})
                activity = n.notification_actors.Lookup(client, 'sample-user').activity(item)
                self.assertEqual(activity, f'{label} @reviewer\nPR opened by @creator')
                self.assertEqual(item['comment_url'], link)
                self.assertEqual(len(client.lookups), 1)

    def test_review_alert_and_inbox_show_the_individual_submission_outcome(self):
        self.monitor.poll(FakeClient())
        url = 'https://github.com/example/demo/pull/42'
        for number, (state, label) in enumerate([
            ('APPROVED', 'Approved by'), ('changes_requested', 'Changes requested by'),
            ('COMMENTED', 'Commented by'), ('dismissed', 'Review dismissed · reviewer'),
            ('PENDING', 'Pending review by'), ('unrecognized', 'PR review by'), (None, 'PR review by')
        ], start=1):
            with self.subTest(state=state):
                self.advance()
                raw = thread(updated=n.stamp(self.clock), reason='author')
                route = '/repos/example/demo/pulls/42/reviews/' + str(number)
                raw['subject']['latest_comment_url'] = 'https://api.github.com' + route
                link = url + '#pullrequestreview-' + str(number)
                client = FakeClient([raw], detail={
                    '/repos/example/demo/pulls/42': {'html_url':url, 'user':{'login':'creator'}},
                    route: {'state':state, 'html_url':link, 'submitted_at':raw['updated_at'],
                            'body':'', 'user':{'login':'reviewer'}},
                })
                self.assertEqual(self.monitor.poll(client)['new'], 1)
                self.assertEqual(len(client.lookups), 2)
                for record in (self.cards()[0], self.monitor.snapshot()['items'][0]):
                    self.assertEqual(record['activity'], f'{label} @reviewer\nPR opened by @creator')
                    self.assertEqual(record['comment_url'], link)
        self.assertIn('Approved by @reviewer', self.cards()[-1]['activity'])

    def test_review_preserves_a_verified_outcome_when_the_user_is_unavailable(self):
        lookup = n.notification_actors.Lookup(FakeClient(), 'sample-user')
        review = {'user':None, 'state':'approved'}
        self.assertEqual(lookup.comment_label(review, 'pullrequestreview-', 'author'), 'Approved')
        self.assertEqual(lookup.comment_label(review, 'discussion_r', 'author'), '')

    def test_an_earlier_approval_does_not_hide_a_new_inline_reply(self):
        item = n.normalize(thread(reason='author'))
        item['comment_url'] = ''
        url = item['url']
        client = FakeClient(detail={
            '/repos/example/demo/issues/42/timeline': [
                {'event':'reviewed', 'id':22, 'html_url':url + '#pullrequestreview-22', 'state':'approved',
                 'submitted_at':'2026-11-09T23:59:50Z', 'user':{'login':'reviewer'}, 'body':''}],
            '/repos/example/demo/pulls/42/comments': [
                {'id':23, 'html_url':url + '#discussion_r23', 'in_reply_to_id':10,
                 'created_at':item['updated_at'], 'user':{'login':'peer'}}]})
        self.assertEqual(n.notification_actors.Lookup(client, 'sample-user').activity(item), 'Reply by @peer')
        self.assertEqual(item['comment_url'], url + '#discussion_r23')

    def test_bodyless_approval_in_timeline_beats_an_older_comment(self):
        item = n.normalize(thread(reason='author'))
        item['comment_url'] = ''
        url = item['url']
        link = url + '#pullrequestreview-22'
        client = FakeClient(detail={'/repos/example/demo/issues/42/timeline': [
            {'event':'commented', 'id':21, 'html_url':url + '#issuecomment-21',
             'created_at':'2026-11-09T23:59:50Z', 'user':{'login':'peer'}, 'body':'Thanks'},
            {'event':'reviewed', 'id':22, 'html_url':link, 'state':'approved',
             'submitted_at':item['updated_at'], 'user':{'login':'reviewer'}, 'body':''}]})
        self.assertEqual(n.notification_actors.Lookup(client, 'sample-user').activity(item), 'Approved by @reviewer')
        self.assertEqual(item['comment_url'], link)

    def test_missing_comment_url_recovers_review_mention_in_inbox_and_popup(self):
        self.monitor.poll(FakeClient())
        self.advance()
        raw = thread(updated='2026-11-10T00:02:20Z')
        raw['subject']['latest_comment_url'] = None
        url = 'https://github.com/example/demo/pull/42'
        link = url + '#pullrequestreview-123'
        client = FakeClient([raw], detail={
            '/repos/example/demo/pulls/42': {'html_url': url, 'user': {'login': 'sample-user'},
                                            'head': {'sha': 'a' * 40}},
            '/repos/example/demo/issues/42/timeline': [
                {'event': 'reviewed', 'id': 123, 'html_url': link, 'user': {'login': 'reviewer'},
                 'submitted_at': '2026-11-10T00:02:00Z', 'state': 'changes_requested', 'body': 'Please check @Sample-User.'},
                {'event': 'commented', 'id': 124, 'html_url': url + '#issuecomment-124',
                 'created_at': raw['updated_at'], 'user': {'login': 'other'}, 'body': '@sample-user-extra'},
            ],
        })
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        for record in (self.cards()[0], self.monitor.snapshot()['items'][0]):
            self.assertEqual(record['comment_url'], link)
            self.assertFalse(record['commit_url'])
            self.assertEqual(record['activity'], 'Changes requested by @reviewer · mentioned you\nPR opened by @sample-user')
        self.assertEqual(len(client.lookups), 2)
        self.advance()
        client.lookups.clear()
        self.assertEqual(self.monitor.poll(client)['new'], 0)
        self.assertEqual(client.lookups, [])
        self.assertEqual([card['comment_url'] for card in self.cards()], [link])

    def test_stale_comment_url_is_replaced_by_inline_reply_even_on_repeat_poll(self):
        self.monitor.poll(FakeClient())
        self.advance()
        raw = thread(updated='2026-11-10T00:02:00Z')
        url = 'https://github.com/example/demo/pull/42'
        client = FakeClient([raw], detail={
            '/repos/example/demo/issues/comments/11': {
                'html_url': url + '#issuecomment-11', 'user': {'login': 'previous'},
                'created_at': '2026-11-10T00:00:00Z'},
            '/repos/example/demo/issues/42/timeline': [
                {'event': 'reviewed', 'id': 12, 'html_url': url + '#pullrequestreview-12',
                 'submitted_at': raw['updated_at'], 'body': '', 'user': {'login': 'reviewer'}}],
            '/repos/example/demo/pulls/42/comments': [
                {'id': 13, 'html_url': url + '#discussion_r13', 'in_reply_to_id': 10, 'body': '@sample-user',
                 'created_at': '2026-11-10T00:01:59Z', 'user': {'login': 'reviewer'}}],
        })
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        self.advance()
        client.lookups.clear()
        self.assertEqual(self.monitor.poll(client)['new'], 0)
        self.assertEqual(client.lookups, [])
        for record in (self.cards()[0], self.monitor.snapshot()['items'][0]):
            self.assertEqual(record['activity'], 'Reply by @reviewer · mentioned you')
            self.assertEqual(record['comment_url'], url + '#discussion_r13')
            self.assertFalse(record['commit_url'])

    def test_simultaneous_review_comments_recover_the_shared_review_without_a_false_mention(self):
        raw = thread(updated='2026-11-10T00:02:02Z')
        raw['subject'].pop('latest_comment_url')
        url = 'https://github.com/example/demo/pull/42'
        review = url + '#pullrequestreview-123'
        submitted = '2026-11-10T00:02:00Z'
        comments = [{'id': i, 'html_url': url + f'#discussion_r{i}', 'pull_request_review_id': 123,
                     'updated_at': submitted, 'user': {'login': 'reviewer'}, 'body': 'Suggestion'} for i in (7, 8)]
        client = FakeClient(detail={
            '/repos/example/demo/issues/42/timeline': [
                {'event': 'reviewed', 'id': 123, 'html_url': review, 'user': {'login': 'reviewer'},
                 'submitted_at': submitted, 'body': '', 'state': 'commented'}],
            '/repos/example/demo/pulls/42/comments': comments,
            '/repos/example/demo/pulls/42': {'html_url': url, 'user': {'login': 'creator'}},
        })
        def resolve():
            item = n.normalize(raw)
            activity = n.notification_actors.Lookup(client, 'sample-user').activity(item)
            return item['comment_url'], activity

        self.assertEqual(resolve(), (review, 'Commented by @reviewer\nPR opened by @creator'))
        comments[0]['body'] = '@sample-user please check'
        self.assertEqual(resolve(), (url + '#discussion_r7',
                                     'Review comment by @reviewer · mentioned you\nPR opened by @creator'))
        comments[0].update(body='Other', pull_request_review_id=456)
        self.assertEqual(resolve()[0], '')

    def test_unresolved_mention_does_not_point_to_an_old_commit_or_different_message(self):
        raw = thread(updated='2026-11-10T00:02:00Z')
        raw['subject'].pop('latest_comment_url')
        url = 'https://github.com/example/demo/pull/42'
        sha = 'b' * 40
        push = {'activity_type': 'push', 'ref': 'refs/heads/work', 'actor': {'login': 'sender'},
                'timestamp': '2026-11-05T00:00:00Z', 'after': sha}
        client = FakeClient(detail={
            '/repos/example/demo/pulls/42': {'html_url': url, 'head': {
                'sha': sha, 'ref': 'work', 'repo': {'full_name': 'example/demo'}}},
            '/repos/example/demo/activity': [push],
            '/repos/example/demo/issues/42/timeline': [
                {'id': 12, 'event': 'commented', 'user': {'login': 'other'}, 'body': '@sample-user',
                 'html_url': base + '#issuecomment-12', 'created_at': timestamp} for base, timestamp in [
                    (url + '0', raw['updated_at']), (url, '2026-11-10T00:02:01Z'), (url, '2026-11-10T00:01:00Z')]],
            '/repos/example/demo/pulls/42/comments': n.APIError('Unavailable'),
        })
        item = n.normalize(raw)
        self.assertFalse(n.notification_actors.Lookup(client, 'sample-user').activity(item))
        self.assertFalse(item['comment_url'] or item['commit_url'])
        push['timestamp'] = raw['updated_at']
        self.assertIn('Pushed by @sender', n.notification_actors.Lookup(client, 'sample-user').activity(item))
        self.assertEqual(item['commit_url'], url + '/commits/' + sha)

    def test_opener_requires_matching_pr_and_never_overwrites_the_commenter(self):
        item = n.normalize(thread())
        client = FakeClient(detail={'/repos/example/demo/pulls/42': {
            'html_url': 'https://github.com/example/demo/pull/99', 'user': {'login': 'other'}}})
        lookup = n.notification_actors.Lookup(client, 'sample-user')
        for url in (item['url'], 'https://github.com/example/demo/issues/42'):
            self.assertEqual(lookup.with_opener({'url': url}, 'Comment by @writer'), 'Comment by @writer')
        self.assertEqual(len(client.lookups), 1)

    def test_pr_alert_pins_exact_head_and_distinguishes_opener_author_committer_and_fork_push(self):
        self.monitor.poll(FakeClient())
        self.advance()
        sha = 'a' * 40
        url = 'https://github.com/example/demo/pull/42'
        item = thread(reason='subscribed')
        item['subject'].pop('latest_comment_url')
        pr = {'html_url': url, 'user': {'login': 'opener'},
              'head': {'repo': {'full_name': 'fork/demo'}, 'ref': 'feature/test', 'sha': sha}}
        client = FakeClient([item], detail={
            '/repos/example/demo/pulls/42': pr,
            '/repos/example/demo/commits': [{'sha': sha, 'author': {'login': 'writer'},
                                             'committer': {'login': 'integrator'}}],
            '/repos/fork/demo/activity': [
                {'ref': 'refs/heads/other', 'activity_type': 'push', 'after': sha, 'actor': {'login': 'other'}},
                {'ref': 'refs/heads/feature/test', 'activity_type': 'force_push', 'after': sha,
                 'actor': {'login': 'publisher'}}],
        })
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        for record in (self.cards()[0], self.monitor.snapshot()['items'][0]):
            self.assertEqual(record['url'], url)
            self.assertEqual(record['comment_url'], '')
            self.assertEqual(record['commit_url'], url + '/commits/' + sha)
            self.assertEqual(record['activity'].splitlines(), [
                'PR opened by @opener', 'Latest commit aaaaaaa by @writer',
                'Committed by @integrator', 'Pushed by @publisher'])
        self.assertIn(('/repos/example/demo/commits', {'sha': sha, 'per_page': 1}), client.lookups)
        self.assertEqual(dict(client.lookups)['/repos/fork/demo/activity']['ref'], 'refs/heads/feature/test')
        self.advance()
        pr['head']['sha'] = 'b' * 40
        item['updated_at'] = '2026-11-10T00:03:00Z'
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        latest, previous = self.cards()
        self.assertTrue(latest['commit_url'].endswith('b' * 40))
        self.assertTrue(previous['commit_url'].endswith(sha))
        self.assertNotIn('publisher', latest['activity'])
        self.assertNotIn('writer', latest['activity'])

    def test_stale_comment_does_not_hide_a_commit_or_reappear_on_an_overlapping_poll(self):
        self.monitor.poll(FakeClient())
        self.advance()
        url = 'https://github.com/example/demo/pull/42'
        item = thread(reason='comment')
        comment = {'html_url': url + '#issuecomment-11', 'created_at': item['updated_at'], 'user': {'login': 'writer'}}
        client = FakeClient([item], detail={
            '/repos/example/demo/issues/comments/11': comment,
            '/repos/example/demo/pulls/42': {'html_url': url, 'head': {'sha': 'c' * 40}},
            '/repos/example/demo/commits': n.APIError('Commit unavailable'),
        })
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        self.assertEqual(self.cards()[0]['comment_url'], comment['html_url'])
        self.advance()
        item['updated_at'] = '2026-11-10T00:04:00Z'
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        saved = self.cards()
        self.assertEqual(saved[0]['commit_url'], url + '/commits/' + 'c' * 40)
        self.assertEqual(saved[0]['comment_url'], '')
        self.advance()
        client.lookups.clear()
        self.assertEqual(self.monitor.poll(client)['new'], 0)
        self.assertEqual(client.lookups, [])
        self.assertEqual(self.cards(), saved)
        self.assertEqual(self.monitor.snapshot()['items'][0]['commit_url'], saved[0]['commit_url'])

    def test_followed_pr_uses_cached_head_and_never_infers_push_from_git_or_branch_creation(self):
        sha = 'd' * 40
        item = n.normalize(thread(reason='contribution'))
        item['followed_pr'] = {'html_url': item['url'], 'head': {
            'sha': sha, 'repo': {'full_name': 'example/demo'}, 'ref': 'test'}}
        client = FakeClient(detail={
            '/repos/example/demo/commits': [{'sha': sha, 'commit': {'author': {'name': 'Test Writer'}}}],
            '/repos/example/demo/activity': [
                {'ref': 'refs/heads/test', 'activity_type': kind, 'after': sha, 'actor': {'login': 'someone'}}
                for kind in ['branch_creation', 'push']],
        })
        label = n.notification_actors.Lookup(client, 'sample-user').activity(item)
        self.assertIn('Test Writer (Git name)', label)
        self.assertNotIn('Pushed by', label)
        self.assertEqual(len(client.lookups), 2)
        item = n.normalize(thread(reason='subscribed'))
        item['comment_url'] = ''
        client.detail['/repos/example/demo/pulls/42'] = {
            'html_url': item['url'], 'head': {'sha': '../bad', 'ref': 'test'}}
        n.notification_actors.Lookup(client, 'sample-user').activity(item)
        self.assertEqual(item['commit_url'], '')
        self.assertEqual(len(client.lookups), 5)

    def test_current_comment_edit_keeps_its_anchor_even_for_an_old_pr(self):
        item = n.normalize(thread(reason='comment'))
        client = FakeClient(detail={
            '/repos/example/demo/issues/comments/11': {
                'html_url': item['comment_url'], 'created_at': '2026-10-01T00:00:00Z',
                'updated_at': item['updated_at'], 'user': {'login': 'writer'}},
        })
        self.assertEqual(n.notification_actors.Lookup(client, 'sample-user').activity(item), 'Comment by @writer')
        self.assertEqual(len(client.lookups), 2)
        self.assertTrue(item['comment_url'].endswith('#issuecomment-11'))
        self.assertFalse(item['commit_url'])

    def test_popup_identifies_issue_and_pr_closers_and_distinguishes_merges(self):
        self.monitor.poll(FakeClient())
        self.advance()
        timestamp = '2026-11-10T00:02:00Z'
        api = 'https://api.github.com/repos/example/demo/'
        issue = thread('issue', timestamp, reason='subscribed')
        issue['subject'] = {**issue['subject'], 'type': 'Issue', 'url': api + 'issues/41'}
        closed = thread('closed', timestamp, reason='state_change')
        merged = thread('merged', timestamp, reason='review_requested')
        merged['subject']['url'] = api + 'pulls/43'

        def event(action, user):
            return {'event': action, 'actor': {'login': user}, 'created_at': timestamp}

        client = FakeClient([issue, closed, merged], detail={
            '/repos/example/demo/issues/41/events': [event('closed', 'issue-maintainer')],
            '/repos/example/demo/issues/42/events': [event('closed', 'pr-maintainer')],
            '/repos/example/demo/pulls/42': {'html_url': 'https://github.com/example/demo/pull/42',
                                            'merged': False, 'merged_at': None},
            '/repos/example/demo/issues/43/events': [event('closed', 'automation[bot]'), event('merged', 'reviewer')],
            '/repos/example/demo/issues/comments/11': {
                'html_url': 'https://github.com/example/demo/issues/41#issuecomment-11',
                'created_at': '2026-11-09T23:58:00Z', 'user': {'login': 'old-commenter'},
            },
        })
        self.assertEqual(self.monitor.poll(client)['new'], 3)
        cards = {card['url'].rsplit('/', 1)[-1]: card for card in self.cards()}
        self.assertEqual({number: card['activity'] for number, card in cards.items()}, {
            '41': '@issue-maintainer closed this issue',
            '42': '@pr-maintainer closed this PR without merging',
            '43': '@reviewer merged this PR',
        })
        self.assertTrue(all(not card['comment_url'] for card in cards.values()))

    def test_merged_event_beats_later_close_in_popup_and_inbox(self):
        self.monitor.poll(FakeClient())
        self.advance()
        notification = thread(updated='2026-11-10T00:02:00Z')
        notification['subject']['latest_comment_url'] = None
        url = 'https://github.com/example/demo/pull/42'
        client = FakeClient([notification], detail={
            '/repos/example/demo/issues/42/timeline': [
                {'event': 'merged', 'created_at': '2026-11-10T00:01:37Z', 'actor': {'login': 'integrator'}},
                {'event': 'closed', 'created_at': '2026-11-10T00:01:38Z', 'actor': {'login': 'automation[bot]'}},
            ],
            '/repos/example/demo/pulls/42': {'html_url': url, 'user': {'login': 'author'}},
        })
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        for item in (self.cards()[0], self.monitor.snapshot()['items'][0]):
            self.assertEqual(item['activity'], 'PR opened by @author\n@integrator merged this PR')
            self.assertEqual(item['url'], url)
            self.assertFalse(item['commit_url'] or item['comment_url'])
        self.assertEqual(client.lookups.count(('/repos/example/demo/pulls/42', None)), 1)
        self.advance()
        self.assertEqual(self.monitor.poll(client)['new'], 0)
        self.assertEqual(len(self.cards()), 1)

    def test_lone_close_checks_the_pr_before_claiming_it_was_not_merged(self):
        item = n.normalize(thread(reason='state_change', updated='2026-11-10T00:02:00Z'))
        close = {'event': 'closed', 'actor': {'login': 'closer'}, 'created_at': '2026-11-10T00:01:59Z'}
        for pr, expected in [
            ({'merged': True, 'merged_at': '2026-11-10T00:01:58Z', 'merged_by': {'login': 'integrator'}},
             '@integrator merged this PR'),
            ({'merged_at': '2026-11-10T00:01:58Z'}, 'PR merged'),
            ({'merged': True, 'merged_at': '2026-11-10T00:08:00Z'}, '@closer closed this PR'),
            ({'merged': False, 'merged_at': None}, '@closer closed this PR without merging'),
            (None, '@closer closed this PR'),
        ]:
            with self.subTest(pr=pr):
                client = FakeClient(detail={
                    '/repos/example/demo/issues/42/events': [close],
                    '/repos/example/demo/pulls/42': {'html_url': item['url'], **pr} if pr else n.APIError('Unavailable'),
                })
                self.assertEqual(n.notification_actors.Lookup(client, 'sample-user').activity(item), expected)

    def test_closure_attribution_ignores_older_closes_and_reopened_items(self):
        lookup = n.notification_actors.Lookup(FakeClient(), 'sample-user')
        updated = datetime(2026, 11, 10, 0, 2, tzinfo=timezone.utc)
        close = {'event': 'closed', 'actor': {'login': 'prior-closer'}, 'created_at': '2026-11-10T00:01:55Z'}
        reopen = {'event': 'reopened', 'actor': {'login': 'maintainer'}, 'created_at': '2026-11-10T00:02:00Z'}
        self.assertEqual(lookup.closing_activity([close, reopen], 'issues', updated, float('inf')), '')
        self.assertEqual(lookup.closing_activity([close], 'issues', updated, 3), '')

    def test_review_popup_identifies_the_requester_for_me_or_a_verified_team(self):
        self.monitor.poll(FakeClient())
        self.advance()
        timestamp = '2026-11-10T00:02:00Z'
        base_event = {'event': 'review_requested', 'created_at': timestamp, 'actor': {'login': 'requester'}}
        events = '/repos/example/demo/issues/42/events'
        client = FakeClient([thread('direct', updated=timestamp, reason='review_requested')], detail={
            events: [{**base_event, 'requested_reviewer': {'login': 'sample-user'}},
                     {**base_event, 'actor': {'login': 'unrelated'}, 'requested_reviewer': {'login': 'other-reviewer'}}],
        })
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        self.assertEqual(self.cards()[0]['activity'], '@requester requested your review')
        self.assertEqual(self.cards()[0]['comment_url'], '')
        self.advance()
        team = {'id': 38, 'slug': 'maintainers', 'organization': {'login': 'example'}}
        client.items = [thread('team', updated=timestamp, reason='review_requested')]
        client.detail = {events: [{**base_event, 'requested_team': team}], '/user/teams': [team]}
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        self.assertIn('@requester requested review from @example/maintainers', [card['activity'] for card in self.cards()])

    def test_later_comment_can_provide_actor_when_review_reason_is_stale(self):
        self.monitor.poll(FakeClient())
        self.advance()
        timestamp = '2026-11-10T00:04:00Z'
        link = 'https://github.com/example/demo/pull/42#issuecomment-11'
        client = FakeClient([thread(updated=timestamp, reason='review_requested')], detail={
            '/repos/example/demo/pulls/42': {'html_url': link.split('#')[0], 'user': {'login': 'opener'}},
            '/repos/example/demo/issues/42/events': [{'event': 'review_requested',
                 'created_at': '2026-11-10T00:01:00Z', 'actor': {'login': 'old-requester'},
                 'requested_reviewer': {'login': 'sample-user'}}],
            '/repos/example/demo/issues/comments/11': {'html_url': link, 'created_at': timestamp,
                                                      'user': {'login': 'person-replying'}},
        })
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        self.assertEqual(self.cards()[0]['activity'], 'Comment by @person-replying\nPR opened by @opener')
        self.assertEqual(self.cards()[0]['comment_url'], link)
        self.advance()
        self.assertEqual(self.monitor.poll(client)['new'], 0)
        self.assertEqual(self.cards()[0]['comment_url'], link)

    def test_actor_lookup_failure_keeps_the_popup_and_request_budget_is_bounded(self):
        self.monitor.poll(FakeClient())
        self.advance()
        size = n.notification_actors.MAX_REQUESTS + 2
        client = FakeClient([thread(str(number)) for number in range(size)], detail={
            '/repos/example/demo/issues/comments/11': n.APIError('Comment details unavailable'),
        })
        self.assertEqual(self.monitor.poll(client)['new'], size)
        self.assertEqual(len(client.lookups), n.notification_actors.MAX_REQUESTS)
        self.assertTrue(all(not card['activity'] for card in self.cards()))

    def test_legacy_mac_cards_survive_the_metadata_upgrade(self):
        with app.db_conn() as con:
            con.executescript("""
                DROP TABLE mac_alerts;
                CREATE TABLE mac_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL,
                    title TEXT NOT NULL, detail TEXT NOT NULL, url TEXT NOT NULL, mode TEXT NOT NULL
                );
                INSERT INTO mac_alerts VALUES (
                    7, '', 'Earlier notification', 'example/demo', 'https://github.com/example/demo/issues/42', 'persistent'
                );
            """)
        app.init_db()
        app.init_db()
        self.assertEqual(self.cards(), [{
            'id': 7, 'username': '', 'title': 'Earlier notification', 'detail': 'example/demo',
            'url': 'https://github.com/example/demo/issues/42', 'mode': 'persistent',
            'reason': '', 'kind': '', 'updated_at': '', 'comment_url': '', 'commit_url': '', 'focus_number': None, 'activity': '',
        }])

    def test_recent_link_upgrade_updates_same_revision_without_a_new_alert(self):
        self.monitor.poll(FakeClient())
        self.advance()
        raw = thread(reason='comment')
        self.assertEqual(self.monitor.poll(FakeClient([raw]))['new'], 1)
        saved = self.monitor.snapshot()
        self.monitor.mark_read({'username': saved['username'], 'items': saved['items']})
        with app.db_conn() as con:
            cursor = con.execute('SELECT cursor FROM notification_accounts').fetchone()[0]
            con.execute("UPDATE notifications SET comment_url=''")
            con.execute("UPDATE mac_alerts SET comment_url=''")
            con.execute('INSERT INTO notification_link_backfills VALUES (?)', (saved['username'],))
        self.advance()
        client = FakeClient()
        client.fetch_recent_for_links = Mock(return_value=[raw])
        self.assertEqual(self.monitor.poll(client)['new'], 0)
        item = self.monitor.snapshot()['items'][0]
        link = 'https://github.com/example/demo/pull/42#issuecomment-11'
        self.assertEqual(item['comment_url'], link)
        self.assertEqual(item['alert_seq'], saved['items'][0]['alert_seq'])
        self.assertEqual(item['unread'], 0)
        self.assertEqual([card['comment_url'] for card in self.cards()], [link])
        self.assertEqual(client.accounts, [])
        with app.db_conn() as con:
            self.assertEqual(con.execute('SELECT cursor FROM notification_accounts').fetchone()[0], cursor)
        self.advance()
        self.monitor.poll(client)
        client.fetch_recent_for_links.assert_called_once()

    def test_followed_pr_keeps_github_reason_when_both_sources_arrive_together(self):
        self.monitor.poll(FakeClient())
        for minute, reason in enumerate(('mention', 'team_mention', 'review_requested'), start=2):
            with self.subTest(reason=reason):
                self.advance()
                updated = f'2026-11-10T00:{minute:02}:00Z'
                native = thread(updated=updated, reason=reason)
                native['subject']['latest_comment_url'] = f'https://api.github.com/repos/example/demo/issues/comments/{minute}'
                follow = thread('workdesk:pr:42', updated=updated, reason='contribution')
                followed = ([('pr:42', updated, follow)], [], 0,
                            {'https://github.com/example/demo/pull/42': 'workdesk:pr:42'})
                with patch.object(n.contributions, 'followed_updates', return_value=followed):
                    self.assertEqual(self.monitor.poll(FakeClient([native]))['new'], 1)
                self.assertEqual(self.cards()[0]['reason'], reason)
                self.assertEqual([item['reason'] for item in self.monitor.snapshot()['items']], [reason])

    def test_other_accounts_cards_stay_private_and_are_retained(self):
        self.monitor.poll(FakeClient([], 'alice'))
        self.advance()
        self.monitor.poll(FakeClient([thread()], 'alice'))
        self.advance()
        self.monitor.poll(FakeClient([], 'bob'))
        self.assertEqual(self.cards(), [])
        self.setting('github_username', 'alice')
        self.assertEqual(len(self.cards()), 1)

    def test_disabled_and_not_due_never_contact_github(self):
        self.setting('notifications_enabled', False)
        client = Mock()
        self.assertEqual(self.monitor.poll(client)['status'], 'disabled')
        client.get.assert_not_called()
        self.setting('notifications_enabled', True)
        good = FakeClient()
        good.interval = 180
        self.monitor.poll(good)
        self.advance(90)
        self.assertEqual(self.monitor.poll(client)['status'], 'waiting')
        client.get.assert_not_called()
        self.advance(91)
        self.assertEqual(self.monitor.poll(good)['status'], 'success')

    def test_failure_preserves_cursor_inbox_and_backs_off(self):
        self.monitor.poll(FakeClient([thread()]))
        self.advance()
        client = FakeClient()
        client.fetch = Mock(side_effect=n.APIError('Rate limited', 900))
        self.assertEqual(self.monitor.poll(client)['status'], 'error')
        snapshot = self.monitor.snapshot()
        self.assertEqual(snapshot['unread'], 1)
        self.assertEqual(snapshot['status']['error'], 'Rate limited')
        self.advance(600)
        self.assertEqual(self.monitor.poll(client)['status'], 'waiting')
        self.advance(301)
        client = FakeClient([thread('2')])
        self.assertEqual(self.monitor.poll(client)['new'], 1)
        self.assertEqual(client.accounts[0]['cursor'], '2026-11-10T00:01:00Z')
        self.assertIsNone(self.monitor.snapshot()['status']['error'])

    def test_login_warning_is_persistent_once_and_retry_recovers_early(self):
        self.monitor.poll(FakeClient())
        self.advance()
        self.setting('desktop_alert_mode', 'brief')
        self.monitor.token_provider = Mock(side_effect=n.LoginRequired(n.LOGIN_MESSAGE))
        self.assertEqual(self.monitor.poll()['status'], 'error')
        status = self.monitor.snapshot()['status']
        self.assertEqual(status['error_code'], 'login')
        self.assertEqual(status['next_check'], n.stamp(self.clock + timedelta(seconds=120)))
        self.assertEqual([(card['reason'], card['mode']) for card in self.cards()],
                         [('notification_check_failed', 'persistent')])
        self.assertEqual(self.monitor.poll(retry=True)['status'], 'waiting')
        self.advance(15)
        self.assertEqual(self.monitor.poll(retry=True)['status'], 'error')
        self.assertEqual(len(self.cards()), 1)
        self.advance(15)
        self.assertEqual(self.monitor.poll(FakeClient([thread('2')]), retry=True)['new'], 1)
        self.assertEqual([card['reason'] for card in self.cards()], ['mention'])
        self.assertEqual(self.monitor.snapshot()['status']['last_new_count'], 1)
        self.assertIsNone(self.monitor.snapshot()['status']['error_code'])

    def test_manual_retry_respects_server_limits_but_can_skip_local_interval(self):
        self.setting('notification_interval', 600)
        client = FakeClient()
        self.monitor.poll(client)
        denied = Mock()
        self.advance(59)
        self.assertEqual(self.monitor.poll(denied, retry=True)['status'], 'waiting')
        denied.get.assert_not_called()
        self.advance(1)
        client.fetch = Mock(side_effect=n.APIError('Rate limited', 900))
        self.assertEqual(self.monitor.poll(client, retry=True)['status'], 'error')
        self.advance(899)
        self.assertEqual(self.monitor.poll(denied, retry=True)['status'], 'waiting')
        denied.get.assert_not_called()
        self.advance(1)
        self.assertEqual(self.monitor.poll(FakeClient(), retry=True)['status'], 'success')

    def test_accounts_have_independent_baselines_and_inboxes(self):
        self.monitor.poll(FakeClient([thread()], 'alice'))
        self.advance()
        self.assertEqual(self.monitor.poll(FakeClient([thread('2')], 'bob'))['new'], 0)
        snapshot = self.monitor.snapshot()
        self.assertEqual(snapshot['username'], 'bob')
        self.assertEqual([i['thread_id'] for i in snapshot['items']], ['2'])
        with self.assertRaises(ValueError):
            self.monitor.mark_read({'username': 'alice', 'items': snapshot['items']})
        self.setting('github_username', 'alice')
        self.advance()
        result = self.monitor.poll(FakeClient([], 'bob'))
        self.assertEqual(result['status'], 'error')
        self.assertIn('configured for alice', result['error'])

    def test_desktop_disabled_still_collects_inbox(self):
        self.monitor.poll(FakeClient())
        self.setting('desktop_notifications', False)
        self.advance()
        self.monitor.poll(FakeClient([thread()]))
        with app.db_conn() as con:
            self.assertEqual(con.execute('SELECT count(*) FROM mac_alerts').fetchone()[0], 0)
        self.assertEqual(self.monitor.snapshot()['unread'], 1)

    def test_cross_process_lock_does_not_duplicate_or_skip_updates(self):
        if os.name == 'nt':
            self.skipTest('Unix lock probe; Windows uses msvcrt locking')
        import fcntl
        with open(Path(self.temp.name) / 'workdesk.sqlite3.notifications.lock', 'a+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            client = Mock()
            self.assertEqual(self.monitor.poll(client)['status'], 'busy')
            client.get.assert_not_called()
        self.assertEqual(self.monitor.poll(FakeClient())['status'], 'success')

    def test_malformed_page_does_not_advance_checkpoint(self):
        self.monitor.poll(FakeClient())
        self.advance()
        self.assertEqual(self.monitor.poll(FakeClient([thread('2'), {'id':'bad'}]))['status'], 'error')
        self.assertEqual(self.monitor.snapshot()['items'], [])
        with app.db_conn() as con:
            self.assertEqual(con.execute('SELECT cursor FROM notification_accounts').fetchone()[0], '2026-11-10T00:01:00Z')

    def test_initial_query_validator_not_reused_for_incremental_query(self):
        client = FakeClient()
        client.fetch = Mock(return_value=([], {'Last-Modified': 'Tue, 10 Nov 2026 00:00:00 GMT', 'Date': 'Tue, 10 Nov 2026 00:00:30 GMT'}))
        self.monitor.poll(client)
        self.advance()
        followup = FakeClient()
        self.monitor.poll(followup)
        self.assertIsNone(followup.accounts[0]['last_modified'])
        self.assertEqual(followup.accounts[0]['cursor'], '2026-11-10T00:00:30Z')


class TestNotificationAPI(unittest.TestCase):
    def test_pagination_and_incremental_parameters(self):
        client = n.Client('not-a-real-token')
        client.get = Mock(side_effect=[([thread()], {'Link': '<https://api.github.com/notifications?page=2>; rel="next"'}), ([thread('2')], {})])
        account = {'cursor':'2026-11-10T01:00:00Z', 'last_modified':'date-header'}
        rows, _ = client.fetch(account)
        self.assertEqual(len(rows), 2)
        first, second = client.get.call_args_list
        self.assertEqual(first.args[1]['per_page'], 50)
        self.assertEqual(first.args[1]['participating'], 'true')
        self.assertEqual(first.args[1]['all'], 'true')
        self.assertEqual(first.args[1]['since'], '2026-11-10T00:59:00Z')
        self.assertEqual(first.args[2], 'date-header')
        self.assertIsNone(second.args[2])

    def test_304_and_rate_limit_headers(self):
        client = n.Client('not-a-real-token')
        headers = Message(); headers['X-Poll-Interval'] = '180'
        with patch.object(n, 'urlopen', side_effect=HTTPError('https://api.github.com/notifications',304,'Not modified',headers,io.BytesIO())):
            self.assertIsNone(client.get('/notifications')[0])
            self.assertEqual(client.interval, 180)
        headers['Retry-After'] = '900'
        with patch.object(n, 'urlopen', side_effect=HTTPError('https://api.github.com/notifications',403,'Forbidden',headers,io.BytesIO())):
            with self.assertRaises(n.APIError) as caught:
                client.get('/notifications')
        self.assertEqual(caught.exception.delay, 900)
        self.assertIn('fine-grained tokens', str(caught.exception))

    def test_safe_github_links(self):
        payload = thread(subject={'title':'Untrusted " text', 'type':'Issue', 'url':'javascript:alert(1)'})
        self.assertEqual(n.normalize(payload)['url'], 'https://github.com/notifications')
        self.assertEqual(n.normalize(thread())['url'], 'https://github.com/example/demo/pull/42')

    def test_comment_destinations_match_the_thread_and_leave_review_requests_at_the_pr(self):
        api = 'https://api.github.com/repos/example/demo'
        web = 'https://github.com/example/demo'
        for kind, target, expected in (
            ('issues', api+'/issues/comments/9', web+'/issues/42#issuecomment-9'),
            ('pulls', api+'/issues/comments/9', web+'/pull/42#issuecomment-9'),
            ('pulls', api+'/pulls/comments/9', web+'/pull/42#discussion_r9'),
            ('pulls', api+'/pulls/42/reviews/9', web+'/pull/42#pullrequestreview-9'),
            ('discussions', web+'/discussions/42#discussioncomment-9', web+'/discussions/42#discussioncomment-9'),
            ('pulls', api+'/pulls/41/comments/9', ''),
            ('pulls', api+'/pulls/42', ''),
            ('pulls', 'https://example.com/repos/example/demo/issues/comments/9', ''),
            ('pulls', 'https://api.github.com/repos/example/other/issues/comments/9', ''),
            ('issues', web+'/issues/41#issuecomment-9', ''),
            ('issues', 'javascript:alert(1)', ''),
            ('issues', None, ''),
        ):
            with self.subTest(kind=kind, target=target):
                subject = {'url': f'{api}/{kind}/42', 'latest_comment_url': target}
                self.assertEqual(n.normalize(thread(reason='comment', subject=subject))['comment_url'], expected)
                self.assertEqual(n.normalize(thread(reason='review_requested', subject=subject))['comment_url'], '')

    def test_watcher_configuration_contains_no_token(self):
        import plistlib
        with tempfile.TemporaryDirectory() as folder, patch.object(app.sys, 'platform', 'darwin'), patch.object(app, 'watcher_path', return_value=Path(folder)/'watcher.plist'), patch.dict(os.environ, {'WORKDESK_DATA_DIR': folder, 'GH_TOKEN':'secret-test-token'}), patch.object(app.subprocess, 'run', return_value=Mock(returncode=0)):
            app.init_db()
            app.install_watcher()
            config = plistlib.loads((Path(folder)/'watcher.plist').read_bytes())
            self.assertEqual(config['StartInterval'], 60)
            self.assertEqual(config['ProgramArguments'][-1], 'check-notifications')
            self.assertEqual(Path(config['ProgramArguments'][1]), Path(__file__).resolve().parents[1] / 'app.py')
            self.assertEqual(Path(config['WorkingDirectory']), Path(config['ProgramArguments'][1]).parent)
            self.assertNotIn('secret-test-token', str(config))
            app.remove_watcher()
            self.assertFalse((Path(folder)/'watcher.plist').exists())


if __name__ == '__main__':
    unittest.main()
