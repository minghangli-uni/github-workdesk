from contextlib import closing, contextmanager
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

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
            pr_readiness.mark_unavailable(con, 'user', [task['id']], 'now', 'later')
            saved = pr_readiness.snapshot(con, [task], 'user')[task['id']]
            self.assertEqual(saved, {'data':{}, 'checked_at':'old', 'recheck_at':'later', 'unavailable':True})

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
