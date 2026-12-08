import unittest
from unittest.mock import Mock

from src.workdesk.workspace import work_item_links as links


class TestWorkItemLinks(unittest.TestCase):
    def test_search_handles_resolution_alias_and_typo(self):
        client = Mock()
        issue = {'title': 'Performance optimisation of panan4km',
                 'body': 'Performance of the Pan-Antarctic 4 km configuration.',
                 'html_url': 'https://github.com/example/experiment/issues/7'}

        def get(route, params):
            self.assertEqual(route, '/search/issues')
            query = params['q']
            self.assertIn('org:example', query)
            return {'items': [issue] if '"4 km"' in query and 'is:issue' in query else []}

        client.get.side_effect = get
        self.assertEqual(links.find('optimise Pan Antartica 4K configuration', client, ['example']), issue['html_url'])

    def test_search_does_not_guess_between_two_comparable_matches(self):
        client = Mock()
        candidates = [
            {'title': 'Archive ocean reanalysis outputs', 'html_url': f'https://github.com/example/reanalysis/{kind}/9'}
            for kind in ('issues', 'pull')
        ]
        client.get.side_effect = [
            {'items':[candidates[0]]}, {'items':[candidates[1]]},
            {'items':[candidates[0]]}, {'items':[candidates[1]]},
        ]
        self.assertEqual(links.find('Archive ocean reanalysis outputs', client), '')

    def test_explicit_link_is_verified_without_keyword_search(self):
        client = Mock()
        url = 'https://github.com/example/reanalysis/pull/9'
        client.get.return_value = {'html_url':url}
        self.assertEqual(links.find('Check ' + url, client), url)
        client.get.assert_called_once_with('/repos/example/reanalysis/issues/9')
