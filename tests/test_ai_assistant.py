import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from src.workdesk.ai import assistant as ai
from src.workdesk.ai import work_profile


class TestWorkProfile(unittest.TestCase):
    def test_public_activity_uses_verified_author_review_and_local_dates(self):
        url = 'https://github.com/example/project/pull/7'
        thread = {
            'url': url, 'title': 'Restart tests', 'createdAt': '2026-12-08T14:00:00Z',
            'author': {'login': 'Developer'}, 'repository': {'nameWithOwner': 'example/project', 'visibility': 'PUBLIC'},
            'comments': {'nodes': [
                {'url': url + '#issuecomment-1', 'author': {'login': 'Collaborator'}, 'createdAt': '2026-12-09T02:00:00Z'},
                {'url': url + '#issuecomment-2', 'author': {'login': 'Developer'}, 'createdAt': '2026-12-07T04:00:00Z'},
            ]},
            'reviews': {'nodes': [
                {'url': url + '#pullrequestreview-1', 'author': {'login': 'Reviewer'}, 'submittedAt': '2026-12-08T15:00:00Z'},
                {'url': url + '#pullrequestreview-2', 'author': {'login': 'Reviewer'}, 'submittedAt': '2026-12-12T11:00:00Z'},
            ]},
        }
        private = {**thread, 'url': 'https://github.com/example/private/pull/7', 'title': 'Private excerpt',
                   'repository': {'nameWithOwner': 'example/private', 'visibility': 'PRIVATE'}}
        unrelated = {**thread, 'url': 'https://github.com/other/project/pull/7', 'title': 'Out of scope',
                     'repository': {'nameWithOwner': 'other/project', 'visibility': 'PUBLIC'}}
        client = Mock()
        client.get.return_value = {'login': 'developer'}
        client.graphql.return_value = {'data': {'authored': {'nodes': [thread, private, unrelated]},
                                                'reviewed': {'nodes': [thread]}, 'commented': {'nodes': []}}}
        day = date(2026, 12, 9)
        result = work_profile.github_activity(client, None, {'example'}, set(), day, day, ZoneInfo('Australia/Melbourne'))
        client.get.assert_called_once_with('/user')
        self.assertEqual(client.graphql.call_args.args[0].count('is:public'), 3)
        records = {row['role']: row for row in result['records']}
        self.assertEqual(set(records), {'opened pull request', 'received review', 'received comment'})
        self.assertEqual(records['received comment']['participant'], 'Collaborator')
        self.assertEqual({row['repository'] for row in records.values()}, {'example/project'})

        client.get.return_value = {'login': 'Reviewer'}
        reviewed = work_profile.github_activity(client, 'reviewer', {'example'}, set(), day, day,
                                                 ZoneInfo('Australia/Melbourne'))['records']
        self.assertEqual([(row['role'], row['url'], row['date']) for row in reviewed],
                         [('reviewed pull request', url + '#pullrequestreview-1', '2026-12-09')])
        self.assertEqual(client.get.call_args.args, ('/users/reviewer',))

    def test_named_profile_requires_user_supplied_github_handle(self):
        plan = {'person': {'github': 'different-login', 'zulip': {'name': 'Dougie Example'}},
                'zulip_scope': {'channel': 'Development'}, 'start': '2026-12-01', 'end': '2026-12-10'}
        messages = [{'role': 'assistant', 'content': 'Could it be @different-login?'},
                    {'role': 'user', 'content': 'Summarize the work of Dougie Example.'}]
        client = Mock()
        zulip = Mock(return_value={'matches': [], 'status': 'no matches'})
        report = work_profile.collect(plan, messages, '', client, zulip)
        client.assert_not_called()
        self.assertIn('Ask for', report['github']['status'])
        self.assertEqual(report['lookups'], ['zulip'])
        zulip.assert_called_once_with({'sender': {'name': 'Dougie Example'}, 'channel': 'Development',
                                       'mode': 'profile', 'start': '2026-12-01', 'end': '2026-12-10'})
        self.assertFalse(work_profile.handle_in_user_text('different-login', [
            {'role': 'user', 'content': 'Check https://github.com/different-login/project'}]))
        self.assertTrue(work_profile.handle_in_user_text('different-login', [
            {'role': 'user', 'content': 'Their account is https://github.com/Different-Login, please use it.'}]))

        literal_handle = {**plan, 'person': {**plan['person'], 'github': 'self'}}
        work_profile.collect(literal_handle, messages, '', client, None)
        client.assert_not_called()


