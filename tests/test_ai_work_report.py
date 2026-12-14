from datetime import date
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from src.workdesk.ai import work_report as ai_work_report
from src.workdesk import app


class TestWorkReport(unittest.TestCase):
    def test_report_finds_cross_project_discussions_and_separates_mentions_from_personal_actions(self):
        def thread(repo, number, title, created='2026-12-02T00:00:00Z'):
            return {'repository': {'nameWithOwner': repo, 'visibility': 'PUBLIC'},
                    'url': f'https://github.com/{repo}/issues/{number}', 'title': title,
                    'author': {'login': 'someone-else'}, 'createdAt': created}

        integration = thread('example-org/plotter', 1, 'Integrate parser-lib')
        installation = thread('example-org/environment', 2, 'Install plotter in runtime', '2025-01-01T00:00:00Z')
        url = installation['url']
        comment = {'author': {'login': 'Example-User'}, 'createdAt': '2026-11-12T13:10:00Z',
                   'url': url + '#issuecomment-2', 'bodyText': 'Tracked down a runtime path problem.'}
        installation['comments'] = {'nodes': [
            comment, {**comment, 'author': {'login': 'someone-else'}},
            {**comment, 'createdAt': '2026-12-14T13:01:00Z'}, {**comment, 'url': 'https://example.org/'}]}
        private = thread('example-org/other', 3, 'Private')
        private['repository']['visibility'] = 'PRIVATE'
        old = thread('example-org/old', 4, 'Outside the window', '2026-01-01T00:00:00Z')
        unrelated = thread('example-org/plotter', 5, 'Routine cleanup')
        plan = {'scope': {'organizations': ['example-org']}, 'start': '2026-11-13', 'end': '2026-12-14',
                'topics': ['parser-lib', 'plotter runtime']}
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'WORKDESK_DATA_DIR': folder}), \
                patch.object(app, 'github_token', return_value='fixture'), patch.object(app, 'GitHubClient') as client:
            app.init_db()
            with app.db_conn() as con:
                con.executemany('INSERT OR REPLACE INTO settings VALUES (?,?)',
                                [('last_synced_user', json.dumps('example-user')),
                                 ('workspace_timezone', json.dumps('Australia/Melbourne'))])
            github = client.return_value
            github.get.side_effect = lambda path, *args: ({'login': 'example-user'} if path == '/user'
                                                          else {'items': [], 'total_count': 0})
            github.graphql.return_value = {'data': {
                'q0': {'nodes': [unrelated, integration, private, old, thread('other-org/plotter', 6, 'Out of scope')]},
                'q1': {'nodes': [installation, integration], 'issueCount': 25}}}
            report = app.build_ai_work_report(plan)
            query = github.graphql.call_args.args[0]
            self.assertIn('is:public involves:example-user', query)
            self.assertIn('parser-lib org:example-org', query)
            self.assertIn('plotter runtime org:example-org', query)
            sample = report['discussions']
            self.assertIn('Partial', sample['status'])
            context, personal, other = sample['records']
            self.assertEqual(context['url'], integration['url'])
            self.assertTrue(context['context_only'])
            self.assertEqual(context['personal_actions'], [])
            self.assertFalse(personal['context_only'])
            self.assertEqual(personal['personal_actions'], [
                {'type': 'commented', 'url': comment['url'], 'date': '2026-11-13', 'excerpt': comment['bodyText']}])
            self.assertEqual(other['url'], unrelated['url'])
            github.graphql.side_effect = OSError('offline')
            unavailable = app.build_ai_work_report(plan)
            self.assertIn('unavailable', unavailable['discussions']['status'])
            self.assertEqual(unavailable['start'], plan['start'])
            github.graphql.reset_mock()
            self.assertIn('Invalid', app.build_ai_work_report({**plan, 'topics': ['repo:other/project']})['status'])
            github.get.side_effect = None
            github.get.return_value = {'login': 'different-account'}
            self.assertEqual(app.build_ai_work_report(plan)['discussions']['records'], [])
            github.graphql.assert_not_called()

    def test_requested_topic_outranks_recent_merged_work_in_saved_activity(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'WORKDESK_DATA_DIR': folder}):
            app.init_db()
            with app.db_conn() as con:
                repo = 'example-org/plotter'
                for number, title, state in [(1, 'Use parser-lib', 'open'), (2, 'Maintenance', 'merged')]:
                    url = f'https://github.com/{repo}/pull/{number}'
                    item = {'repo': repo, 'url': url, 'title': title, 'kind': 'pr', 'state': state,
                            'evidence': [{'type': 'author', 'date': f'2026-12-0{number}T12:00:00Z', 'url': url}]}
                    con.execute('INSERT INTO contributions (username,id,repo,kind,data) VALUES (?,?,?,?,?)',
                                ('example-user', str(number), repo, 'pr', json.dumps(item)))
                plan = {'scope': 'all', 'period': 'last_14_days', 'topics': ['parser lib']}
                report = ai_work_report.build(con, {'github_username': 'example-user'}, plan,
                                              lambda _, repos: set(repos), lambda *_: ([], 'ok'), date(2026, 12, 14))
            self.assertEqual(report['start'], '2026-12-01')
            self.assertEqual(report['end'], '2026-12-14')
            self.assertEqual(report['projects'][0]['records'][0]['title'], 'Use parser-lib')

    def test_annual_report_scope_uses_dates_authorship_and_named_cross_org_projects(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'WORKDESK_DATA_DIR': folder}):
            app.init_db()
            with app.db_conn() as con:
                con.execute("INSERT INTO settings VALUES ('last_synced_user',?)", (json.dumps('example-user'),))
                for repo, number, day in [('example-org/experiment-generator', 1, '2026-04-29'),
                                          ('example-org/esmf-trace', 2, '2026-10-06'),
                                          ('payu-org/payu', 3, '2026-02-15'),
                                          ('another-org/secret-project', 4, '2026-02-15'),
                                          ('example-org/archived-project', 5, '2025-02-15')]:
                    url = f'https://github.com/{repo}/pull/{number}'
                    item = {'repo':repo, 'url':url, 'title':'Tracked PR', 'kind':'pr', 'evidence':[
                        {'id':'review', 'type':'review', 'roles':['reviewer'], 'date':day + 'T00:00:00Z',
                         'url':url + '#pullrequestreview-1', 'title':'Requested changes'}]}
                    con.execute('INSERT INTO contributions (username,id,repo,kind,data,notes) VALUES (?,?,?,?,?,?)',
                                ('example-user', str(number), repo, 'pr', json.dumps(item), 'private annotation'))
                issue = app.normalize_gh({'number':7, 'title':'Document test inputs',
                    'html_url':'https://github.com/example-org/esmf-trace/issues/7',
                    'created_at':'2026-01-02T00:00:00Z'}, 'author')
                app.merge_gh_task(con, issue, 'author', app.utcnow())
                plan = {'period':'year_to_date', 'scope':{'organizations':['example-org'],
                         'projects':['PyU', 'Experience Generator', 'ESM Trace']}}
                report = ai_work_report.build(con, app.get_settings(con), plan, lambda _, repos: set(repos),
                    lambda *_: ([{'repo':issue['repo'], 'title':issue['title'], 'url':issue['url'],
                                'created_at':issue['created_at']}], 'verified'), date(2026, 12, 8))
            projects = {group['repository']:group for group in report['projects']}
            self.assertEqual(set(projects), {'example-org/experiment-generator', 'example-org/esmf-trace', 'payu-org/payu'})
            self.assertEqual(projects['example-org/esmf-trace']['activity_counts'], {'opened issue':1, 'submitted review':1})
            self.assertEqual(projects['payu-org/payu']['records'][0]['link'], 'https://github.com/payu-org/payu/pull/3')
            self.assertNotIn('private annotation', json.dumps(report))

    def test_scope_and_period_require_structured_inputs(self):
        self.assertIsNone(ai_work_report.repo_scope({}, {'example-org/project'}))
        self.assertEqual(ai_work_report.report_range({'period':'previous_year'}, date(2026, 12, 8)),
                         (date(2025, 1, 1), date(2025, 12, 31)))
        repos = {'first-org/project', 'second-org/project'}
        self.assertEqual(ai_work_report.repo_scope({'projects':['project']}, repos),
                         (set(), set(), ['project']))
        self.assertEqual(ai_work_report.repo_scope({'organizations':['first-org'], 'projects':['project']}, repos),
                         ({'first-org'}, {'first-org/project'}, []))

    def test_spoken_project_names_match_only_when_the_name_is_distinctive(self):
        repos = {'example-org/example-om3', 'example-org/example-om3-configs', 'example-org/example-om4-configs'}
        self.assertEqual(ai_work_report.repo_scope({'projects':['Example OM Three Configs']}, repos),
                         (set(), {'example-org/example-om3-configs'}, []))
        self.assertEqual(ai_work_report.repo_scope({'projects':['Example Own Three Configs']}, repos),
                         (set(), {'example-org/example-om3-configs'}, []))
        self.assertEqual(ai_work_report.repo_scope({'projects':['Example Entry', 'Purple Teacup']}, repos),
                         (set(), set(), ['Example Entry', 'Purple Teacup']))
        self.assertEqual(ai_work_report.repo_scope({'projects':['Example OM Five Configs']},
                                                  {'example-org/example-om3-configs'}),
                         (set(), set(), ['Example OM Five Configs']))

    def test_unresolved_name_gets_public_focus_candidates_without_expanding_report(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'WORKDESK_DATA_DIR': folder}):
            app.init_db()
            with app.db_conn() as con:
                repos = {'example-org/example-om3', 'example-org/example-om3-configs',
                         'example-org/example-om3-private', 'unrelated-org/example-om3'}
                for repo in repos:
                    url = f'https://github.com/{repo}/pull/1'
                    item = {'repo':repo, 'url':url, 'title':'Add configuration tests', 'kind':'pr', 'evidence':[
                        {'type':'author', 'roles':['author'], 'date':'2026-04-29T00:00:00Z', 'url':url}]}
                    con.execute('INSERT INTO contributions (username,id,repo,kind,data) VALUES (?,?,?,?,?)',
                                ('example-user', repo, repo, 'pr', json.dumps(item)))
                settings = {'github_username':'example-user', 'focus_orgs':['example-org']}
                plan = {'period':'year_to_date', 'scope':{'projects':['Example Entry']}}
                visible = lambda _, candidates: {repo for repo in candidates if not repo.endswith('-private')}
                report = ai_work_report.build(con, settings, plan, visible,
                    lambda *_: self.fail('An unresolved project cannot trigger a broader issue search.'), date(2026, 12, 8))
            self.assertEqual(report['unmatched_project_names'], ['Example Entry'])
            self.assertEqual(report['projects'], [])
            self.assertEqual(report['project_catalog'], {
                'repositories':['example-org/example-om3', 'example-org/example-om3-configs'],
                'repository_families':[['example-org/example-om3', 'example-org/example-om3-configs']],
            })

    def test_report_never_broadens_scope_or_includes_unverified_repositories_or_old_account_tasks(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'WORKDESK_DATA_DIR': folder}):
            app.init_db()
            with app.db_conn() as con:
                con.execute("INSERT INTO settings VALUES ('last_synced_user',?)", (json.dumps('current-user'),))
                old_task = app.normalize_gh({'number':1, 'title':'Previous account data',
                    'html_url':'https://github.com/public-org/project/issues/1',
                    'created_at':'2026-01-02T00:00:00Z'}, 'author')
                app.merge_gh_task(con, old_task, 'author', app.utcnow())
                for repo, title in [('public-org/project', 'Public record'), ('private-org/internal', 'Private record')]:
                    url = 'https://github.com/' + repo + '/pull/5'
                    item = {'repo':repo, 'url':url, 'title':title, 'kind':'pr', 'state':'merged', 'status':'Merged',
                            'evidence':[{'type':'commit', 'roles':['coauthor'], 'date':'2026-03-05T00:00:00Z',
                                         'url':'https://github.com/' + repo + '/commit/abc', 'title':'Update tests'}]}
                    con.execute('INSERT INTO contributions (username,id,repo,kind,data) VALUES (?,?,?,?,?)',
                                ('current-user', repo, repo, 'pr', json.dumps(item)))
                private = lambda account, repos: set(repos) & {'public-org/project'}
                issues = lambda *_: ([], 'verified')
                settings = app.get_settings(con)
                report = ai_work_report.build(con, settings, {'period':'year_to_date','scope':'all'},
                                             private, issues, date(2026, 12, 8))
                unknown = ai_work_report.build(con, settings, {'period':'year_to_date',
                    'scope':{'organizations':['missing-org']}}, private, issues, date(2026, 12, 8))
            self.assertEqual(unknown['projects'], [])
            self.assertNotIn('Previous account data', json.dumps(report))
            self.assertNotIn('Private record', json.dumps(report))
            self.assertEqual(report['projects'][0]['records'][0]['saved_state'], 'merged')
            self.assertEqual(report['projects'][0]['records'][0]['saved_status'], 'Merged')
