import unittest
from unittest.mock import Mock

from src.workdesk import chat_lookup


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
