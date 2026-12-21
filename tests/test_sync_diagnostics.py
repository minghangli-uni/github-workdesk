import json
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from email.message import Message
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from src.workdesk import app
from src.workdesk.github import contributions as c
from src.workdesk.github import rate_limit as github_rate
from src.workdesk.github import sync_diagnostics as d
from test_contributions import Client, PROFILE

EMAIL_NOTE='Verified email lookup unavailable; co-author matching uses public, noreply and configured emails.'
REPO_NOTE='Open-PR scans limited to 30 repositories. Extra repositories in Settings take priority.'
TIMEOUT='Review evidence for example/shared#42: The read operation timed out'


class TestDiagnosticMigration(unittest.TestCase):
    def setUp(self):
        self.con=sqlite3.connect(':memory:')
        self.con.row_factory=sqlite3.Row
        self.addCleanup(self.con.close)
        self.con.executescript('''CREATE TABLE sync_runs(id INTEGER PRIMARY KEY,status TEXT,errors TEXT);
            CREATE TABLE contribution_sync(username TEXT PRIMARY KEY,checked_at TEXT,errors TEXT,requests INTEGER,repositories INTEGER);''')

    def row(self,identifier,status,messages):
        self.con.execute('INSERT INTO sync_runs VALUES (?,?,?)',(identifier,status,json.dumps(messages)))

    def test_coverage_only_history_becomes_limited_without_losing_messages(self):
        self.row(1,'partial',['Contributions: '+EMAIL_NOTE,'Contributions: '+REPO_NOTE])
        d.migrate(self.con,'sync_runs')
        result=dict(self.con.execute('SELECT * FROM sync_runs').fetchone())
        self.assertEqual(result['status'],'limited')
        self.assertEqual(json.loads(result['errors']),[])
        self.assertEqual(json.loads(result['warnings']),[EMAIL_NOTE,REPO_NOTE])
        d.migrate(self.con,'sync_runs')
        self.assertEqual(dict(self.con.execute('SELECT * FROM sync_runs').fetchone()),result)

    def test_mixed_history_preserves_timeout_unknown_errors_and_failed_status(self):
        self.row(1,'partial',['Contributions: '+EMAIL_NOTE,'Contributions: '+TIMEOUT,'Unexpected failure'])
        self.row(2,'failed',['Contributions: '+EMAIL_NOTE])
        d.migrate(self.con,'sync_runs')
        result=dict(self.con.execute('SELECT * FROM sync_runs WHERE id=1').fetchone())
        self.assertEqual(result['status'],'partial')
        self.assertEqual(json.loads(result['errors']),['Contributions: '+TIMEOUT,'Unexpected failure'])
        self.assertEqual(json.loads(result['warnings']),[EMAIL_NOTE])
        self.assertEqual(self.con.execute('SELECT status FROM sync_runs WHERE id=2').fetchone()[0],'failed')

    def test_core_search_problems_are_not_reclassified_as_contribution_notes(self):
        self.row(1,'partial',[REPO_NOTE,'Search incomplete: role review','Contributions: GitHub rate-limited contribution discovery.'])
        d.migrate(self.con,'sync_runs')
        result=self.con.execute('SELECT * FROM sync_runs').fetchone()
        self.assertEqual(len(json.loads(result['errors'])),3)
        self.assertEqual(json.loads(result['warnings']),[])

    def test_contribution_migration_preserves_request_counts_and_all_reasons(self):
        self.con.execute('INSERT INTO contribution_sync VALUES (?,?,?,?,?)',('sample-user','2026-11-11T00:00:00Z',json.dumps([EMAIL_NOTE,REPO_NOTE,TIMEOUT]),362,79))
        d.migrate(self.con,'contribution_sync')
        result=self.con.execute('SELECT * FROM contribution_sync').fetchone()
        self.assertEqual(json.loads(result['errors']),[TIMEOUT])
        self.assertEqual(json.loads(result['warnings']),[EMAIL_NOTE,REPO_NOTE])
        self.assertEqual(result['requests'],362)
        self.assertEqual(result['repositories'],79)

    def test_all_known_limits_but_not_generic_exception_text_are_notes(self):
        notes=[EMAIL_NOTE,REPO_NOTE,'PR association checks limited to 100 commits this sync.',
               'Contribution scan limited to 200 PRs.', 'Contribution scan reached its request limit; saved results are retained.',
               'Incomplete contribution list: /fixture.', 'PR example/shared#1 exceeds GitHub’s 250-commit PR limit; available evidence saved.',
               'Repository discovery was limited to 100 recently pushed repositories.',
               'Co-author search was limited to 15 email identities.',
               'GitHub returned incomplete contribution search results.',
               'A contribution search exceeded GitHub’s 1,000-result limit.']
        self.assertTrue(all(d.legacy_coverage_note(note) for note in notes))
        self.assertFalse(d.legacy_coverage_note(TIMEOUT))
        self.assertFalse(d.legacy_coverage_note('Unexpected value: Open-PR scans limited to 30'))


