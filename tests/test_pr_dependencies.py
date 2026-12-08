from contextlib import closing, contextmanager
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.workdesk import app
from src.workdesk.github import pr_dependencies


class TestPRDependencies(unittest.TestCase):
    username = 'contributor'
    downstream = 'gh:Example/Downstream#12'
    other = 'gh:Example/Second#4'
    upstream_url = 'https://github.com/Example/Upstream/pull/18/files#diff-123'
    checked_at = '2026-12-02T02:00:00Z'

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        environment = patch.dict('os.environ', {'WORKDESK_DATA_DIR': temporary.name})
        environment.start()
        self.addCleanup(environment.stop)
        app.init_db()
        with self.db_conn() as con:
            con.executemany('''INSERT INTO tasks
                (id,source,kind,title,github_state,role_author,created_at,updated_at,first_seen_at,last_seen_at)
                VALUES (?,'github','pr','Tracked PR','open',1,?,?,?,?)''',
                            ((task_id, *([self.checked_at] * 4)) for task_id in (self.downstream, self.other)))

    @contextmanager
    def db_conn(self):
        with closing(app.db_conn()) as con, con:
            yield con

    def update(self, task_id, url, action='add'):
        with self.db_conn() as con:
            con.execute('BEGIN IMMEDIATE')
            return pr_dependencies.update(con, self.username, {'task_id': task_id, 'url': url, 'action': action})

    def snapshot(self, username=None):
        with self.db_conn() as con:
            tasks = con.execute('SELECT * FROM tasks').fetchall()
            return pr_dependencies.snapshot(con, tasks, username or self.username)

    def test_links_are_normalised_and_indirect_cycles_are_rejected(self):
        saved = self.update(self.downstream, self.upstream_url)
        url = 'https://github.com/example/upstream/pull/18'
        self.assertEqual(saved[0]['url'], url)
        self.assertEqual(saved, self.update(self.downstream, url))
        self.update(self.downstream, 'https://github.com/Example/Second/pull/4')
        with self.assertRaisesRegex(ValueError, 'loop'):
            self.update(self.other, 'https://github.com/EXAMPLE/Downstream/pull/12')
        with self.assertRaisesRegex(ValueError, 'loop'):
            self.update(self.downstream, 'https://github.com/example/downstream/pull/12')
        for bad_url in ('https://github.com.example.net/example/work/pull/2',
                        'https://github.com/example/work/issues/2'):
            with self.assertRaisesRegex(ValueError, 'pull request link'):
                self.update(self.downstream, bad_url)
        self.assertEqual(self.snapshot('another-user'), {})
        remaining = self.update(self.downstream, url, 'remove')
        self.assertEqual([dep['id'] for dep in remaining], ['gh:example/second#4'])

    def test_sync_tracks_shared_upstreams_and_preserves_last_verified_state(self):
        self.update(self.downstream, self.upstream_url)
        self.update(self.other, self.upstream_url)
        client = Mock()

        def sync():
            return pr_dependencies.sync(self.db_conn, client, self.username.upper(),
                                        [self.downstream, self.other], lambda: self.checked_at)

        for state in ('OPEN', 'CLOSED', 'MERGED'):
            client.graphql.return_value = {'data': {'dep0': {'pullRequest': {'state': state, 'title': 'Upstream work'}}}}
            self.assertEqual(sync(), [])
            self.assertEqual(client.graphql.call_args.args[0].count('pullRequest(number: 18)'), 1)
            for task_id in (self.downstream, self.other):
                dependency = self.snapshot()[task_id][0]
                self.assertEqual(dependency['state'], state)
                self.assertEqual(dependency['checked_at'], self.checked_at)
                self.assertFalse(dependency['unavailable'])
            if state == 'CLOSED':
                client.graphql.return_value = {'data': {'dep0': None}, 'errors': [{'message': 'Not found'}]}
                self.assertTrue(sync())
                dependency = self.snapshot()[self.downstream][0]
                self.assertEqual(dependency['state'], 'CLOSED')
                self.assertTrue(dependency['unavailable'])
        client.graphql.reset_mock()
        self.assertEqual(sync(), [])
        client.graphql.assert_not_called()
