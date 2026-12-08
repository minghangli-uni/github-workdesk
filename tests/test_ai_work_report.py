from datetime import date
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from src.workdesk import ai_work_report, app


class TestWorkReport(unittest.TestCase):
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
