import json
import unittest
from unittest.mock import Mock, patch

from src.workdesk.zulip import reader as zulip_reader, search as zulip_search
from src.workdesk.zulip.thread import ThreadLink, user_link


CONNECTION = {'id':'fixture-connection', 'site':'https://team.example.test',
              'email':'reader@example.test', 'key':'fixture-private-key', 'user_id':7, 'name':'Example Reader'}
EXACT = '  The restart files will be ready **tomorrow**.\nSecond line.  '


def message(id_, sender=8, text=EXACT):
    return {'id':id_, 'type':'stream', 'stream_id':33, 'subject':'Model v1.2 / Restarts',
            'display_recipient':'Development', 'sender_full_name':'Example Author', 'sender_id':sender,
            'content':text, 'timestamp':1770222000}


class TestZulipSearch(unittest.TestCase):
    def setUp(self):
        self.reader = Mock()
        self.reader.check_connection.return_value = CONNECTION

    def test_permalinks_use_the_message_id_without_decoding_the_topic(self):
        link = CONNECTION['site'] + '/#narrow/channel/33-Development/topic/Model.20v1.2E2.E2.80.93tests/with/18'
        target = ThreadLink(CONNECTION['site'], 18, channel=33)
        for prompt in (link, f'[{link}]({link})', f'{link}\uff0cplease summarize', link.replace('/with/', '/near/')):
            self.assertEqual(user_link(prompt), target)
        for invalid in (link + '/extra', link + '0' * 20, link.replace('https:', 'http:'),
                        link.replace('team.', 'owner@team.'), link + ' ' + link.replace('/18', '/19')):
            self.assertIsNone(user_link(invalid))
        with patch.object(zulip_reader, 'get_json', return_value={
            'messages': [message(19), message(18, sender=7), message(17), {**message(20), 'subject': 'Unrelated'}],
            'found_oldest': True, 'found_newest': True,
        }) as get:
            report = zulip_search.search(self.reader, CONNECTION['id'], target)
        get.assert_called_once()
        params = get.call_args.args[2]
        self.assertEqual(json.loads(params['narrow']), [{'operator':'with', 'operand':18}])
        self.assertEqual((params['anchor'], params['include_anchor']), (18, 'true'))
        self.assertEqual([row['id'] for row in report['matches']], [17, 18, 19])
        self.assertEqual([row['from_you'] for row in report['matches']], [False, True, False])
        self.assertFalse(report['partial'])
        self.assertNotIn(CONNECTION['key'], json.dumps(report))

    def test_thread_requires_matching_site_anchor_scope_and_unchanged_connection(self):
        with patch.object(zulip_reader, 'fetch_messages') as fetch:
            foreign = ThreadLink('https://other.example.test', 18)
            self.assertFalse(zulip_search.search(self.reader, CONNECTION['id'], foreign)['matches'])
            fetch.assert_not_called()
            link = ThreadLink(CONNECTION['site'], 18, channel=33)
            for rows in ([message(17)], [{**message(18), 'stream_id': 99}],
                         [{**message(18), 'type': 'private', 'display_recipient': [{'id': 8}]}]):
                fetch.return_value = rows, {}
                self.assertFalse(zulip_search.search(self.reader, CONNECTION['id'], link)['matches'])
            fetch.return_value = [message(18)], {'found_newest': True}
            self.reader.check_connection.side_effect = [CONNECTION, zulip_reader.ZulipError('Connection changed.', 409)]
            self.assertFalse(zulip_search.search(self.reader, CONNECTION['id'], link)['matches'])

    def test_thread_includes_latest_replies_within_budget_and_retains_anchor_on_partial_failure(self):
        link = ThreadLink(CONNECTION['site'], 18, channel=33)
        first = ([message(i) for i in range(1, 31)], {'found_oldest': True, 'found_newest': False})
        latest = ([message(50), message(51), {**message(52), 'stream_id': 99}], {})
        with patch.object(zulip_reader, 'fetch_messages', side_effect=[first, latest]):
            result = zulip_search.search(self.reader, CONNECTION['id'], link)
        self.assertTrue(result['partial'])
        ids = [row['id'] for row in result['matches']]
        self.assertEqual(len(ids), zulip_search.MAX_MATCHES)
        self.assertIn(18, ids)
        self.assertEqual(ids[-2:], [50, 51])
        with patch.object(zulip_reader, 'fetch_messages', side_effect=[
                first, zulip_reader.ZulipError('Request timed out.', 504)]):
            result = zulip_search.search(self.reader, CONNECTION['id'], link)
        self.assertIn('timed out', result['detail'])
        self.assertIn(18, [row['id'] for row in result['matches']])

    def test_dm_permalink_does_not_mix_private_conversations(self):
        link = user_link(CONNECTION['site'] + '/#narrow/dm/8,9/near/21')
        target = {**message(21), 'type': 'private', 'display_recipient': [{'id': 9}, {'id': 7}, {'id': 8}]}
        other = {**target, 'id': 22, 'display_recipient': [{'id': 7}, {'id': 8}]}
        page = {'found_oldest': True, 'found_newest': True}
        with patch.object(zulip_reader, 'fetch_messages', return_value=([target, other], page)) as fetch:
            result = zulip_search.search(self.reader, CONNECTION['id'], link)
        fetch.assert_called_once()
        self.assertEqual([row['id'] for row in result['matches']], [21])

    def test_old_dm_links_refresh_only_replies_from_the_same_participants(self):
        for recipients in ((8,), (8, 9)):
            with self.subTest(recipients=recipients):
                ids = ','.join(map(str, recipients))
                link = user_link(f"{CONNECTION['site']}/#narrow/dm/{ids}/near/21")
                people = [{'id': key} for key in (7, *recipients)]
                target = {**message(21), 'type': 'private', 'display_recipient': people}
                first = ([{**target, 'id': key} for key in range(21, 40)], {'found_newest': False})
                latest = ([{**target, 'id': 80, 'display_recipient': people[::-1]},
                           {**target, 'id': 81, 'display_recipient': [*people, {'id': 10}]}], {})
                with patch.object(zulip_reader, 'fetch_messages', side_effect=[first, latest]) as fetch:
                    result = zulip_search.search(self.reader, CONNECTION['id'], link)
                matched = [row['id'] for row in result['matches']]
                self.assertEqual(matched[-1], 80)
                self.assertIn(21, matched)
                self.assertNotIn(81, matched)
                self.assertTrue(result['partial'])
                self.assertEqual(len(matched), zulip_search.MAX_MATCHES)
                self.assertEqual(fetch.call_args.args[1], [{'operator': 'with', 'operand': 21}])
                self.assertNotIn('anchor', fetch.call_args.kwargs)

    def test_oversized_anchor_is_truncated_instead_of_silently_dropping_it(self):
        link = user_link(CONNECTION['site'] + '/#narrow/id/21')
        page = {'found_oldest': True, 'found_newest': True}
        with patch.object(zulip_reader, 'fetch_messages', return_value=(
                [message(21, text='x' * 50000), message(22)], page)):
            report = zulip_search.search(self.reader, CONNECTION['id'], link)
        self.assertTrue(report['partial'])
        self.assertEqual([row['id'] for row in report['matches']], [21, 22])
        self.assertLess(len(json.dumps(report['matches'])), zulip_search.MAX_CONTEXT)

    def test_multilingual_variants_search_without_a_sender_and_deduplicate(self):
        chinese = '\u91cd\u542f\u6587\u4ef6'
        plan = {'queries':[chinese, 'restart files', 'restart checkpoint']}

        def get(_connection, route, params):
            self.assertEqual(route, 'messages')
            narrow = json.loads(params['narrow'])
            self.assertEqual([term['operator'] for term in narrow], ['search'])
            term = narrow[0]['operand']
            rows = [message(14), message(18)] if term == 'restart files' else [message(18)]
            return {'messages':rows, 'found_oldest':True}

        with patch.object(zulip_reader, 'get_json', side_effect=get) as request:
            result = zulip_search.search(self.reader, CONNECTION['id'], plan)
        self.assertEqual(request.call_count, 3)
        self.assertEqual({json.loads(call.args[2]['narrow'])[0]['operand'] for call in request.call_args_list}, set(plan['queries']))
        self.assertEqual([row['id'] for row in result['matches']], [18, 14])
        self.assertEqual(result['matches'][0]['content'], EXACT)
        self.assertEqual(result['matches'][0]['url'],
                         'https://team.example.test/#narrow/channel/33/topic/Model.20v1.2E2.20.2F.20Restarts/near/18')
        self.assertNotIn(CONNECTION['key'], json.dumps(result))
        self.assertNotIn(CONNECTION['email'], json.dumps(result))

    def test_sender_typo_resolves_to_a_verified_id_and_self_uses_connected_account(self):
        directory = [{'user_id':8, 'full_name':'Adele Example', 'email':'other@example.test'},
                     {'user_id':9, 'full_name':'Alan Example'}]
        for sender, expected in [({'name':'Adel'}, 8), ('self', 7),
                                 ({'name':'\u963f\u9edb\u5c14', 'aliases':['Adele']}, 8)]:
            with self.subTest(sender=sender):
                def get(_connection, route, params):
                    if route == 'users':
                        return {'members':directory}
                    self.assertEqual(json.loads(params['narrow'])[0], {'operator':'sender', 'operand':expected})
                    return {'messages':[message(12, expected), message(14, 10)]}

                with patch.object(zulip_reader, 'get_json', side_effect=get) as call:
                    report = zulip_search.search(self.reader, CONNECTION['id'],
                                                 {'sender':sender, 'queries':['restart']})
                self.assertEqual([row['id'] for row in report['matches']], [12])
                self.assertEqual(report['sender']['id'], expected)
                self.assertEqual(call.call_count, 1 if sender == 'self' else 2)

    def test_approximate_topic_terms_keep_the_channel_and_numeric_sender(self):
        directory = {'members': [{'user_id': 8, 'full_name': 'Example Author'}]}
        target = {**message(17, text='Projects underway and deferred work.'), 'subject': 'Longer-term tasks'}

        def get(_connection, route, params):
            if route == 'users':
                return directory
            self.assertEqual(route, 'messages')
            channel, sender, search = json.loads(params['narrow'])
            self.assertEqual(channel, {'operator': 'stream', 'operand': 'Development'})
            self.assertEqual(sender, {'operator': 'sender', 'operand': 8})
            rows = [target, {**target, 'id': 18, 'sender_id': 9}] if search['operand'] == 'long term' else []
            return {'messages': rows, 'found_oldest': True}

        with patch.object(zulip_reader, 'get_json', side_effect=get):
            report = zulip_search.search(self.reader, CONNECTION['id'], {
                'sender': {'name': 'Example Author'}, 'channel': 'Development', 'queries': ['next five years', 'long term'],
            })
        self.assertEqual([item['id'] for item in report['matches']], [17])
        self.assertTrue(report['matches'][0]['url'].endswith('/near/17'))

    def test_latest_search_prefers_the_literal_topic_to_newer_stemmed_matches(self):
        def get(_connection, _route, params):
            self.assertEqual(params['num_before'], 1)
            self.assertEqual(params['include_anchor'], 'true')
            term = json.loads(params['narrow'])[0]['operand']
            rows = [message(17, text='Discussing the reclassification.')] if term == '"reclassification"' else [
                message(18, text='Data Classification service outage.')]
            return {'messages': rows, 'found_oldest': False}

        with patch.object(zulip_reader, 'get_json', side_effect=get) as get:
            report = zulip_search.search(self.reader, CONNECTION['id'],
                                         {'queries': ['reclassification', 'data classification'], 'limit': 1})
        get.assert_called_once()
        self.assertEqual([item['id'] for item in report['matches']], [17])
        self.assertEqual(report['requested_limit'], 1)
        self.assertFalse(report['partial'])

    def test_latest_search_checks_several_candidates_when_literal_search_is_empty(self):
        with patch.object(zulip_reader, 'get_json', side_effect=[
            {'messages': [], 'found_oldest': True},
            {'messages': [message(17), message(18)], 'found_oldest': False},
        ]) as get:
            report = zulip_search.search(self.reader, CONNECTION['id'], {'queries': ['restart'], 'limit': 1})
        self.assertEqual([json.loads(call.args[2]['narrow'])[0]['operand'] for call in get.call_args_list],
                         ['"restart"', 'restart'])
        self.assertEqual([call.args[2]['num_before'] for call in get.call_args_list], [1, 6])
        self.assertEqual([item['id'] for item in report['matches']], [18, 17])
        self.assertTrue(report['partial'])
        self.assertEqual(report['requested_limit'], 1)

        answer, sources = zulip_search.answer_and_sources(json.dumps({
            'answer': 'No relevant results.', 'relevant': False, 'source_ids': [18], 'quote_ids': [17],
        }), report)
        self.assertEqual(answer, 'No relevant results.')
        self.assertEqual(sources, [])

    def test_timed_out_search_retries_with_one_result_and_reports_coverage(self):
        timeout = zulip_reader.ZulipError(zulip_reader.TIMEOUT_MESSAGE, 504)
        with patch.object(zulip_reader, 'get_json', side_effect=[timeout, {'messages': [message(18)]}]) as get:
            report = zulip_search.search(self.reader, CONNECTION['id'], {'queries': ['restart'], 'channel': 'Development'})
        self.assertEqual([call.args[2]['num_before'] for call in get.call_args_list], [24, 1])
        first, second = [call.args[2] for call in get.call_args_list]
        self.assertEqual(first['narrow'], second['narrow'])
        self.assertEqual([item['id'] for item in report['matches']], [18])
        self.assertTrue(report['partial'])
        self.assertIn('timed out', report['detail'])

        with patch.object(zulip_reader, 'get_json', side_effect=timeout) as get:
            report = zulip_search.search(self.reader, CONNECTION['id'], {'queries': ['restart'], 'limit': 1})
        self.assertEqual(get.call_count, 1)
        self.assertEqual(report['status'], 'incomplete search')
        self.assertEqual(report['detail'], zulip_reader.TIMEOUT_MESSAGE)

    def test_an_ambiguous_or_unrelated_name_does_not_broaden_the_search(self):
        directory = [{'user_id':8, 'full_name':'Adele Example'}, {'user_id':9, 'full_name':'Adele Sample'}]
        with patch.object(zulip_reader, 'get_json', return_value={'members':directory}) as upstream:
            for name, status in [('Adele', 'ambiguous sender'), ('Purple Slipper', 'sender not found')]:
                report = zulip_search.search(self.reader, CONNECTION['id'], {'sender':{'name':name}, 'queries':['restart']})
                self.assertEqual(report['status'], status)
                self.assertEqual(report['matches'], [])
            self.assertEqual([call.args[1] for call in upstream.call_args_list], ['users', 'users'])

    def test_interpretation_gets_nearby_messages_and_quotes_are_original(self):
        with patch.object(zulip_reader, 'get_json', side_effect=[
            {'messages':[message(18)]},
            {'messages':[message(17, 9, 'When can I start?'), message(18), message(19, 9, 'Thanks.')]},
        ]) as call:
            report = zulip_search.search(self.reader, CONNECTION['id'], {'queries':['restart'], 'mode':'explain'})
        self.assertEqual(json.loads(call.call_args.args[2]['narrow']), [{'operator':'with', 'operand':18}])
        self.assertEqual(report['context_for'], 18)
        self.assertEqual([row['id'] for row in report['context']], [17, 19])
        answer, sources = zulip_search.answer_and_sources(
            json.dumps({'answer':'An explanation', 'source_ids':[17, 18, 900], 'quote_ids':[18, 999]}), report)
        self.assertEqual(answer, 'An explanation')
        self.assertEqual([item['id'] for item in sources], [18, 17])
        self.assertEqual(sources[0]['quote'], EXACT)
        self.assertNotIn('quote', sources[1])

    def test_inline_citations_use_the_exact_messages_from_the_lookup(self):
        first = zulip_reader.message_for_display(message(17), CONNECTION)
        second = zulip_reader.message_for_display({**message(18), 'subject':'Another topic'}, CONNECTION)
        report = {'matches':[first], 'context':[second]}
        answer, sources = zulip_search.answer_and_sources(json.dumps({
            'answer':'- First point. [[zulip:17]]\n- Second point. [[zulip:18]][[zulip:999]]',
            'source_ids':[17, 999],
        }), report)
        self.assertEqual(answer, f'- First point. [Zulip message](<{first["url"]}>)\n'
                                 f'- Second point. [Zulip message](<{second["url"]}>)')
        self.assertEqual([item['id'] for item in sources], [17, 18])

    def test_structured_points_receive_only_their_verified_message_links(self):
        first = zulip_reader.message_for_display(message(17), CONNECTION)
        second = zulip_reader.message_for_display({**message(18), 'subject': 'Follow-up'}, CONNECTION)
        report = {'matches': [first, second]}
        answer, sources = zulip_search.answer_and_sources(json.dumps({
            'answer': 'Summary',
            'points': [{'text': 'First point.', 'source_ids': [17, 999, 17]},
                       {'text': 'Second point.', 'source_ids': [18]},
                       {'text': 'An unsourced suggestion.', 'source_ids': [999]}],
        }), report)
        self.assertEqual(answer.split('\n\n'), [
            'Summary', '- First point.', f'  [Zulip message](<{first["url"]}>)',
            '- Second point.', f'  [Zulip message](<{second["url"]}>)', '- An unsourced suggestion.',
        ])
        self.assertEqual([item['id'] for item in sources], [17, 18])

    def test_disconnected_or_blank_search_has_no_upstream_reads(self):
        self.reader.check_connection.side_effect = zulip_reader.ZulipError('Connection changed.', 409)
        with patch.object(zulip_reader, 'get_json') as upstream:
            self.assertEqual(zulip_search.search(self.reader, CONNECTION['id'], {})['status'], 'invalid search')
            result = zulip_search.search(self.reader, CONNECTION['id'], {'queries':['restart']})
            self.assertEqual(result['status'], 'unavailable')
            upstream.assert_not_called()
