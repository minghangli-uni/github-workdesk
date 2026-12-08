import unittest
from unittest.mock import Mock

from src.workdesk.ai import chat_lookup


class TestGitHubLookup(unittest.TestCase):
    def test_explicit_repository_and_alternative_queries_find_comment_evidence(self):
        url = 'https://github.com/Example/configs/issues/12'
        item = {'html_url':url, 'title':'Intermittent crashes', 'state':'closed',
                'text_matches':[{'object_url':'https://api.github.com/repositories/1/issues/comments/34',
                                 'fragment':'A retry usually works.'}]}

        def search(route, params):
            self.assertEqual(route, '/search/issues')
            query = params['q']
            self.assertIn('repo:example/configs', query)
            self.assertIn('is:public in:title,body,comments', query)
            self.assertIn('is:issue', query)
            hits = [item, {'html_url':'https://github.com/example/other/issues/12'}] if query.startswith('retry') else []
            return {'items':hits}

        client = Mock()
        client.get.side_effect = search
        workspace = Mock(return_value=['org:unrelated'])
        result = chat_lookup.github_lookup(client, {'repo':'Example/configs', 'kind':'issue',
                                                   'queries':['resub.sh', 'retry crash', 'repo:private/repo']}, workspace)
        workspace.assert_not_called()
        self.assertEqual(client.get.call_count, 2)
        self.assertEqual(result['status'], 'matches')
        self.assertEqual([hit['url'] for hit in result['results']], [url])
        self.assertEqual(result['results'][0]['matches'], [{'url':url + '#issuecomment-34',
                                                           'excerpt':'A retry usually works.'}])

    def test_workdesk_scope_and_search_failure(self):
        client = Mock()
        client.get.side_effect = RuntimeError('private request details')
        result = chat_lookup.github_lookup(client, {'queries':['coupling failure']}, lambda: ['org:example'])
        self.assertIn('org:example', client.get.call_args.args[1]['q'])
        self.assertEqual(result, {'scope':'Workdesk focus', 'status':'unavailable or incomplete', 'results':[]})

    def test_numbered_public_pull_request(self):
        client = Mock()
        client.get.return_value = {'html_url':'https://github.com/example/configs/pull/12', 'title':'Update runtime'}
        result = chat_lookup.github_lookup(client, {'repo':'example/configs', 'number':12}, lambda: [])
        client.get.assert_called_once_with('/repos/example/configs/issues/12')
        self.assertIn('https://github.com/example/configs/pull/12', chat_lookup.source_note(result))

    def test_personal_review_search_uses_verified_login_and_distinguishes_mentions(self):
        formal = 'https://github.com/example/configs/pull/12'
        mention = 'https://github.com/example/configs/pull/13'

        def fetch(route, params=None):
            if route == '/user':
                return {'login': 'actual-viewer'}
            self.assertEqual(route, '/search/issues')
            query = params['q']
            self.assertIn('is:public repo:example/configs', query)
            self.assertNotIn('wrong-guess', query)
            if 'user-review-requested:actual-viewer' in query:
                return {'total_count': 1, 'items': [{'html_url': formal}]}
            self.assertIn('mentions:actual-viewer "@actual-viewer"', query)
            return {'total_count': 1, 'items': [{'html_url': mention, 'text_matches': [{
                'object_url': 'https://api.github.com/repositories/123/issues/comments/987',
                'fragment': '@actual-viewer would you take a look?'}]}]}

        client = Mock()
        client.get.side_effect = fetch
        result = chat_lookup.personal_lookup(client, {'personal':'review_and_mentions', 'repo':'Example/configs',
                                                      'username':'wrong-guess', 'queries':['wrong-guess']}, lambda: [])
        self.assertEqual(result['viewer'], 'actual-viewer')
        self.assertEqual(result['checks'], {'direct review requests': {'count': 1, 'status': 'verified'},
                                           'direct mentions': {'count': 1, 'status': 'verified'}})
        by_url = {entry['url']: entry for entry in result['results']}
        self.assertEqual(by_url[formal]['matched_by'], ['direct review requests'])
        self.assertEqual(by_url[mention]['matched_by'], ['direct mentions'])
        self.assertEqual(by_url[mention]['matches'][0]['url'], mention + '#issuecomment-987')
        self.assertIn('@actual-viewer', chat_lookup.source_note(result))

    def test_personal_lookup_with_expired_sign_in_does_not_search_other_users(self):
        client = Mock()
        client.get.side_effect = RuntimeError('credentials expired')
        result = chat_lookup.personal_lookup(client, {'personal':'review', 'username':'wrong-guess'}, lambda: [])
        client.get.assert_called_once_with('/user')
        self.assertEqual(result['status'], 'identity unavailable')
        self.assertEqual(result['results'], [])

    def test_failed_review_search_is_distinct_from_no_mentions(self):
        def fetch(route, params=None):
            if route == '/user':
                return {'login': 'actual-viewer'}
            if 'user-review-requested' in params['q']:
                raise RuntimeError('GitHub search unavailable')
            return {'total_count': 0, 'items': []}

        client = Mock()
        client.get.side_effect = fetch
        result = chat_lookup.personal_lookup(client, {'personal':'review_and_mentions'}, lambda: [])
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['checks']['direct review requests'], {'count': None, 'status': 'unavailable'})
        self.assertEqual(result['checks']['direct mentions'], {'count': 0, 'status': 'verified'})
