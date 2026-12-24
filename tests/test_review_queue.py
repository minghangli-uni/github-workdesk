from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.workdesk.ai import assistant, chat_lookup, review_queue
from src.workdesk.github.rate_limit import RateLimited
from src.workdesk.zulip import search


TODAY = date(2026, 12, 24)
PLAN = {'lookup': 'reviews', 'sources': ['github', 'zulip']}
PR = 'https://github.com/example/demo/pull/11'
ISSUE = 'https://github.com/example/demo/issues/13'
CHAT = {'id': 81, 'sender': 'Sam Example', 'timestamp': 1798040400, 'conversation': 'Dev',
        'topic': 'Docs', 'content': 'Can you review the docs?', 'url': 'https://example.test/#narrow/channel/2/near/81'}


class TestReviewQueue(unittest.TestCase):
    def test_collects_formal_and_informal_requests_without_recent_repo_bias(self):
        client = Mock()

        def get(path, params=None):
            if path == '/user':
                return {'login': 'verified-viewer'}
            q = params['q']
            self.assertIn('is:public', q)
            self.assertIn('is:open', q)
            self.assertIn('verified-viewer', q)
            self.assertNotIn('repo:', q)
            if 'mentions:' in q:
                self.assertIn('updated:2026-11-25..2026-12-24', q)
                url = ISSUE if 'is:issue' in q else PR
            else:
                self.assertNotIn('updated:', q)
                url = PR
            return {'total_count': 1, 'items': [{'html_url': url}]}

        client.get.side_effect = get
        focus = Mock(return_value=['repo:other/repo'])
        github = lambda plan: chat_lookup.personal_lookup(client, plan, focus)
        result = review_queue.collect(PLAN, TODAY, github, Mock(return_value={'matches': []}))
        focus.assert_not_called()
        self.assertEqual(client.get.call_count, 5)
        rows = {r['url']: r['matched_by'] for r in result['github']['results']}
        self.assertEqual(rows[PR], ['direct review requests', 'review requests including teams', 'pr mentions'])
        self.assertEqual(rows[ISSUE], ['issue mentions'])

    def test_unavailable_or_limited_identity_never_guesses_login(self):
        for failure, reason in [(RateLimited('later'), 'rate limit'), (TimeoutError(), 'reach GitHub')]:
            client = Mock()
            client.get.side_effect = failure
            result = chat_lookup.personal_lookup(client, {'personal':'review'}, lambda: [])
            self.assertIn(reason, result['detail'])
            self.assertFalse(result['viewer'])
            self.assertFalse(result['results'])

    def test_transient_account_failure_retries_once_and_obeys_cooldown(self):
        client = Mock()
        client.get.side_effect = [TimeoutError(), {'login':'actual-viewer'}]
        result = chat_lookup.personal_lookup(client, {'personal':'identity'}, lambda: [])
        self.assertEqual(result['viewer'], 'actual-viewer')
        client.get.reset_mock()
        client.get.side_effect = RateLimited('later')
        result = chat_lookup.personal_lookup(client, {'personal':'identity'}, lambda: [])
        client.get.assert_called_once_with('/user')
        self.assertEqual(result['retry_at'], 'later')

    def test_invalid_scope_and_disabled_source_never_broaden_the_search(self):
        github, zulip = Mock(), Mock()
        for spec in ({'repo': 'unscoped'}, {'org': 'one', 'repo': 'two/demo'},
                     {'start': 'bad-date'}, {'sources': ['web']}):
            review_queue.collect({**PLAN, 'sources':['github'], **spec}, TODAY, github, zulip)
        github.assert_not_called()
        zulip.assert_not_called()
        github.return_value = {'results': [{'url': PR}]}
        zulip.side_effect = TimeoutError('sensitive error')
        report = review_queue.collect({**PLAN, 'repo': 'example/demo'}, TODAY, github, zulip)
        self.assertEqual(github.call_args.args[0]['repo'], 'example/demo')
        self.assertEqual(report['github']['results'][0]['url'], PR)
        self.assertEqual(report['zulip']['status'], 'unavailable')
        self.assertNotIn('sensitive error', str(report))

    def test_zulip_only_incoming_mentions_and_private_requests(self):
        connection = {'user_id': 7, 'site': 'https://example.test'}
        reader = Mock()
        reader.check_connection.return_value = connection
        base = {'type': 'stream', 'sender_id': 9, 'stream_id': 22, 'subject': 'Review',
                'timestamp': CHAT['timestamp'], 'content': 'Please review', 'display_recipient': 'Dev'}
        rows = [{**base, 'id': 1, 'flags': ['mentioned']}, {**base, 'id': 2},
                {**base, 'id': 3, 'sender_id': 7, 'flags': ['mentioned']},
                {**base, 'id': 4, 'type': 'private', 'display_recipient': [{'id': 7}, {'id': 9}]}]
        with patch.object(search.zulip, 'fetch_messages', return_value=(rows, {})) as fetch:
            result = search.search(reader, 'fixture', {'mode': 'review_requests', 'queries': ['review']})
        self.assertEqual({row['id'] for row in result['matches']}, {1, 4})
        self.assertEqual({c.args[1][0]['operand'] for c in fetch.call_args_list}, {'mentioned', 'private'})

    def test_opt_in_and_partial_answer_with_local_fallback(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        api = assistant.Assistant(lambda: Path(folder.name), 'Test')
        config = api.configure({'provider':'compatible', 'model':'test', 'endpoint':assistant.LOCAL_ENDPOINT})
        data = {'provider':'compatible', 'connection':config['providers']['compatible']['connection'],
                'zulip_connection':'fixture', 'chat_id':None,
                'messages':[{'role':'user', 'content':'What needs my review across chat, issues and PRs?'}]}
        github = Mock(side_effect=TimeoutError('sensitive error'))
        zulip = Mock(return_value={'status':'matches', 'matches':[CHAT]})
        with patch.object(api, 'complete', return_value=json.dumps(PLAN)):
            self.assertEqual(api.chat(data, lookup=github, zulip_lookup=zulip), {'zulip_required': True})
        github.assert_not_called()
        zulip.assert_not_called()
        answer = {'points':[{'text':'Check the docs', 'source_ids':[81, 82]}]}
        with patch.object(api, 'complete', side_effect=[json.dumps(PLAN), json.dumps(answer)]) as complete:
            result = api.chat({**data, 'search_zulip': True}, lookup=github, zulip_lookup=zulip, today=TODAY)
        self.assertIn('"lookup":"reviews"', complete.call_args_list[0].kwargs['instructions'])
        self.assertEqual(result['lookups'], ['github', 'zulip'])
        self.assertEqual(result['review_fallback'], {'viewer':''})
        self.assertIn(CHAT['url'], result['reply'])
        self.assertEqual(len(result['zulip_sources']), 1)
        self.assertNotIn('sensitive error', str(complete.call_args))
        saved = api.history(result['chat_id'])['messages'][-1]
        self.assertNotIn('review_fallback', saved)
        self.assertEqual(saved['lookups'], ['github', 'zulip'])
