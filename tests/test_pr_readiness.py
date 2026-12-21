from contextlib import closing, contextmanager
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import URLError

from src.workdesk import app
from src.workdesk.github import pr_readiness
from src.workdesk.github import rate_limit


def commit(sha, checks, state='SUCCESS'):
    return {'oid': sha, 'statusCheckRollup': {'state': state,
            'contexts': {'nodes': checks, 'totalCount': len(checks)}}}


def check(name, conclusion, required=True):
    return {'name': name, 'status': 'COMPLETED', 'conclusion': conclusion,
            'isRequired': required, 'detailsUrl': 'https://github.com/example/work/actions/runs/10/job/20'}


class TestPRReadiness(unittest.TestCase):
    @patch.object(pr_readiness.time, 'sleep')
    def test_real_client_retries_wrapped_connection_timeout_only_once(self, sleep):
        client = app.GitHubClient('')
        with patch.object(app, 'urlopen', side_effect=[URLError(TimeoutError()), io.BytesIO(b'{"data":{}}')]) as request:
            self.assertEqual(pr_readiness.fetch_batch(client, []), {'data':{}})
            self.assertEqual(request.call_count, 2)
        with patch.object(app, 'urlopen', side_effect=URLError('invalid host')) as request:
            with self.assertRaises(RuntimeError):
                pr_readiness.fetch_batch(client, [])
            request.assert_called_once()
        sleep.assert_called_once()

    def test_unattempted_batches_keep_priority_and_saved_checks_after_failure(self):
        with closing(sqlite3.connect(':memory:')) as con:
            con.row_factory = sqlite3.Row
            pr_readiness.init_db(con)
            ids = [f'gh:example/work#{i}' for i in range(1, 17)]
            con.execute("""INSERT INTO pr_readiness(username,task_id,data,checked_at,attempted_at,unavailable)
                           VALUES('user',?,'{}','old','old',0)""", (ids[-1],))
            client = Mock()
            client.graphql.side_effect = RuntimeError('Batch failed')
            # Use a mix of new and previously checked PRs in the skipped batch.
            pr_readiness.sync(lambda: con, client, 'user', ids, lambda: 'today')
            first = client.graphql.call_args.args[0]
            self.assertIn('pullRequest(number: 1)', first)
            self.assertNotIn('pullRequest(number: 9)', first)
            saved = con.execute('SELECT attempted_at,unavailable,data FROM pr_readiness WHERE task_id=?',
                                (ids[-1],)).fetchone()
            self.assertEqual(tuple(saved), ('old', 1, '{}'))
            pr_readiness.sync(lambda: con, client, 'user', ids, lambda: 'tomorrow')
            second = client.graphql.call_args.args[0]
            self.assertIn('pullRequest(number: 9)', second)
            self.assertIn('pullRequest(number: 16)', second)
            self.assertNotIn('pullRequest(number: 1)', second)

    @patch.object(pr_readiness.time, 'sleep')
    def test_one_transient_retry_but_no_retry_during_cooldown(self, sleep):
        client = Mock()
        client.graphql.side_effect = [TimeoutError(), {'data':{}}, rate_limit.RateLimited('later')]
        self.assertEqual(pr_readiness.fetch_batch(client, []), {'data':{}})
        with self.assertRaises(rate_limit.RateLimited):
            pr_readiness.fetch_batch(client, [])
        sleep.assert_called_once()
        self.assertEqual(client.graphql.call_count, 3)

    def test_test_merge_commit_and_verified_requirements(self):
        pr = {
            'state': 'OPEN', 'headRefOid': 'head', 'mergeStateStatus': 'BLOCKED',
            'commits': {'nodes': [{'commit': commit('head', [check('Build', 'SUCCESS')])}]},
            'potentialMergeCommit': commit('test-merge', [check('Build', 'FAILURE'),
                                                          check('Optional lint', 'SKIPPED', False)], 'FAILURE'),
            'baseRef': {'refUpdateRule': {'requiredStatusCheckContexts': ['Build', 'Docs']},
                        'rules': {'nodes': [{'type': 'REQUIRED_REVIEW_THREAD_RESOLUTION'}]}},
            'reviewThreads': {'pageInfo': {'hasNextPage': True},
                              'nodes': [{'isResolved': True}, {'isResolved': False, 'isOutdated': True,
                              'path': 'src/file', 'comments': {'nodes': [{'url': 'https://github.com/example/work/pull/12#discussion_r3'}]}}]},
        }
        result = pr_readiness.normalise(pr, False)
        self.assertTrue(result['requires_resolution'])
        self.assertEqual(result['checks']['source'], 'test merge commit')
        self.assertEqual(result['checks']['missing'], ['Docs'])
        self.assertEqual([(item['result'], item['required']) for item in result['checks']['items']],
                         [('failed', True), ('passed', False)])
        self.assertEqual(len(result['threads']), 1)
        self.assertTrue(result['threads'][0]['outdated'])
        self.assertTrue(result['more_threads'])
        self.assertTrue(result['threads'][0]['url'].endswith('#discussion_r3'))

    def test_only_current_head_reports_checks(self):
        pr = {'headRefOid': 'new', 'commits': {'nodes': [{'commit': commit('old', [check('Build', 'SUCCESS')])}]}}
        result = pr_readiness.normalise(pr, False)
        self.assertEqual(result['checks']['status'], 'unknown')
        self.assertEqual(result['checks']['items'], [])

    def test_upgrade_keeps_previous_checks_when_a_pr_is_unavailable(self):
        with closing(sqlite3.connect(':memory:')) as con:
            con.row_factory = sqlite3.Row
            con.execute('''CREATE TABLE pr_readiness(username TEXT, task_id TEXT, data TEXT, checked_at TEXT,
                           attempted_at TEXT, unavailable INTEGER, PRIMARY KEY(username,task_id))''')
            con.execute("""INSERT INTO pr_readiness VALUES ('user','gh:example/project#1','{}','old','old',0)""")
            pr_readiness.init_db(con)
            pr_readiness.init_db(con)
            task = {'id':'gh:example/project#1', 'kind':'pr', 'github_state':'open'}
            pr_readiness.mark_unavailable(con, 'user', [task['id']], 'now', 'now')
            saved = pr_readiness.snapshot(con, [task], 'user')[task['id']]
            self.assertEqual(saved, {'data':{}, 'checked_at':'old', 'missing_since':'now', 'unavailable':True})

    def test_legacy_deadline_becomes_a_pause_until_rediscovered(self):
        with closing(sqlite3.connect(':memory:')) as con:
            con.execute('''CREATE TABLE pr_readiness(username TEXT, task_id TEXT, data TEXT, checked_at TEXT,
                           attempted_at TEXT, unavailable INTEGER, recheck_at TEXT, PRIMARY KEY(username,task_id))''')
            con.execute("""INSERT INTO pr_readiness VALUES ('user','gh:example/project#1',NULL,NULL,'old',1,'later')""")
            pr_readiness.init_db(con)
            self.assertEqual(con.execute('SELECT missing_since FROM pr_readiness').fetchone()[0], 'old')
            con.execute('UPDATE pr_readiness SET missing_since=NULL')
            pr_readiness.init_db(con)
            self.assertIsNone(con.execute('SELECT missing_since FROM pr_readiness').fetchone()[0])

    def test_failed_sync_preserves_the_previous_result_as_unavailable(self):
        with tempfile.TemporaryDirectory() as folder:
            @contextmanager
            def db_conn():
                with closing(sqlite3.connect(Path(folder) / 'workdesk.db')) as con, con:
                    con.row_factory = sqlite3.Row
                    yield con

            with db_conn() as con:
                pr_readiness.init_db(con)
            task_id = 'gh:example/work#12'
            task = {'id': task_id, 'kind': 'pr', 'github_state': 'open'}
            pr = {'state': 'OPEN', 'mergeStateStatus': 'CLEAN'}
            client = Mock()
            client.graphql.return_value = {'data': {'pr0': {'pullRequest': pr}}}
            self.assertEqual(pr_readiness.sync(db_conn, client, 'User', [task_id], lambda: '2026-12-03T10:00:00Z'),
                             ([], []))
            client.graphql.side_effect = RuntimeError('Network unavailable')
            errors, _ = pr_readiness.sync(db_conn, client, 'User', [task_id], lambda: '2026-12-03T11:00:00Z')
            self.assertTrue(errors)
            with db_conn() as con:
                result = pr_readiness.snapshot(con, [task], 'user')[task_id]
                self.assertEqual(pr_readiness.snapshot(con, [task], 'other'), {})
            self.assertTrue(result['unavailable'])
            self.assertEqual(result['checked_at'], '2026-12-03T10:00:00Z')
            self.assertEqual(result['data']['merge_state'], 'CLEAN')
