from datetime import date, timedelta, timezone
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
            self.assertIn('updated:>=2026-12-10', q)
            if 'mentions:' in q:
                url = ISSUE if 'is:issue' in q else PR
            else:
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
            result = search.search(reader, 'fixture', {'mode': 'review_requests', 'queries': ['review']}, 'UTC')
        self.assertEqual({row['id'] for row in result['matches']}, {1, 4})
        self.assertEqual({c.args[1][0]['operand'] for c in fetch.call_args_list}, {'mentioned', 'private', 1, 4})
        self.assertEqual(result['matches'][0]['date'], '2026-12-23')

    def test_reply_context_is_limited_to_the_requester_and_viewer_in_the_same_topic(self):
        reader = Mock()
        reader.check_connection.return_value = {'user_id': 7, 'site': 'https://example.test'}
        request = {'type': 'stream', 'sender_id': 9, 'stream_id': 22, 'subject': 'Review',
                   'timestamp': CHAT['timestamp'], 'content': 'Can you review and summarize?',
                   'display_recipient': 'Dev', 'id': 1, 'flags':['mentioned']}

        def fetch(connection, filters, **options):
            if filters[0]['operator'] != 'with':
                return [request, {**request, 'id': 6, 'subject': '✔ Finished'}], {}
            return [request, {**request, 'id': 2, 'sender_id': 7, 'content': 'Here is the summary.'},
                    {**request, 'id': 3, 'sender_id': 8}, {**request, 'id': 4, 'subject': 'Other'},
                    {**request, 'id': 5, 'timestamp': CHAT['timestamp'] + 200000}], {}

        with patch.object(search.zulip, 'fetch_messages', side_effect=fetch):
            matches = search.search(reader, 'fixture', {'mode':'review_requests', 'queries':['review']})['matches']
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]['follow_up'], [{'text':'Here is the summary.', 'from_you':True}])

    def test_review_window_is_inclusive_and_shared_across_sources(self):
        for plan, start, end in [({}, '2026-12-11', '2026-12-24'),
                                 ({'period':'previous_week_to_today'}, '2026-12-14', '2026-12-24'),
                                 ({'start':'2026-11-01', 'end':'2026-11-12'}, '2026-11-01', '2026-11-12')]:
            github, zulip = Mock(return_value={}), Mock(return_value={'matches':[]})
            result = review_queue.collect({**PLAN, **plan}, TODAY, github, zulip)
            for data in [result, github.call_args.args[0], zulip.call_args.args[0]]:
                self.assertEqual((data['start'], data['end']), (start, end))

    def verified(self, thread, *, chat=None, viewer='tester', visibility='PUBLIC'):
        client = Mock()
        client.graphql.return_value = {'data':{'viewer':{'login':viewer}, 'r0':{
            'visibility':visibility, 'issueOrPullRequest':{'title':'Demo', 'url':PR, 'state':'OPEN', **thread}}}}
        github = Mock(return_value={'viewer':'tester', 'results':[{'url':PR, 'matched_by':['direct review requests']}]})
        zulip = Mock(return_value={'matches':[chat] if chat else []})
        report = review_queue.collect(PLAN, TODAY, github, zulip, review_client=lambda: client,
                                      zone=timezone(timedelta(hours=11)))
        self.assertNotIn(CHAT['content'], str(client.graphql.call_args))
        return report

    def test_closed_or_unverified_links_cannot_return_from_zulip(self):
        chat = {**CHAT, 'content':CHAT['content'] + ' ' + PR + '#issuecomment-1'}
        for options in [{'thread':{'state':'MERGED'}}, {'thread':{'state':'CLOSED'}},
                        {'thread':{}, 'viewer':'other'}, {'thread':{}, 'visibility':'PRIVATE'},
                        {'thread':{'reviews':{'nodes':[{'author':{'login':'tester'}, 'state':'APPROVED',
                                                         'submittedAt':'2026-12-24T00:00:00Z'}]}}}]:
            result = self.verified(**options, chat=chat)
            self.assertFalse(result['zulip']['matches'])
            self.assertFalse(result['github']['results'])

    def test_actual_request_date_and_a_later_rerequest(self):
        target = {'requestedReviewer':{'login':'tester'}}
        event = {**target, 'actor':{'login':'requester'}, 'createdAt':'2026-12-10T13:00:00Z'}
        thread = {'reviewRequests':{'nodes':[target]}, 'timelineItems':{'nodes':[event]}}
        result = self.verified(thread)['github']['results']
        self.assertEqual(result[0]['date'], '2026-12-11')
        self.assertEqual(result[0]['request']['by'], 'requester')
        event['createdAt'] = '2026-12-10T12:59:59Z'
        self.assertFalse(self.verified(thread)['github']['results'])
        event['createdAt'] = '2026-12-16T12:00:00Z'
        thread['reviews'] = {'nodes':[{'state':'COMMENTED', 'submittedAt':'2026-12-17T00:00:00Z',
                                      'author':{'login':'tester'}}]}
        self.assertFalse(self.verified(thread)['github']['results'])
        event['createdAt'] = '2026-12-18T00:00:00Z'
        self.assertTrue(self.verified(thread)['github']['results'])
        thread['reviewRequests']['nodes'].clear()
        self.assertFalse(self.verified(thread)['github']['results'])

    def test_recent_updates_do_not_revive_old_or_answered_mentions(self):
        mention = {'author':{'login':'other'}, 'bodyText':'@tester please review', 'createdAt':'2026-11-01T00:00:00Z'}
        comments = [mention]
        thread = {'comments':{'nodes':comments}}
        self.assertFalse(self.verified(thread)['github']['results'])
        mention['createdAt'] = '2026-12-22T00:00:00Z'
        self.assertIn('mention', self.verified(thread)['github']['results'][0])
        comments.append({'author':{'login':'tester'}, 'bodyText':'Done', 'createdAt':'2026-12-23T00:00:00Z'})
        self.assertFalse(self.verified(thread)['github']['results'])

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
        data['messages'] = [{'role':'user', 'content':'What was pending yesterday?'},
                            {'role':'assistant', 'content':'Stale pending list'}, *data['messages']]
        data['context'] = 'Stale saved review'
        answer = {'points':[{'text':'Check the docs', 'source_ids':[81, 82]}]}
        with patch.object(api, 'complete', side_effect=[json.dumps(PLAN), json.dumps(answer)]) as complete:
            result = api.chat({**data, 'search_zulip': True}, lookup=github, zulip_lookup=zulip, today=TODAY)
        self.assertIn('"lookup":"reviews"', complete.call_args_list[0].kwargs['instructions'])
        self.assertIn('Stale pending list', str(complete.call_args_list[0].args))
        self.assertNotIn('Stale', str(complete.call_args.args))
        self.assertEqual(result['lookups'], ['github', 'zulip'])
        self.assertEqual(result['review_fallback'], {'viewer':''})
        self.assertIn('2026-12-11 – 2026-12-24', result['reply'])
        self.assertIn(CHAT['url'], result['reply'])
        self.assertEqual(len(result['zulip_sources']), 1)
        self.assertNotIn('sensitive error', str(complete.call_args))
        saved = api.history(result['chat_id'])['messages'][-1]
        self.assertNotIn('review_fallback', saved)
        self.assertEqual(saved['lookups'], ['github', 'zulip'])

    def test_mixed_message_keeps_independent_open_requests_and_preserves_original_quote(self):
        urls = [PR[:-2] + str(i) for i in range(11, 18)]
        chat = {**CHAT, 'content':'Please look at these ' + ' '.join(urls[:-1]), 'additional_links':[urls[-1]],
                'date':'2026-12-23'}
        client = Mock()
        data = {'viewer':{'login':'tester'}}
        for i, url in enumerate(urls):
            thread = {'url':url, 'state':'OPEN', 'title':'Example'}
            if i == 0:
                thread['state'] = 'MERGED'
            if i == 1:
                thread['reviews'] = {'nodes':[{'state':'APPROVED', 'author':{'login':'tester'},
                                                'submittedAt':'2026-12-23T18:00:00Z'}]}
            if i == 2:
                thread['author'] = {'login':'tester'}
            if i == 3:
                continue
            data[f'r{i}'] = {'visibility':'PUBLIC', 'issueOrPullRequest':thread}
        client.graphql.return_value = {'data':data}
        github = Mock(return_value={'viewer':'tester', 'results':[]})
        zulip = Mock(return_value={'matches':[chat]})
        report = review_queue.collect(PLAN, TODAY, github, zulip, review_client=lambda:client)
        self.assertTrue(zulip.call_args.args[0]['review_links'])
        self.assertEqual(report['github']['unverified_threads'], 1)
        self.assertEqual(report['zulip']['matches'][0]['verified_open'], urls[4:])
        evidence = review_queue.model_evidence(report)
        self.assertIn(urls[0], report['zulip']['matches'][0]['content'])
        for excluded in urls[:4]:
            self.assertNotIn(excluded, str(evidence))
        for eligible in urls[4:]:
            self.assertIn(eligible, str(evidence))
        _, links = review_queue.complete_links('Check ' + urls[4].replace('demo', 'DEMO'), report)
        self.assertEqual([item['url'] for item in links], urls[5:])
        self.assertTrue(all(item['source'] == CHAT['url'] for item in links))

    def test_link_search_without_review_phrases_stays_in_scope_and_skips_unrelated_messages(self):
        reader = Mock()
        reader.check_connection.return_value = {'user_id': 7, 'site':'https://example.test'}
        base = {'type':'stream', 'sender_id':9, 'stream_id':22, 'subject':'Feedback', 'timestamp':CHAT['timestamp'],
                'flags':['mentioned'], 'content':'Please check ' + PR, 'display_recipient':'Dev', 'id':1}

        def fetch(connection, filters, **kwargs):
            if filters[0]['operator'] == 'with':
                return [base], {}
            self.assertEqual(kwargs.get('anchor'), 'date')
            self.assertTrue(kwargs.get('include'))
            self.assertEqual(filters[0], {'operator':'stream', 'operand':'Dev'})
            self.assertIn({'operator':'is', 'operand':'mentioned'}, filters)
            if filters[-1]['operator'] == 'search':
                return [], {}
            self.assertEqual(filters[-1], {'operator':'has', 'operand':'link'})
            return [base, {**base, 'id':2, 'sender_id':7}, {**base, 'id':3, 'content':'https://example.test'},
                    {**base, 'id':4, 'flags':[]}, {**base, 'id':5, 'timestamp':123456},
                    {**base, 'id':6, 'timestamp':CHAT['timestamp'] + 3 * 86400}], {}

        plan = {'mode':'review_requests','queries':['review'], 'channel':'Dev',
                'start':'2026-12-11', 'end':'2026-12-24'}
        with patch.object(search.zulip, 'fetch_messages', side_effect=fetch):
            self.assertEqual(search.search(reader, 'fixture', plan)['matches'], [])
            result = search.search(reader, 'fixture', {**plan, 'review_links':True})
        self.assertEqual([row['id'] for row in result['matches']], [1])

    def test_model_omissions_do_not_hide_verified_reviews_or_repeat_links(self):
        other = PR[:-2] + '110'
        report = {'github':{'results':[{'url':PR, 'date':'2026-12-21', 'request':{'target':'team'}}]},
                  'zulip':{'matches':[{**CHAT, 'date':'2026-12-20', 'verified_open':[PR, other]},
                                      {**CHAT, 'date':'2026-12-22', 'verified_open':[other]}]}}
        answer, refs = review_queue.complete_links('Other results', report)
        self.assertIn('example/demo#11', answer)
        self.assertEqual(refs, [{'url':other, 'date':'2026-12-22', 'source':CHAT['url']}])
        answer, refs = review_queue.complete_links(PR + '#discussion_r42 ' + other, report)
        self.assertFalse(refs)
        self.assertNotIn('Pending reviews', answer)

    def test_large_formal_queue_is_not_crowded_out_by_mentions(self):
        client = Mock()

        def get(path, params=None):
            if path == '/user':
                return {'login':'tester'}
            start = 100 if 'mentions:' in params['q'] else 1
            return {'total_count':35, 'items':[{'html_url':PR[:-2] + str(i)} for i in range(start, start + 35)]}

        client.get.side_effect = get
        result = chat_lookup.personal_lookup(client, {'personal':'review_queue', 'start':'2026-12-11',
                                                      'end':'2026-12-24'}, lambda: [])
        formal = [r for r in result['results'] if 'direct review requests' in r['matched_by']]
        self.assertEqual(len(formal), 35)
        self.assertEqual(result['checks']['direct review requests']['status'], 'verified')
        self.assertEqual(result['status'], 'partial')

    def test_unconfirmed_links_survive_chat_history_without_becoming_pending_tasks(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        api = assistant.Assistant(lambda: Path(folder.name), 'Test')
        config = api.configure({'provider':'compatible', 'model':'test', 'endpoint':assistant.LOCAL_ENDPOINT})
        data = {'provider':'compatible', 'connection':config['providers']['compatible']['connection'],
                'chat_id':None, 'search_zulip':True, 'zulip_connection':'fixture',
                'messages':[{'role':'user', 'content':'What am I asked to review?'}]}
        client = Mock()
        client.graphql.return_value = {'data':{'viewer':{'login':'tester'},
            'r0':{'visibility':'PUBLIC', 'issueOrPullRequest':{'url':PR, 'state':'OPEN'}},
            'r1':{'visibility':'PUBLIC', 'issueOrPullRequest':{'url':ISSUE, 'state':'CLOSED'}}}}
        github = Mock(return_value={'viewer':'tester', 'results':[]})
        zulip = Mock(return_value={'matches':[{**CHAT, 'date':'2026-12-23', 'content':PR + ' ' + ISSUE}]})
        with patch.object(api, 'complete', side_effect=[json.dumps(PLAN), '{"answer":"No formal requests."}']) as model:
            result = api.chat(data, lookup=github, zulip_lookup=zulip, today=TODAY, review_client=lambda:client)
        self.assertNotIn(ISSUE, str(model.call_args.args))
        self.assertNotIn(PR, result['reply'])
        self.assertEqual(result['review_links'], [{'url':PR, 'date':'2026-12-23', 'source':CHAT['url']}])
        self.assertEqual(api.history(result['chat_id'])['messages'][-1]['review_links'], result['review_links'])