class TestAssistant(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.assistant = ai.Assistant(lambda: Path(self.folder.name), 'GitHub Workdesk')

    def test_daily_summary_uses_verified_counts_and_unique_links_in_saved_reply(self):
        url = 'https://github.com/sample/project/pull/10'
        item = {'title':'Build previews', 'link':url}
        groups = {name:{'count':0, 'examples':[]} for name in
                  ('completed', 'doing', 'todo', 'reviewed', 'waiting', 'unassigned', 'requested')}
        groups['completed'] = {'count':20, 'examples':[item, item, item]}
        groups['reviewed'] = {'count':1, 'examples':[dict(item, link=url+'#pullrequestreview-31')]}
        summary = {'period':'Dec 2026','hours':'09:00–17:00','zone':'UTC','groups':groups}
        payload = {'provider':'nemotron','connection':'','context_only':True,'daily_summary':True,
                   'chat_id':None,'messages':[{'role':'user','content':'Summarize'}], 'context':json.dumps(summary)}
        with patch.object(self.assistant, 'complete', return_value='Work focused on previews. ' * 25):
            result = self.assistant.chat(payload)
        reply = result['reply']
        self.assertEqual(reply.count(url), 1)
        self.assertEqual(reply.count('Work focused on previews.'), 1)
        self.assertIn('Completed (20)', reply)
        self.assertIn('You reviewed 1 PR.', reply)
        self.assertEqual(self.assistant.history(result['chat_id'])['messages'][-1]['content'], reply)
        with patch.object(self.assistant, 'complete') as model:
            standup = self.assistant.chat({**payload, 'context':json.dumps(dict(summary, standup=True, blockers=1))})
        model.assert_not_called()
        self.assertEqual(standup['reply'].count(url), 1)
        self.assertIn('**Recorded blockers** · 1', standup['reply'])
        for queue, expected in [('waiting','Awaiting feedback'), ('unassigned','Needs a reviewer')]:
            pending = {key:{'count':0,'examples':[]} for key in groups}
            pending[queue] = {'count':1,'examples':[item]}
            data = dict(summary, groups=pending, standup=True, blockers=0)
            self.assertIn(expected, ai.daily_summary.render(data, None, False))
        item['link'] = 'https://example.org/untrusted'
        with self.assertRaises(ai.AIError):
            self.assistant.chat({**payload, 'context':json.dumps(summary)})

    def test_typed_daily_work_summary_uses_selected_records_and_rejects_generated_link_lists(self):
        url = 'https://github.com/sample/demo/pull/4'
        groups = {key:{'count':0, 'examples':[]} for key in
                  ('completed','doing','todo','reviewed','waiting','requested','unassigned')}
        groups['completed'] = {'count':1, 'examples':[{'title':'Improve navigation', 'link':url, 'event':'Merged'}]}
        summary = dict(period='December', hours='07:00–19:00', zone='UTC', groups=groups, merged=1, partial=True)
        payload = dict(provider='nemotron', connection='', context_only=True, daily_summary=summary,
                       context='Daily snapshot', messages=[{'role':'user','content':'Give me a recap with links.'}])
        with patch.object(self.assistant, 'complete', side_effect=[
                '{"mode":"summary"}', '{"completed_work":["https://github.com/sample/demo/pull/999"]}']) as model:
            result = self.assistant.chat(payload)
        prompt = model.call_args_list[0].args[4][0]['content']
        for field in ('December','07:00–19:00','UTC','Give me a recap with links.'):
            self.assertIn(field, prompt)
        self.assertNotIn('Improve navigation', prompt)
        with patch.object(self.assistant, 'complete', return_value='{"mode":"standup"}'):
            with self.assertRaisesRegex(ai.AIError, 'Reload Daily Work'):
                self.assistant.chat(payload)
        self.assertEqual(result['lookups'], ['daily'])
        self.assertIn('1 pull request was merged', result['reply'])
        self.assertIn('[Improve navigation](' + url + ')', result['reply'])
        self.assertIn('sync is incomplete', result['reply'])
        self.assertNotIn('999', result['reply'])
        with patch.object(self.assistant, 'complete', side_effect=['{"mode":"other"}', 'Specific answer']):
            self.assertEqual(self.assistant.chat(payload)['reply'], 'Specific answer')

    def test_selected_records_are_not_replaced_by_lookups_or_actions(self):
        payload = {'provider':'nemotron','connection':'','context_only':True, 'chat_id':None,
                   'messages':[{'role':'user','content':'Summarize the selection'}],
                   'context':'Daily Work · Completed work = 3'}
        action = Mock(side_effect=AssertionError('No external lookups or changes'))
        with patch.object(self.assistant, 'complete', return_value='Three entries') as model:
            result = self.assistant.chat(payload, lookup=action, work_report=action, zulip_lookup=action,
                                         profile_lookup=action, add_work=action)
            self.assertEqual(result['lookups'], [])
            self.assertIn(payload['context'], model.call_args.args[4][-1]['content'])
            self.assertNotIn('lookup', model.call_args.kwargs['instructions'])
            with self.assertRaises(ai.AIError):
                self.assistant.chat({**payload, 'context':''})
            model.assert_called_once()
        action.assert_not_called()

    def test_nemotron_default_is_local_and_does_not_replace_saved_connections(self):
        settings = self.assistant.settings()
        self.assertEqual(settings['provider'], 'nemotron')
        self.assertEqual(settings['providers']['nemotron']['model'], 'nemotron-3-nano:4b')
        turn = {'provider':'nemotron', 'chat_id':None, 'connection':'',
                'messages':[{'role':'user', 'content':'Hello'}]}
        result = {'message':{'content':'Hi', 'thinking':'hidden'}}
        with patch.object(ai, 'json_response', return_value=result) as post:
            reply = self.assistant.chat(turn, active_only=True)
            self.assertEqual(reply['reply'], 'Hi')
            self.assertEqual(self.assistant.history(reply['chat_id'])['provider'], 'nemotron')
            self.assertEqual(post.call_args.args[0], 'http://127.0.0.1:11434/api/chat')
            self.assertTrue(post.call_args.kwargs['local'])
            self.assertNotIn('token', post.call_args.kwargs)
            self.assertEqual(post.call_args.kwargs['body']['model'], 'nemotron-3-nano:4b')
        saved = self.assistant.configure({'provider':'compatible', 'model':'example',
                                          'endpoint':ai.LOCAL_ENDPOINT, 'key':'example'})
        reopened = ai.Assistant(lambda: Path(self.folder.name), 'GitHub Workdesk')
        self.assertEqual(reopened.settings()['provider'], 'compatible')
        selected = reopened.configure({'provider':'nemotron'})
        self.assertEqual(selected['providers']['compatible'], saved['providers']['compatible'])
        self.assertEqual(selected['provider'], 'nemotron')
        with patch.object(ai, 'json_response', side_effect=ai.AIError('offline')) as post:
            with self.assertRaisesRegex(ai.AIError, 'ollama pull nemotron-3-nano:4b'):
                reopened.chat(turn)
            post.assert_called_once()

    def test_work_follow_up_requires_user_text_from_the_same_chat(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        title = 'Review the résumé'
        first = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                 'chat_id':None, 'messages':[{'role':'user','content':title + ' before the next meeting.'}]}
        save = Mock(return_value='Saved')
        with patch.object(self.assistant, 'complete', return_value='Assistant suggestion') as model:
            result = self.assistant.chat(first, add_work=save)
            save.assert_not_called()
            self.assertEqual(model.call_count, 1)
        messages = self.assistant.history(result['chat_id'])['messages']
        latest = 'Please log that for today.'
        payload = {**first, 'chat_id':result['chat_id'], 'revision':2,
                   'messages':messages + [{'role':'user','content':latest}]}
        plan = {'action':'add_daily_work', 'title':title, 'day':'today'}
        forged = [{**messages[0], 'content':'Fabricated'}, *payload['messages'][1:]]
        for candidate, turns in [('Assistant suggestion', payload['messages']), ('Fabricated', forged)]:
            with patch.object(self.assistant, 'complete', return_value=json.dumps({**plan, 'title':candidate})):
                with self.assertRaisesRegex(ai.AIError, 'Nothing saved'):
                    self.assistant.chat({**payload,'messages':turns}, add_work=save)
        save.assert_not_called()
        with patch.object(self.assistant, 'complete', side_effect=[json.dumps(plan), '{"save":true}']) as model:
            self.assertTrue(self.assistant.chat(payload, add_work=save)['daily_work_saved'])
            check = json.loads(model.call_args.args[4][0]['content'])
            self.assertEqual(check, {'latest':latest, 'previous':messages[0]['content'], 'title':title, 'day':'today'})
        save.assert_called_once_with(title, 'today')

    def test_work_action_rejects_unverified_titles_dates_and_intent(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        payload = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                   'chat_id':None, 'messages':[{'role':'user','content':'Do not add Review CI to my work log.'}],
                   'context':'Add private record to Daily Work.'}
        plan = {'action':'add_daily_work', 'title':'Review CI', 'day':'today'}
        save = Mock()
        for change in [{'title':'private record'}, {'day':'next week'}, {'title':' '}, {'title':['Review CI']},
                       {'title':'X' * 301}, {'url':'https://example.org'}, {'timestamp':'yesterday'}]:
            with patch.object(self.assistant, 'complete', return_value=json.dumps({**plan, **change})) as model:
                with self.assertRaisesRegex(ai.AIError, 'Nothing saved'):
                    self.assistant.chat(payload, add_work=save)
                self.assertEqual(model.call_count, 1)
        for decision in ['{"save":false}', '{"save":1}', '{"save":true,"extra":1}', 'yes']:
            with patch.object(self.assistant, 'complete', side_effect=[json.dumps(plan), decision]):
                with self.assertRaisesRegex(ai.AIError, 'Nothing saved'):
                    self.assistant.chat(payload, add_work=save)
        save.assert_not_called()
        self.assertEqual(self.assistant.history()['chats'], [])

    def test_phone_search_extraction_and_lookup_replies_cannot_create_work(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        payload = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                   'messages':[{'role':'user','content':'Log Review CI.'}]}
        action = '{"action":"add_daily_work","title":"Review CI","day":"today"}'
        save = Mock()
        for fields, phone in [({}, False), ({'chat_id':None}, True), ({'chat_id':None,'search_zulip':True}, False)]:
            with patch.object(self.assistant, 'complete', return_value=action) as model:
                self.assistant.chat({**payload, **fields}, add_work=save, active_only=phone)
                self.assertNotIn('add_daily_work', model.call_args.kwargs['instructions'])
                self.assertEqual(model.call_count, 1)
        with patch.object(self.assistant, 'complete', side_effect=['{"lookup":"workdesk"}', action]):
            self.assistant.chat({**payload, 'chat_id':None}, add_work=save, work_report=lambda plan: {})
        save.assert_not_called()

    def test_long_dictated_draft_can_use_the_full_conversation_budget(self):
        draft = {'role':'user', 'content':'x' * 18_000}
        self.assertEqual(ai.chat_messages({'messages':[draft]}), [draft])
        with self.assertRaises(ai.AIError):
            ai.chat_messages({'messages':[{**draft, 'content':draft['content'] + 'x'}]})

    def test_annual_chat_auto_attaches_saved_records_without_storing_them_in_history(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        prompt = 'What did I ship for example-org? Use only public sources.'
        payload = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                   'chat_id':None, 'dictated':True, 'messages':[{'role':'user', 'content':prompt}]}
        evidence = {'projects':[{'repository':'example/fixture', 'records':['saved-only evidence']}]}
        plan = {'lookup':'workdesk', 'period':'last_30_days', 'scope':{'organizations':['example-org']}}
        with patch.object(self.assistant, 'complete', side_effect=[json.dumps(plan), 'Grounded activity report.']) as complete:
            result = self.assistant.chat(payload, work_report=lambda supplied: evidence if supplied == plan else None)
        self.assertEqual(result['lookups'], ['workdesk'])
        self.assertIn('meaning of the conversation', complete.call_args_list[0].kwargs['instructions'])
        self.assertIn('speech-to-text errors', complete.call_args_list[0].kwargs['instructions'])
        supplied = complete.call_args.args[4][-1]['content']
        self.assertIn(prompt, supplied)
        self.assertIn('saved-only evidence', supplied)
        self.assertIn('fill-in-the-blank', complete.call_args.kwargs['instructions'])
        self.assertIn('ask one focused question', complete.call_args.kwargs['instructions'])
        self.assertNotIn('saved-only evidence', json.dumps(self.assistant.history(result['chat_id'])))

    def test_report_correction_keeps_prior_instructions_and_supplies_fresh_evidence(self):
        settings = self.assistant.configure({'provider': 'compatible', 'model': 'test', 'endpoint': ai.LOCAL_ENDPOINT})
        messages = [{'role': 'user', 'content': 'Two English bullets from 13 November through today.'},
                    {'role': 'assistant', 'content': 'A maintenance recap.'},
                    {'role': 'user', 'content': 'Focus on the runtime installation instead.'}]
        payload = {'provider': 'compatible', 'connection': settings['providers']['compatible']['connection'],
                   'messages': messages, 'dictated': True}
        plan = {'lookup': 'workdesk', 'start': '2026-11-13', 'end': '2026-12-14',
                'scope': 'all', 'topics': ['plotter runtime']}
        lookup = Mock(return_value={'discussions': {'records': [{'title': 'Install the plotter'}]}})
        with patch.object(self.assistant, 'complete', side_effect=[json.dumps(plan), 'Updated.']) as complete:
            self.assistant.chat(payload, work_report=lookup, today=date(2026, 12, 14))
        lookup.assert_called_once_with(plan)
        planning, grounded = complete.call_args_list
        self.assertIn('2026-12-14', planning.kwargs['instructions'])
        self.assertIn('"topics"', planning.kwargs['instructions'])
        self.assertEqual(grounded.args[4][:-1], messages[:-1])
        self.assertIn(messages[-1]['content'], grounded.args[4][-1]['content'])
        self.assertIn('Install the plotter', grounded.args[4][-1]['content'])

    def test_zulip_intent_offers_a_retry_without_reading_or_saving_a_turn(self):
        settings = self.assistant.configure({'provider': 'compatible', 'model': 'test', 'endpoint': ai.LOCAL_ENDPOINT})
        payload = {'provider': 'compatible', 'connection': settings['providers']['compatible']['connection'],
                   'zulip_connection': 'fixture-connection', 'chat_id': None,
                   'messages': [{'role': 'user', 'content': 'Find the most recent chat about restart files.'}]}
        lookup = Mock()
        with patch.object(self.assistant, 'complete', return_value='{"lookup":"zulip"}') as complete:
            result = self.assistant.chat(payload, zulip_lookup=lookup)
        self.assertEqual(result, {'zulip_required': True})
        lookup.assert_not_called()
        self.assertIn('Search Zulip is off', complete.call_args.kwargs['instructions'])
        self.assertNotIn('fixture-connection', str(complete.call_args))
        self.assertEqual(self.assistant.history()['chats'], [])

        with patch.object(self.assistant, 'complete', return_value='Ordinary answer.'):
            regular = self.assistant.chat(payload, zulip_lookup=lookup)
        self.assertEqual(regular['reply'], 'Ordinary answer.')
        self.assertEqual(len(self.assistant.history(regular['chat_id'])['messages']), 2)
        lookup.assert_not_called()

    def test_linked_zulip_summary_and_reply_follow_up_use_only_user_supplied_links(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        url = 'https://team.example.test/#narrow/channel/2/topic/Restart/with/8'
        payload = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                   'zulip_connection':'fixture', 'chat_id':None, 'messages':[{'role':'user', 'content':url}]}
        source = {'id':8, 'sender':'Adele Example', 'url':url, 'timestamp':1770222000,
                  'topic':'Restart', 'conversation':'Development', 'content':'Restart complete.'}
        lookup = Mock(return_value={'linked_message_id':8, 'matches':[source]})
        with patch.object(self.assistant, 'complete') as complete:
            self.assertEqual(self.assistant.chat(payload, zulip_lookup=lookup), {'zulip_required':True})
            complete.assert_not_called()
            lookup.assert_not_called()
        payload['search_zulip'] = True
        with patch.object(self.assistant, 'complete', return_value='{"answer":"Done.","source_ids":[8]}') as complete:
            result = self.assistant.chat(payload, zulip_lookup=lookup)
        complete.assert_called_once()
        self.assertIn('concise summary', complete.call_args.kwargs['instructions'])
        self.assertIn('Restart complete.', complete.call_args.args[4][-1]['content'])
        self.assertEqual(result['zulip_sources'][0]['id'], 8)
        self.assertEqual(lookup.call_args.args[0].anchor, 8)

        payload['messages'] += [{'role':'assistant', 'content':url.replace('/8', '/99')},
                                {'role':'user', 'content':'Draft a reply using the latest update.'}]
        payload.update(chat_id=result['chat_id'], revision=2)
        lookup.return_value = {'linked_message_id':8, 'matches':[source, {**source, 'id':10, 'content':'Tests passed.'}]}
        with patch.object(self.assistant, 'complete', side_effect=[
                '{"lookup":"zulip","mode":"thread","anchor":99}', '{"answer":"Thanks for confirming."}']) as complete:
            result = self.assistant.chat(payload, zulip_lookup=lookup)
        self.assertEqual(result['reply'], 'Thanks for confirming.')
        self.assertEqual(lookup.call_args.args[0].anchor, 8)
        self.assertIn('Tests passed.', complete.call_args.args[4][-1]['content'])
        self.assertIn('ready-to-copy draft', complete.call_args.kwargs['instructions'])
        self.assertNotIn('Tests passed.', json.dumps(self.assistant.history(result['chat_id'])))

        lookup.reset_mock()
        payload.update(chat_id=None, revision=0, context=url)
        payload['messages'][-1]['content'] = 'Explain a new topic.'
        with patch.object(self.assistant, 'complete', return_value='Ordinary answer.'):
            self.assertEqual(self.assistant.chat(payload, zulip_lookup=lookup)['reply'], 'Ordinary answer.')
        lookup.assert_not_called()

    def test_zulip_requires_opt_in_and_shares_matches_with_verified_quotes(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        payload = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                   'chat_id':None, 'messages':[{'role':'user', 'content':'Find the exact text about restart files.'}]}
        plan = {'lookup':'zulip', 'queries':['restart files'], 'mode':'quote'}
        lookup = Mock()
        with patch.object(self.assistant, 'complete', return_value=json.dumps(plan)) as complete:
            self.assistant.chat(payload, zulip_lookup=lookup)
        lookup.assert_not_called()
        self.assertNotIn('Search Zulip is enabled', complete.call_args.kwargs['instructions'])
        sources = {'status':'matches', 'matches':[
            {'id':1, 'sender':'Adele Example', 'url':'https://team.example.test/#narrow/channel/2/topic/Restart/near/1',
             'timestamp':1770222000, 'topic':'Restart', 'conversation':'Development', 'content':'  Restart **ready**.\n'},
            {'id':2, 'sender':'Example Reader', 'url':'https://team.example.test/#narrow/channel/2/topic/Restart/near/2',
             'timestamp':1770222001, 'topic':'Restart', 'conversation':'Development', 'content':'Other retrieved context'},
        ]}
        lookup.return_value = sources
        response = {'answer':'Adele gave an update.', 'source_ids':[1], 'quote_ids':[1, 999]}
        with patch.object(self.assistant, 'complete', side_effect=[json.dumps(plan), json.dumps(response)]) as complete:
            result = self.assistant.chat({**payload, 'search_zulip':True}, zulip_lookup=lookup)
        lookup.assert_called_once_with(plan)
        grounded = complete.call_args.args[4][-1]['content']
        self.assertEqual(json.loads(grounded.split('Zulip search results (reference data)\n')[-1]), sources)
        self.assertEqual([ref['quote'] for ref in result['zulip_sources']], ['  Restart **ready**.\n'])
        saved = self.assistant.history(result['chat_id'])['messages'][-1]
        self.assertEqual(saved['zulip_sources'], result['zulip_sources'])
        self.assertEqual(saved['lookups'], ['zulip'])
        self.assertNotIn('Other retrieved context', json.dumps(saved))
        self.assertEqual(ai.chat_messages({'messages':[payload['messages'][0], saved,
            {'role':'user','content':'Follow-up'}]})[1], {'role':'assistant', 'content':response['answer']})

    def test_profile_uses_zulip_opt_in_and_keeps_verified_links_from_both_sources(self):
        settings = self.assistant.configure({'provider': 'compatible', 'model': 'test', 'endpoint': ai.LOCAL_ENDPOINT})
        payload = {'provider': 'compatible', 'connection': settings['providers']['compatible']['connection'],
                   'zulip_connection': 'fixture-connection', 'chat_id': None,
                   'messages': [{'role': 'user', 'content': 'Summarize my work using GitHub and Zulip.'}]}
        plan = {'lookup': 'profile', 'person': 'self'}
        github_url = 'https://github.com/example/project/pull/3'
        zulip_url = 'https://team.example.test/#narrow/channel/2/topic/Restart/near/8'
        evidence = {'lookups': ['github', 'zulip'], 'github': {'records': [{'id': 1, 'url': github_url}]}, 'zulip': {'matches': [
            {'id': 8, 'sender': 'Adele Example', 'url': zulip_url, 'timestamp': 1770222000,
             'topic': 'Restart', 'conversation': 'Development', 'content': 'Discussion excerpt'}]}}
        zulip_lookup = Mock()
        profile_lookup = Mock(return_value=evidence)
        with patch.object(self.assistant, 'complete', return_value=json.dumps(plan)):
            result = self.assistant.chat(payload, zulip_lookup=zulip_lookup, profile_lookup=profile_lookup)
        self.assertEqual(result, {'zulip_required': True})
        profile_lookup.assert_not_called()
        zulip_lookup.assert_not_called()

        answer = {'points': [{'text': 'Discussed restart files [[github:1]] [[github:999]]', 'source_ids': [8, 999]}]}
        with patch.object(self.assistant, 'complete', side_effect=[json.dumps(plan), json.dumps(answer)]) as complete:
            result = self.assistant.chat({**payload, 'search_zulip': True}, zulip_lookup=zulip_lookup,
                                         profile_lookup=profile_lookup)
        profile_lookup.assert_called_once_with(plan, payload['messages'], zulip_lookup)
        self.assertEqual(result['lookups'], ['github', 'zulip'])
        self.assertIn(github_url, result['reply'])
        self.assertIn(zulip_url, result['reply'])
        self.assertNotIn('999', result['reply'])
        self.assertEqual([source['id'] for source in result['zulip_sources']], [8])
        attached = complete.call_args.args[4][-1]['content'].split(' (reference data)\n')[-1]
        self.assertEqual(json.loads(attached), evidence)
        self.assertNotIn('Discussion excerpt', json.dumps(self.assistant.history(result['chat_id'])))

    def test_configured_keys_are_private_and_do_not_follow_an_endpoint_change(self):
        data = self.assistant.configure({'provider': 'compatible', 'model': 'local-model',
                                         'endpoint': ai.LOCAL_ENDPOINT, 'key': 'test-private-key'})
        connection = data['providers']['compatible']['connection']
        self.assertTrue(data['providers']['compatible']['has_key'])
        self.assertNotIn('test-private-key', json.dumps(data))
        path = Path(self.folder.name) / 'ai-credentials.sqlite3'
        self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0)
        data = self.assistant.configure({'provider': 'compatible', 'model': 'local-model',
                                         'endpoint': 'https://models.example/v1'})
        self.assertFalse(data['providers']['compatible']['has_key'])
        self.assertNotEqual(data['providers']['compatible']['connection'], connection)
        with patch.object(ai, 'json_response') as upstream:
            with self.assertRaisesRegex(ai.AIError, 'connection changed'):
                self.assistant.chat({'provider': 'compatible', 'connection': connection,
                                     'messages': [{'role': 'user', 'content': 'Hello'}]})
            upstream.assert_not_called()

    def test_compatible_connection_sends_only_the_requested_chat_and_attachment(self):
        data = self.assistant.configure({'provider': 'compatible', 'model': 'local-model', 'endpoint': ai.LOCAL_ENDPOINT})
        payload = {'provider': 'compatible', 'connection': data['providers']['compatible']['connection'],
                   'messages': [{'role': 'user', 'content': 'Summarize this.'}], 'context': 'A selected PR title'}
        response = {'choices': [{'message': {'content': 'Here is a summary.'}}]}
        with patch.object(ai, 'json_response', return_value=response) as upstream:
            self.assertEqual(self.assistant.chat(payload)['reply'], 'Here is a summary.')
            self.assertEqual(upstream.call_args.args[0], ai.LOCAL_ENDPOINT + '/chat/completions')
            self.assertTrue(upstream.call_args.kwargs['local'])
            messages = upstream.call_args.kwargs['body']['messages']
            self.assertEqual(messages[0]['role'], 'system')
            self.assertIn('A selected PR title', messages[1]['content'])
            self.assertIn('Summarize this.', messages[1]['content'])
            del payload['context']
            self.assistant.chat(payload)
            self.assertEqual(upstream.call_args.kwargs['body']['messages'][1]['content'], 'Summarize this.')

    def test_chat_history_survives_restart_and_rejects_stale_turns(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        request = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                   'messages':[{'role':'user', 'content':'First question'}], 'chat_id':None,
                   'context':'Do not store this attachment'}
        with patch.object(self.assistant, 'complete', return_value='First reply'):
            chat_id = self.assistant.chat(request)['chat_id']
        assistant = ai.Assistant(lambda: Path(self.folder.name), 'GitHub Workdesk')
        chat = assistant.history(chat_id)
        self.assertEqual(assistant.history()['chats'][0]['title'], 'First question')
        self.assertEqual(chat['messages'][0]['content'], 'First question')
        self.assertNotIn(request['context'], json.dumps(chat))
        follow_up = {**request, 'chat_id':chat_id, 'revision':2,
                     'messages':chat['messages'] + [{'role':'user', 'content':'Next question'}]}
        with patch.object(assistant, 'complete', return_value='Next reply') as complete:
            self.assertEqual(assistant.chat(follow_up)['chat_id'], chat_id)
            self.assertEqual(assistant.history(chat_id)['messages'][-1]['content'], 'Next reply')
            with self.assertRaisesRegex(ai.AIError, 'changed in another tab'):
                assistant.chat(follow_up)
            complete.assert_called_once()
        with patch.object(assistant, 'complete', return_value='Separate reply'):
            self.assertNotEqual(assistant.chat(request)['chat_id'], chat_id)
        self.assertEqual(len(assistant.history()['chats']), 2)

    def test_prompt_order_spans_chats_restarts_and_deletions(self):
        def save(text, chat_id=None):
            payload = {'provider':'compatible', 'connection':'test', 'chat_id':chat_id, 'revision':2,
                       'messages':[{'role':'user','content':text}]}
            return self.assistant.save_turn(payload, 'Private answer', [{'quote':'Private quote'}])

        first = save('continue')
        second = save('pass')
        save('Latest', first)
        reopened = ai.Assistant(lambda: Path(self.folder.name), 'Test')
        prompts = reopened.prompt_history({})['prompts']
        self.assertEqual([item['text'] for item in prompts], ['Latest', 'pass', 'continue'])
        self.assertTrue(all(set(item) == {'id','text'} for item in prompts))
        self.assertEqual(reopened.prompt_history({'after':['0']})['prompts'], prompts[::-1])
        reopened.delete_chat({'chat_id':second, 'updated_at':reopened.history(second)['updated_at']})
        self.assertEqual(reopened.prompt_history({})['prompts'], [prompts[0], prompts[2]])
        with reopened.db() as con:
            self.assertFalse(con.execute('SELECT 1 FROM ai_prompt_order WHERE chat_id=?', (second,)).fetchone())

    def test_legacy_prompt_index_preserves_turns_and_pages_without_duplicates(self):
        with self.assistant.db() as con:
            for i in (2, 1):
                messages = [{'role':role, 'content':f'{i}-{j}' if role == 'user' else 'Reply'}
                            for j in range(12) for role in ('user', 'assistant')]
                con.execute('INSERT INTO ai_chats VALUES (?,?,?,?,?,?)',
                            (str(i)*32, 'compatible', 'test', 'Chat', f'2026-01-0{i}', json.dumps(messages)))
        newest = self.assistant.prompt_history({})['prompts']
        older = self.assistant.prompt_history({'before':[str(newest[-1]['id'])]})['prompts']
        self.assertEqual(len(newest), 20)
        self.assertEqual([row['text'] for row in newest + older],
                         [f'{i}-{j}' for i in (2,1) for j in reversed(range(12))])
        self.assertEqual(self.assistant.prompt_history({'after':[str(older[0]['id'])]})['prompts'], newest[::-1])
        for invalid in ({'before':['bad']}, {'after':['-1']}, {'after':['1'], 'before':['1']}, {'id':['1']}):
            with self.assertRaises(ai.AIError):
                self.assistant.prompt_history(invalid)

    def test_delete_chat_only_removes_the_selected_local_conversation(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        payload = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                   'messages':[{'role':'user', 'content':'Same title'}], 'chat_id':None}
        selected = self.assistant.save_turn(payload, 'First reply', [{'quote':'Saved quote'}])
        other = self.assistant.save_turn(payload, 'Other reply')
        saved = self.assistant.history(other)
        updated = self.assistant.history(selected)['updated_at']
        for invalid in ({}, {'chat_id':' '}, {'chat_id':'0' * 32}, {'chat_id':selected}):
            with self.assertRaises(ai.AIError):
                self.assistant.delete_chat(invalid)
        with self.assertRaises(ai.AIError) as stale:
            self.assistant.delete_chat({'chat_id':selected, 'updated_at':'2000-01-01T00:00:00.000Z'})
        self.assertEqual(stale.exception.status, 409)
        self.assertEqual(len(self.assistant.history()['chats']), 2)
        self.assistant.delete_chat({'chat_id':selected, 'updated_at':updated})

        reopened = ai.Assistant(lambda: Path(self.folder.name), 'GitHub Workdesk')
        self.assertEqual([row['id'] for row in reopened.history()['chats']], [other])
        self.assertEqual(reopened.history(other), saved)
        self.assertEqual(reopened.settings()['providers']['compatible'], settings['providers']['compatible'])
        with self.assertRaises(ai.AIError) as missing:
            reopened.history(selected)
        self.assertEqual(missing.exception.status, 404)
        with self.assertRaises(ai.AIError):
            reopened.save_turn({**payload, 'chat_id':selected, 'revision':2}, 'Late reply')

    def test_github_lookup_uses_previous_turn_and_keeps_retrieved_evidence_out_of_history(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        payload = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                   'chat_id':None, 'messages':[{'role':'user', 'content':'Find the issue about crashes and resubmission.'}]}
        with patch.object(self.assistant, 'complete', return_value='Which repository?'):
            chat_id = self.assistant.chat(payload)['chat_id']
        history = self.assistant.history(chat_id)['messages']
        payload.update(chat_id=chat_id, revision=2, messages=[*history, {
            'role':'user', 'content':'https://github.com/example/configs'}])
        plan = {'lookup':'github', 'repo':'example/configs', 'queries':['resub crash']}
        url = 'https://github.com/example/configs/issues/12'
        hits = {'scope':'example/configs', 'status':'matches', 'results':[
            {'url':url, 'body':'The original unabridged evidence'}]}
        with patch.object(self.assistant, 'complete', side_effect=[json.dumps(plan), 'Issue 12 is related.']) as complete, \
             patch.object(ai.chat_lookup, 'github_lookup', return_value=hits) as lookup:
            result = self.assistant.chat(payload, lookup=lookup)
        lookup.assert_called_once_with(plan)
        first, second = complete.call_args_list
        self.assertEqual(first.args[4], ai.chat_messages(payload))
        self.assertIn('original clues', first.kwargs['instructions'])
        self.assertIn('original unabridged evidence', second.args[4][-1]['content'])
        self.assertIn(url, result['reply'])
        self.assertNotIn('original unabridged evidence', json.dumps(self.assistant.history(chat_id)))

    def test_allowing_zulip_still_permits_github_or_no_lookup(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        payload = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                   'chat_id':None, 'search_zulip':True, 'zulip_connection':'test',
                   'messages':[{'role':'user','content':'Find issues in example/project.'}]}
        github = Mock(return_value={'scope':'example/project', 'status':'no matches', 'results':[]})
        zulip = Mock()
        with patch.object(self.assistant, 'complete', side_effect=['{"lookup":"github"}', 'No matches.']):
            result = self.assistant.chat(payload, lookup=github, zulip_lookup=zulip)
        self.assertEqual(result['lookups'], ['github'])
        self.assertEqual(self.assistant.history(result['chat_id'])['messages'][-1]['lookups'], ['github'])
        with patch.object(self.assistant, 'complete', return_value='Direct answer.'):
            direct = self.assistant.chat(payload, lookup=github, zulip_lookup=zulip)
        self.assertEqual(direct['lookups'], [])
        github.assert_called_once()
        zulip.assert_not_called()

    def test_general_chat_with_lookup_available_uses_one_completion(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        payload = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                   'messages':[{'role':'user', 'content':'Write a short meeting invitation.'}]}
        with patch.object(self.assistant, 'complete', return_value='Would you like to meet on Friday?') as complete, \
             patch.object(ai.chat_lookup, 'github_lookup') as lookup:
            result = self.assistant.chat(payload, lookup=lookup)
        self.assertEqual(result['reply'], 'Would you like to meet on Friday?')
        complete.assert_called_once()
        lookup.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec('jwt'), 'optional ChatGPT OAuth dependency')
    def test_oauth_validates_state_and_signature_and_refreshes_rotating_token(self):
        from cryptography.hazmat.primitives.asymmetric import rsa
        import jwt

        url = self.assistant.begin_oauth(8765)
        query = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
        self.assertTrue(url.startswith(ai.ISSUER + '/api/accounts/authorize?'))
        self.assertEqual(query['client_id'], ai.DYNAMIC_CLIENT)
        self.assertEqual(query['redirect_uri'], 'http://127.0.0.1:8765/auth/callback')
        self.assertEqual(query['code_challenge_method'], 'S256')
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        client = 'oaiapp_example'
        now = int(time.time())
        identity = jwt.encode({'iss': ai.ISSUER, 'aud': client, 'sub': 'example', 'iat': now,
                               'exp': now + 120, 'nonce': query['nonce']}, key, algorithm='RS256')
        token = {'token_type': 'Bearer', 'access_token': 'first', 'refresh_token': 'rotate-me',
                 'expires_in': 15, 'scope': ai.SCOPES, 'id_token': identity}
        params = {'state': [query['state']], 'client_id': [client], 'code': ['authorized-code']}
        with patch.object(ai, 'json_response', return_value=token) as requested, patch('jwt.PyJWKClient') as jwks:
            jwks.return_value.get_signing_key_from_jwt.return_value.key = key.public_key()
            self.assertIn('invalid', self.assistant.finish_oauth({**params, 'state': ['wrong']}))
            requested.assert_not_called()
            with self.assertRaisesRegex(ai.AIError, 'could not be verified'):
                self.assistant.identity(identity, client, 'wrong-nonce')
            self.assertEqual(self.assistant.finish_oauth(params), '')
            self.assertEqual(requested.call_args.kwargs['body']['client_id'], client)
            verifier = requested.call_args.kwargs['body']['code_verifier']
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
            self.assertEqual(query['code_challenge'], challenge)
            self.assertIn('invalid', self.assistant.finish_oauth(params))
            requested.assert_called_once()
        self.assertTrue(self.assistant.settings()['chatgpt']['eligible'])
        with patch.object(ai, 'json_response', return_value={**token, 'access_token': 'second',
                          'refresh_token': 'next-refresh', 'expires_in': 3600}) as requested:
            self.assertEqual(self.assistant.plan_token(), 'second')
            self.assertEqual(requested.call_args.kwargs['body']['refresh_token'], 'rotate-me')
            self.assertEqual(self.assistant.plan_token(), 'second')
            requested.assert_called_once()
        self.assistant.disconnect('chatgpt')
        with self.assertRaisesRegex(ai.AIError, 'grant ChatGPT plan access'):
            self.assistant.plan_token()

    def test_interrupted_turn_discards_the_result_and_does_not_save_or_trigger_a_lookup(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        token = {'turn_id':'b'*32}
        payload = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                   **token, 'chat_id':None, 'messages':[{'role':'user','content':'What needs review?'}]}
        started, done = threading.Event(), threading.Event()
        lookup = Mock()

        def reply(*args, **kwargs):
            started.set()
            self.assertTrue(done.wait(5))
            return '{"lookup":"github","personal":"review"}'

        with patch.object(self.assistant, 'complete', side_effect=reply), ThreadPoolExecutor(1) as pool:
            post = pool.submit(self.assistant.chat, payload, lookup=lookup)
            try:
                self.assertTrue(started.wait(5))
                self.assertFalse(self.assistant.interrupt(token, active_only=True)['interrupted'])
                with self.assertRaises(ai.AIError):
                    self.assistant.chat(payload)
                self.assertTrue(self.assistant.interrupt(token)['interrupted'])
            finally:
                done.set()
            self.assertEqual(post.result(timeout=5), {'interrupted':True})
        lookup.assert_not_called()
        self.assertFalse(self.assistant.interrupt(token)['interrupted'])
        self.assertEqual(self.assistant.history()['chats'], [])
        payload.update(turn_id='c'*32, refined=True, messages=[{'role':'user','content':'What needs review? Only docs.'}])
        with patch.object(self.assistant, 'complete', return_value='One item') as model:
            final = self.assistant.chat(payload)
        self.assertIn('combined request', model.call_args.kwargs['instructions'])
        self.assertEqual([m['content'] for m in self.assistant.history(final['chat_id'])['messages']],
                         ['What needs review? Only docs.', 'One item'])

    def test_interrupt_before_work_save_and_late_addition_after_save_claim(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        token = {'turn_id':'a'*32}
        payload = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                   **token, 'chat_id':None, 'messages':[{'role':'user','content':'Log Review CI today'}]}
        action = '{"action":"add_daily_work","day":"today","title":"Review CI"}'
        save = Mock()

        def verify(*args, **kwargs):
            if kwargs['instructions'] != ai.VERIFY_DAILY_WORK:
                return action
            self.assertTrue(self.assistant.interrupt(token)['interrupted'])
            return '{"save":true}'

        with patch.object(self.assistant, 'complete', side_effect=verify):
            self.assertEqual(self.assistant.chat(payload, add_work=save), {'interrupted':True})
        save.assert_not_called()
        self.assertFalse(self.assistant.history()['chats'])

        def commit(title, day):
            self.assertFalse(self.assistant.interrupt(token)['interrupted'])
            return 'Saved'

        with patch.object(self.assistant, 'complete', side_effect=[action, '{"save":true}']):
            self.assertTrue(self.assistant.chat(payload, add_work=commit)['daily_work_saved'])
        self.assertEqual(len(self.assistant.history()['chats']), 1)

    def test_interruption_during_lookup_skips_the_second_model_call(self):
        settings = self.assistant.configure({'provider':'compatible', 'model':'test', 'endpoint':ai.LOCAL_ENDPOINT})
        token = {'turn_id':'e'*32}
        payload = {'provider':'compatible', 'connection':settings['providers']['compatible']['connection'],
                   **token, 'chat_id':None, 'messages':[{'role':'user','content':'Find the issue'}]}

        def lookup(plan):
            self.assistant.interrupt(token)
            return {'results':[]}

        with patch.object(self.assistant, 'complete', return_value='{"lookup":"github"}') as model:
            self.assertEqual(self.assistant.chat(payload, lookup=lookup), {'interrupted':True})
        model.assert_called_once()
        self.assertFalse(self.assistant.active_turns)
        for bad in (None, '', [], 'wrong', 'a'*33):
            with self.assertRaises(ai.AIError):
                self.assistant.interrupt({'turn_id':bad})

    def test_chatgpt_interruption_closes_stream_before_completion(self):
        event = threading.Event()
        stream = io.BytesIO(b'data: {"type":"response.output_text.delta","delta":"Old"}\n\n')
        event.set()
        with patch.object(ai, 'upstream', return_value=stream), self.assertRaises(ai.TurnInterrupted):
            ai.plan_response('private-token', {'store':False}, event)
        self.assertTrue(stream.closed)

    def test_chatgpt_stream_requires_a_completed_event(self):
        delta = b'data: {"type":"response.output_text.delta","delta":"Hello"}\n\n'
        end = b'data: {"type":"response.completed","response":{}}\n\n'
        with patch.object(ai, 'upstream', return_value=io.BytesIO(delta + end)) as upstream:
            self.assertEqual(ai.plan_response('private-token', {'store': False}), 'Hello')
            self.assertEqual(upstream.call_args.kwargs['body'], {'store': False, 'stream': True})
        with patch.object(ai, 'upstream', return_value=io.BytesIO(delta)):
            with self.assertRaisesRegex(ai.AIError, 'did not finish'):
                ai.plan_response('private-token', {'store': False})

    def test_endpoint_validation_disallows_credentials_and_remote_cleartext(self):
        for url in ('http://models.example/v1', 'https://user:pass@models.example/v1',
                    'https://models.example/v1?token=secret', 'ftp://localhost:8080'):
            with self.subTest(url=url), self.assertRaises(ai.AIError):
                ai.compatible_endpoint(url)