class TestSyncOutcomes(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup)
        env=patch.dict(os.environ,{'WORKDESK_DATA_DIR':directory.name});env.start();self.addCleanup(env.stop)
        app.init_db()
        self.client=Client()
        self.client.search=lambda query:([],True)
        with app.db_conn() as con:self.settings=app.get_settings(con)

    def scan(self):
        return c.Scanner(app.db_conn,self.client,PROFILE,self.settings,'2026-01-01').run()

    def saved_pr(self, number=24):
        raw = {'number':number, 'title':'Tracked PR', 'state':'open', 'draft':False, 'pull_request':{},
               'html_url':f'https://github.com/example/project/pull/{number}'}
        task = app.normalize_gh(raw, 'author')
        with app.db_conn() as con:
            app.merge_gh_task(con, task, 'author', app.utcnow())
        app.update_task(task['id'], {'notes':'Keep me', 'priority':1})
        return raw, task['id']

    @patch.object(c, 'sync', return_value={'errors':[], 'warnings':[]})
    def test_missing_pr_is_verified_once_and_recovers_immediately_when_search_finds_it(self, _scan):
        raw, task_id = self.saved_pr()
        client = Mock()
        client.get.side_effect = [PROFILE, app.GitHubAPIError(404, 'Not Found'), PROFILE]
        client.search.return_value = ([], True)
        first = app.sync_github(client)
        self.assertEqual(first['status'], 'limited')
        self.assertEqual(len(first['warnings']), 1)
        self.assertIn('example/project#24', first['warnings'][0])
        self.assertIn('404', first['warnings'][0])
        self.assertEqual(app.sync_github(client)['errors'], [])
        self.assertEqual(client.get.call_count, 3)
        client.graphql.assert_not_called()
        snapshot = app.dashboard({})
        self.assertTrue(snapshot['pr_readiness'][task_id]['recheck_at'])
        task = snapshot['tasks'][0]
        self.assertEqual((task['github_state'], task['priority'], task['notes']), ('open', 1, 'Keep me'))
        client.search.side_effect = lambda q: ([raw] if q == 'is:pr author:sample-user is:open' else [], True)
        client.get.side_effect = [PROFILE, {'requested_reviewers':[]}]
        client.graphql.return_value = {'data':{'pr0':{'pullRequest':{'state':'OPEN'}}}}
        self.assertEqual(app.sync_github(client)['status'], 'success')
        current = app.dashboard({})['pr_readiness'][task_id]
        self.assertFalse(current['unavailable'])
        self.assertIsNone(current['recheck_at'])

    @patch.object(c, 'sync', return_value={'errors':[], 'warnings':[]})
    def test_missing_pr_recheck_requires_direct_confirmation_before_marking_merged(self, _scan):
        _, task_id = self.saved_pr()
        client = Mock()
        client.search.return_value = ([], True)
        detail = {'number':24, 'user':PROFILE, 'state':'closed', 'merged_at':'2026-01-03T10:00:00Z'}
        client.get.side_effect = [PROFILE, app.GitHubAPIError(410, 'Gone'), PROFILE, detail]
        self.assertEqual(app.sync_github(client)['status'], 'limited')
        with app.db_conn() as con:
            con.execute("UPDATE pr_readiness SET recheck_at='2000-01-01T00:00:00Z' WHERE task_id=?", (task_id,))
        self.assertEqual(app.sync_github(client)['changed'], 1)
        task = app.dashboard({})['tasks'][0]
        self.assertEqual((task['github_state'], task['notes']), ('merged', 'Keep me'))

    @patch.object(c, 'sync', return_value={'errors':[], 'warnings':[]})
    def test_missing_pr_does_not_mask_failures_or_trust_an_incomplete_search(self, _scan):
        _, task_id = self.saved_pr()
        client = Mock()
        client.search.return_value = ([], True)
        client.get.side_effect = [PROFILE, app.GitHubAPIError(403, 'Forbidden')]
        result = app.sync_github(client)
        self.assertEqual(result['status'], 'partial')
        self.assertIn('Forbidden', result['errors'][0])
        self.assertIsNone(app.dashboard({})['pr_readiness'][task_id]['recheck_at'])
        client.search.side_effect = lambda q: ([], q != 'is:pr author:sample-user is:open')
        client.get.side_effect = [PROFILE, app.GitHubAPIError(404, 'Not Found')]
        client.graphql.return_value = {'data':{'pr0':None}, 'errors':[{'path':['pr0'], 'type':'NOT_FOUND'}]}
        result = app.sync_github(client)
        self.assertEqual(result['status'], 'partial')
        self.assertTrue(any('example/project#24' in e and 'NOT_FOUND' in e for e in result['errors']))
        self.assertIsNone(app.dashboard({})['pr_readiness'][task_id]['recheck_at'])

    def test_failed_review_timeline_keeps_previous_dates(self):
        _, task_id = self.saved_pr()
        previous = json.dumps([{'name':'reviewer', 'timestamp':'2026-01-03T01:02:03Z'}])
        with app.db_conn() as con:
            con.execute('INSERT INTO daily_review_requests VALUES (?,?,?)', (PROFILE['login'], task_id, previous))
        client = Mock()
        client.get.side_effect = [{'requested_reviewers':[{'id':1, 'login':'reviewer'}]}, TimeoutError('Timeout')]
        errors, _ = app.sync_daily_review_requests(client, PROFILE['login'], app.dashboard({})['tasks'])
        self.assertIn('example/project#24', errors[0])
        with app.db_conn() as con:
            self.assertEqual(con.execute('SELECT requests FROM daily_review_requests').fetchone()[0], previous)

    @patch.object(c, 'sync', return_value={'errors':[], 'warnings':[]})
    def test_many_missing_prs_are_checked_in_bounded_rotating_groups(self, _scan):
        for number in range(1, 11):
            self.saved_pr(number)
        client = Mock()
        client.search.return_value = ([], True)
        missing = app.GitHubAPIError(404, 'Not Found')
        client.get.side_effect = [PROFILE] + [missing] * 8 + [PROFILE] + [missing] * 2
        first = app.sync_github(client)
        self.assertEqual(client.get.call_count, 9)
        self.assertTrue(any('2 saved PRs deferred' in note for note in first['warnings']))
        self.assertEqual(app.sync_github(client)['status'], 'limited')
        self.assertEqual(client.get.call_count, 12)
        self.assertEqual(len(app.dashboard({})['pr_readiness']), 10)
        client.graphql.assert_not_called()

    def test_missing_optional_email_access_is_a_note_but_timeout_is_a_failure(self):
        get=self.client.get
        def missing(route,params=None):
            if route=='/user/emails':raise app.GitHubAPIError(404,'Not Found')
            return get(route,params)
        self.client.get=missing
        report=self.scan()
        self.assertFalse(report['errors'])
        self.assertIn('Optional email access',report['warnings'][0])
        def timeout(route,params=None):
            if route=='/user/emails':raise TimeoutError('The read operation timed out')
            return get(route,params)
        self.client.get=timeout
        report=self.scan()
        self.assertIn('timed out',report['errors'][0])
        self.assertFalse(any('Optional email' in message for message in report['warnings']))

    def test_invalid_authentication_and_rate_limit_are_real_failures(self):
        for exception in (app.GitHubAPIError(401,'Bad credentials'),RuntimeError('GitHub API rate limit exceeded')):
            with self.subTest(error=str(exception)):
                self.client.get=Mock(side_effect=exception)
                report=self.scan()
                self.assertTrue(report['errors'])
                self.assertFalse(report['warnings'])
        self.assertEqual(self.client.get.call_count,1)

    def test_secondary_rate_limit_pauses_sync_and_notification_checks_before_more_requests(self):
        client = app.GitHubClient('fixture-token')
        task = app.normalize_gh({'number': 123, 'title': 'Pending review', 'state': 'open', 'pull_request': {},
                                 'html_url': 'https://github.com/example/repo/pull/123'}, 'review')
        with app.db_conn() as con:
            app.merge_gh_task(con, task, 'review', app.utcnow())
        headers = Message()
        headers['Retry-After'] = '90'
        denied = HTTPError('https://api.github.com/search/issues', 403, 'Forbidden', headers,
                           io.BytesIO(b'{"message": "You have exceeded a secondary rate limit."}'))
        with patch.object(app, 'urlopen', side_effect=[io.BytesIO(json.dumps(PROFILE).encode()), denied]) as request:
            report = app.sync_github(client)
            self.assertEqual(report['status'], 'partial')
            self.assertEqual(report['errors'], [github_rate.MESSAGE])
            retry_at = report['retry_at']
            self.assertEqual(app.sync_github(app.GitHubClient('fixture-token')),
                             {'status': 'waiting', 'retry_at': retry_at})
            self.assertEqual(app.NOTIFICATIONS.poll(self.client, retry=True),
                             {'status': 'waiting', 'next_check': retry_at})
            self.assertEqual(request.call_count, 2)
        dashboard = app.dashboard({})
        self.assertEqual(len(dashboard['runs']), 1)
        self.assertTrue(dashboard['tasks'][0]['role_review'])
        self.assertEqual(dashboard['sync']['retry_at'], retry_at)

    def test_github_cooldown_uses_retry_headers_and_backs_off_after_repeated_limits(self):
        cool = github_rate.Cooldown(app.db_conn)
        with patch.object(github_rate.time, 'time', return_value=100_000):
            retry_at = cool.record({'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': '100090'}).retry_at
            self.assertEqual(retry_at, github_rate.deadline(100091))
            with self.assertRaises(github_rate.RateLimited):
                cool.check()
        with patch.object(github_rate.time, 'time', return_value=100_091):
            cool.check()
            self.assertEqual(cool.record({}).retry_at, github_rate.deadline(100211))

    def test_graphql_rate_limit_pauses_authenticated_clients(self):
        response = io.BytesIO(b'{"data": null, "errors": [{"type": "RATE_LIMITED", "message": "Limit"}]}')
        response.headers = {'Retry-After': '75'}
        client = app.GitHubClient('fixture-token')
        with patch.object(app, 'urlopen', return_value=response) as request:
            with self.assertRaises(github_rate.RateLimited):
                client.graphql('query { viewer { login } }')
            with self.assertRaises(github_rate.RateLimited):
                client.get('/user')
        request.assert_called_once()

    def test_task_and_contribution_searches_reuse_identical_api_pages(self):
        client = app.GitHubClient('fixture-token')
        scanner = c.Scanner(app.db_conn, client, PROFILE, self.settings, '2026-01-01')
        query = 'is:pr author:sample-user is:open'
        with patch.object(client, '_request', return_value={'total_count': 0, 'items': []}) as request:
            self.assertEqual(client.search(query), ([], True))
            self.assertEqual(scanner.search('issues', query), [])
        request.assert_called_once()

    def test_search_pacing_respects_remaining_budget_and_skips_cached_requests(self):
        client = app.GitHubClient('fixture-token', pace_search=True)
        first = io.BytesIO(b'{"total_count":0}')
        first.headers = {'X-RateLimit-Remaining':'5', 'X-RateLimit-Reset':'109'}
        second = io.BytesIO(b'{"items":[]}')
        second.headers = {'X-RateLimit-Remaining':'0', 'X-RateLimit-Reset':'109'}
        with patch.object(app, 'urlopen', side_effect=[first, second, io.BytesIO(b'{}')]), \
                patch.object(github_rate.time, 'time', return_value=100), \
                patch.object(github_rate.time, 'monotonic', return_value=50), \
                patch.object(github_rate.time, 'sleep') as sleep:
            client.search('is:pr author:sample-user')
            client.search('is:pr author:sample-user')
            sleep.assert_not_called()
            client.get('/search/commits', {'q':'author:sample-user'})
            client.get('/user')
            sleep.assert_called_once_with(2)
            client.search_pacer.wait()
            sleep.assert_called_with(10)

    def test_request_budget_is_a_note_and_stops_api_requests(self):
        with patch.object(c,'MAX_REQUESTS',0):report=self.scan()
        self.assertFalse(report['errors'])
        self.assertIn('request limit',report['warnings'][0])
        self.assertEqual(self.client.calls,[])

    def test_sync_result_database_and_error_state_agree_for_all_outcomes(self):
        for errors,warnings,status in [([],[],'success'),([],[REPO_NOTE],'limited'),([TIMEOUT],[REPO_NOTE],'partial')]:
            with self.subTest(status=status), patch.object(c,'sync',return_value={'errors':errors,'warnings':warnings}):
                result=app.sync_github(self.client)
                self.assertEqual(result['status'],status)
                self.assertEqual(result['warnings'],warnings)
                self.assertEqual(bool(app.SYNC_STATE['error']),bool(errors))
                self.assertEqual(app.SYNC_STATE['warnings'],warnings)
                latest=app.dashboard({})['runs'][0]
                self.assertEqual(latest['status'],status)
                self.assertEqual(latest['warnings'],warnings)
                self.assertEqual(latest['errors'],result['errors'])

    def test_cli_limits_are_successful_and_real_errors_have_nonzero_exit(self):
        for status,code in [('limited',0),('success',0),('partial',2)]:
            with self.subTest(status=status), patch.object(sys,'argv',['app.py','sync']),patch.object(app,'sync_github',return_value={'status':status}),patch('builtins.print'):
                self.assertEqual(app.main(),code)

    def test_schema_upgrade_does_not_change_private_tasks_or_contributions(self):
        task=app.save_manual({'title':'Keep this task','notes':'Keep this private note'})
        self.scan()
        with app.db_conn() as con:
            before=[tuple(row) for row in con.execute('SELECT * FROM contributions')]
        app.init_db()
        with app.db_conn() as con:
            self.assertEqual(con.execute('SELECT notes FROM tasks WHERE id=?',(task['id'],)).fetchone()[0],'Keep this private note')
            self.assertEqual([tuple(row) for row in con.execute('SELECT * FROM contributions')],before)


if __name__=='__main__':unittest.main()
