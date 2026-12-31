import json
import os
import re
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.workdesk import app
from src.workdesk.github import visibility
from src.workdesk.notifications import mac_alerts


class TestRepositoryVisibility(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, {'WORKDESK_DATA_DIR': folder.name})
        env.start()
        self.addCleanup(env.stop)
        app.init_db()
        self.client = Mock()

        def classify(query):
            return {'data': {key: {'visibility': name.upper()} for key, name in
                             re.findall(r'(r\d+): repository\(owner: "demo", name: "(\w+)"', query)
                             if name != 'unknown'}}

        self.client.graphql.side_effect = classify
        with app.db_conn() as con:
            con.execute("UPDATE settings SET value=? WHERE key='github_username'", (json.dumps('viewer'),))
            con.execute("UPDATE settings SET value=? WHERE key='contribution_repos'", ('["demo/private"]',))
            for name in ('public', 'private', 'internal', 'unknown'):
                repo = 'demo/' + name
                url = f'https://github.com/{repo}/pull/1'
                task = app.normalize_gh({'number': 1, 'title': repo, 'html_url': url, 'pull_request': {}}, 'author')
                app.merge_gh_task(con, task, 'author', app.utcnow())
                app.merge_gh_task(con, task, 'review', app.utcnow())
                con.execute("INSERT INTO contributions(username,id,repo,kind,data) VALUES ('viewer',?,?,'pr',?)",
                            (repo, repo, json.dumps(task)))
                con.execute("INSERT INTO daily_review_requests VALUES ('viewer',?, '[]')", (task['id'],))
                con.execute("INSERT INTO daily_work_entries(id,title,timestamp,url) VALUES (?,?,?,?)",
                            (repo, repo, '2026-11-10T12:00:00Z', url))
                con.execute("""INSERT INTO notifications
                    (username,thread_id,title,repo,kind,reason,url,updated_at,revision,unread,alert_seq)
                    VALUES ('viewer',?,?,?,'PullRequest','author',?,?,'first',1,1)""",
                            (repo, repo, repo, url, app.utcnow()))
                mac_alerts.enqueue(con, [dict(task, reason='author')], 'viewer', 'persistent')
            app.pr_dependencies.add(con, 'viewer', 'gh:demo/public#1', 'gh:demo/private#1')

    def toggle(self, hidden):
        handler = app.WorkdeskAPI()
        handler.path = '/api/settings'
        handler.allowed_host = lambda: True
        handler.read_payload = lambda: {visibility.KEY: hidden}
        handler.send_json = lambda body, code=200: (code, body)
        with patch.object(app, 'github_token', return_value='token'), patch.object(app, 'GitHubClient', return_value=self.client):
            self.assertEqual(handler.do_POST(), (200, {'ok': True}))

    def test_reversible_across_workspace_daily_work_alerts_and_context(self):
        self.assertEqual(app.dashboard({})['summary']['reviews'], 4)
        self.toggle(True)
        data = app.dashboard({})
        self.assertEqual(data['summary']['reviews'], 1)
        self.assertEqual(data['repositories'], ['demo/public'])
        self.assertEqual(len(data['contributions']['items']), 1)
        self.assertEqual(data['pr_dependencies'], {})
        daily = app.daily_work_snapshot('2026-11-10', '2026-11-10')
        self.assertEqual(len(daily['entries']), 1)
        self.assertEqual(list(daily['review_requests']), ['gh:demo/public#1'])
        inbox = app.NOTIFICATIONS.snapshot()
        self.assertEqual(inbox['unread'], 1)
        self.assertNotIn('demo/private', json.dumps([data, inbox, daily, app.chat_github_scopes()]))
        with app.db_conn() as con:
            self.assertEqual([r[0] for r in con.execute('SELECT detail FROM visible_mac_alerts')], ['demo/public'])
            mac_alerts.set_focus(con, True)
            con.execute('UPDATE mac_alerts SET focus_number=0')
            self.assertEqual(mac_alerts.focus_status(con)['queued'], 1)
        self.toggle(False)
        self.assertEqual(app.NOTIFICATIONS.snapshot()['unread'], 4)
        self.assertEqual(app.NOTIFICATIONS.snapshot()['focus']['queued'], 4)
        self.assertEqual(len(app.dashboard({})['contributions']['items']), 4)
        self.assertEqual(len(app.daily_work_snapshot('2026-11-10', '2026-11-10')['entries']), 4)
        self.assertEqual(app.dashboard({})['settings']['contribution_repos'], ['demo/private'])

    def test_search_cooldown_does_not_clear_verified_public_work(self):
        self.toggle(True)
        self.client.get.return_value = {'login': 'viewer'}
        self.client.search.side_effect = app.github_rate.RateLimited('later')
        self.client.graphql.reset_mock()
        result = app.sync_github(self.client)
        self.assertEqual(result['retry_at'], 'later')
        self.client.graphql.assert_called_once()
        self.client.search.assert_called_once()
        self.assertEqual(app.dashboard({})['repositories'], ['demo/public'])
        report = app.daily_work_snapshot('2026-11-10', '2026-11-10')
        self.assertEqual([row['id'] for row in report['entries']], ['demo/public'])

    def test_new_repository_verification_does_not_replace_earlier_checks(self):
        self.toggle(True)
        with app.db_conn() as con:
            con.execute("DELETE FROM repository_visibility WHERE repo='demo/private'")
        self.client.graphql.reset_mock()
        visibility.refresh(app.db_conn, lambda: self.client, missing_only=True)
        query = self.client.graphql.call_args.args[0]
        self.assertIn('name: "private"', query)
        self.assertNotIn('name: "public"', query)
        self.assertEqual(app.dashboard({})['repositories'], ['demo/public'])

    def test_visibility_changes_and_failed_verification(self):
        self.toggle(True)
        with app.db_conn() as con:
            visibility.observe(con, {'full_name':'Demo/Public', 'private':True})
        self.assertEqual(app.dashboard({})['tasks'], [])
        self.assertEqual(app.NOTIFICATIONS.snapshot()['unread'], 0)
        self.client.graphql.side_effect = RuntimeError('Unavailable')
        self.toggle(True)
        self.assertEqual(app.dashboard({})['tasks'], [])
        self.toggle(False)
        self.assertEqual(len(app.dashboard({})['tasks']), 4)

    def test_hidden_mode_separates_history_and_recall_and_rejects_stale_context(self):
        payload = {'chat_id': None, 'provider': 'compatible', 'messages':[{'role':'user', 'content':'demo/private'}]}
        old = app.AI.save_turn(payload, 'answer')
        self.toggle(True)
        with self.assertRaises(app.ai_assistant.AIError):
            app.AI.chat(payload)
        with self.assertRaises(app.ai_assistant.AIError):
            app.AI.history(old)
        payload.update(hide_private_repositories=True, messages=[{'role':'user', 'content':'sample'}])
        app.AI.save_turn(payload, 'answer')
        self.assertEqual(len(app.AI.history()['chats']), 1)
        self.assertEqual([r['text'] for r in app.AI.prompt_history({})['prompts']], ['sample'])
        self.toggle(False)
        self.assertEqual(len(app.AI.history()['chats']), 2)
        self.assertEqual(app.AI.history(old)['title'], 'demo/private')
