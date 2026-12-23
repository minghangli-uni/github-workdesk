import json
import os
import tempfile
import unittest
from unittest.mock import patch

from src.workdesk import app


class TestWorkdesk(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'WORKDESK_DATA_DIR': self.temp.name})
        self.env.start()
        contribution_sync = patch("src.workdesk.app.contributions.sync", return_value={"errors": [], "warnings": []})
        contribution_sync.start()
        self.addCleanup(contribution_sync.stop)
        app.init_db()
        with app.db_conn() as con:
            settings = app.get_settings(con)
            self.assertEqual(settings['github_username'], '')
            self.assertEqual(settings['focus_orgs'], [])

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_manual_tasks_persist_and_edit(self):
        x = app.save_manual({'title':'Write release notes', 'priority':1,'notes':'test', 'due_date':'2026-12-01', 'repo':'example-org'})
        self.assertEqual(x['source'],'manual')
        self.assertEqual(x['notes'],'test')
        self.assertEqual(x['priority'],1)
        with app.db_conn() as con:
            self.assertEqual(app.summary_counts(con)['manual_open'],1)
        app.update_task(x['id'], {'local_status':'done', 'notes':'finished'})
        with app.db_conn() as con:
            self.assertEqual(app.summary_counts(con)['manual_open'],0)
            self.assertEqual(app.summary_counts(con)['completed'],1)
            self.assertIsNotNone(con.execute('SELECT closed_at FROM tasks WHERE id=?',(x['id'],)).fetchone()[0])
            self.assertEqual(con.execute('SELECT count(*) FROM events').fetchone()[0],2)

    def test_merge_keeps_personal_notes(self):
        data = {'id':'gh:example-org/demo-repo#88','kind':'pr','title':'Test PR',
                'description':'body','repo':'example-org/demo-repo',
                'url':'https://github.com/example-org/demo-repo/pull/88',
                'github_state':'open','is_draft':0,
                'created_at':'2026-10-01T00:00:00Z','updated_at':'2026-11-01T00:00:00Z',
                'closed_at':None,'labels':'[]'}
        with app.db_conn() as con:
            self.assertEqual(app.merge_gh_task(con, data, 'author', app.utcnow()),'new')
        app.update_task(data['id'], {'priority':1,'notes':'Private note','due_date':'2026-11-11'})
        with app.db_conn() as con:
            app.merge_gh_task(con, {**data,'github_state':'merged','updated_at':'2026-11-10T02:00:00Z'}, 'author', app.utcnow())
            row = con.execute('SELECT * FROM tasks WHERE id=?',(data['id'],)).fetchone()
            self.assertEqual(row['notes'],'Private note')
            self.assertEqual(row['priority'],1)
            self.assertEqual(row['due_date'],'2026-11-11')
            self.assertEqual(row['github_state'],'merged')
            self.assertEqual(app.summary_counts(con)['completed'],1)

    def test_daily_work_joins_current_reviewers_to_actual_request_dates(self):
        class Client:
            def get(self, route, params=None):
                if route.endswith('/pulls/1'):
                    return {'requested_reviewers': [{'id': 1, 'login': 'first-reviewer'}, {'id': 2, 'login': 're-requested'}]}
                if route.endswith('/pulls/2'):
                    return {'requested_teams': [{'id': 10, 'slug': 'mine'}, {'id': 11, 'slug': 'another-team'}]}
                if route == '/user/teams':
                    return [{'id': 10, 'slug': 'mine'}]
                def event(verb, timestamp, target):
                    return {'event': verb, 'created_at': timestamp, **target}
                if route.endswith('/issues/1/events'):
                    return [
                        event('review_requested', '2026-11-01T03:00:00Z', {'requested_reviewer': {'id': 1, 'login': 'first-reviewer'}}),
                        event('review_requested', '2026-11-01T05:00:00Z', {'requested_reviewer': {'id': 2, 'login': 're-requested'}}),
                        event('review_request_removed', '2026-11-02T05:00:00Z', {'requested_reviewer': {'id': 2, 'login': 're-requested'}}),
                        event('review_requested', '2026-12-02T02:00:00Z', {'requested_reviewer': {'id': 2, 'login': 're-requested'}}),
                    ]
                if route.endswith('/issues/2/events'):
                    return [
                        event('review_requested', '2026-12-02T01:00:00Z', {'requested_team': {'id': 10, 'slug': 'mine'}}),
                        event('review_requested', '2026-12-02T02:00:00Z', {'requested_team': {'id': 11, 'slug': 'another-team'}}),
                    ]
                raise AssertionError(route)

        with app.db_conn() as con:
            con.execute('INSERT INTO settings(key,value) VALUES (?,?)', ('last_synced_user', json.dumps('sample-user')))
        candidates = [{'id':'gh:example/demo#1','repo':'example/demo','role_author':True},
                      {'id':'gh:example/demo#2','repo':'example/demo','role_author':False}]
        self.assertEqual(app.sync_daily_review_requests(Client(), 'sample-user', candidates), ([], []))
        requests = app.daily_work_snapshot('2026-12-02', '2026-12-02')['review_requests']
        self.assertEqual(requests['gh:example/demo#1'], [
            {'name':'first-reviewer','timestamp':'2026-11-01T03:00:00Z'},
            {'name':'re-requested','timestamp':'2026-12-02T02:00:00Z'},
        ])
        self.assertEqual(requests['gh:example/demo#2'], [{'name':'example/mine','timestamp':'2026-12-02T01:00:00Z'}])

    def test_batch_work_items_save_atomically_and_can_be_retried(self):
        timestamp = '2026-12-02T01:00:00Z'
        first = {'title':'Update the test config', 'timestamp':timestamp, 'status':'doing',
                 'url':'https://github.com/example/configs/issues/12'}
        second = {'title':'Draft release notes', 'timestamp':timestamp}
        with self.assertRaisesRegex(ValueError, 'GitHub issue or pull request'):
            app.add_daily_work_entries({'entries':[first, {**second, 'url':'javascript:alert(0)'}]})
        self.assertEqual(app.daily_work_snapshot('2026-12-02', '2026-12-02')['entries'], [])
        payload = {'entries':[first,second]}
        self.assertEqual(app.add_daily_work_entries(payload), {'added':2,'existing':0})
        self.assertEqual(app.add_daily_work_entries(payload), {'added':0,'existing':2})
        work = next(row for row in app.daily_work_snapshot('2026-12-02', '2026-12-02')['entries']
                    if row['title'] == first['title'])
        self.assertEqual(work['status'], 'doing')
        self.assertEqual(work['url'], first['url'])
        updated = app.save_daily_work_entry({'id':work['id'],'title':'Edit test config','timestamp':timestamp})
        self.assertEqual(updated['url'], first['url'])

    def test_chat_adds_daily_work_locally_and_saves_the_confirmation(self):
        title = 'Run the 4K benchmark'
        day = '2026-12-03'
        prompt = title + ' was on my list, please put that in my work log for yesterday.'
        payload = {'provider':'openai','connection':'','chat_id':None, 'dictated':True,
                   'messages':[{'role':'user','content':prompt}], 'context':'Sample workspace snapshot'}
        plan = json.dumps({'action':'add_daily_work', 'title':title, 'day':'yesterday'})
        url = 'https://github.com/example/config/issues/42'
        zone = app.ZoneInfo('Australia/Melbourne')

        def save(task, when):
            return app.save_daily_work_from_chat(task, when, app.date(2026, 12, 4), zone)

        with patch.object(app.AI, 'complete', side_effect=[plan, '{"save":true}'] * 3) as provider, \
                patch.object(app, 'github_token', return_value='fixture'), \
                patch.object(app.work_item_links, 'find', side_effect=['', url]) as lookup:
            settings = app.AI.configure({'provider':'openai','key':'fixture','model':'sample'})
            payload['connection'] = settings['providers']['openai']['connection']
            result = app.AI.chat(payload, add_work=save)
            again = app.AI.chat(payload, add_work=save)
            linked = app.AI.chat(payload, add_work=save)
            self.assertIn('add_daily_work', provider.call_args_list[0].kwargs['instructions'])
            self.assertEqual(json.loads(provider.call_args_list[1].args[4][0]['content']),
                             {'latest':prompt,'title':title,'day':'yesterday'})
            self.assertEqual(lookup.call_count, 2)
        self.assertTrue(result['daily_work_saved'])
        self.assertIn('Added to', result['reply'])
        self.assertIn(day, result['reply'])
        self.assertIn('No clearly related', result['reply'])
        self.assertIn('Already in', again['reply'])
        self.assertIn(url, again['reply'])
        self.assertIn(url, linked['reply'])
        entries = app.daily_work_snapshot(day, day)['entries']
        self.assertEqual([(row['title'],row['status'],row['url']) for row in entries], [(title,'todo',url)])
        self.assertEqual(entries[0]['timestamp'], '2026-12-02T20:00:00Z')
        self.assertEqual(app.AI.history(result['chat_id'])['messages'][-1]['content'], result['reply'])

    def test_chat_keeps_new_work_when_github_search_is_unavailable(self):
        day = '2026-12-03'
        title = 'Check forecast download timing'
        with patch.object(app, 'github_token', side_effect=RuntimeError('Not signed in')):
            reply = app.save_daily_work_from_chat(title, 'today', app.date.fromisoformat(day), app.timezone.utc)
        self.assertIn('temporarily unavailable', reply)
        entries = app.daily_work_snapshot(day, day)['entries']
        self.assertEqual([(row['title'],row['url']) for row in entries], [(title,'')])

    def test_multiple_roles_and_review_removed_historical(self):
        data = {'id':'gh:someorg/repo#10','kind':'pr','title':'Review',
                'description':'','repo':'someorg/repo','url':'https://github.com/someorg/repo/pull/10',
                'github_state':'open','is_draft':0,'created_at':app.utcnow(),
                'updated_at':app.utcnow(),'closed_at':None,'labels':'[]'}
        with app.db_conn() as con:
            app.merge_gh_task(con,data,'review',app.utcnow())
            self.assertEqual(app.summary_counts(con)['reviews'],1)
            con.execute('UPDATE tasks SET role_review=0 WHERE id=?',(data['id'],))
            self.assertEqual(app.summary_counts(con)['reviews'],0)
            self.assertEqual(app.summary_counts(con)['completed'],1)

    def test_different_authenticated_account_is_supported(self):
        with app.db_conn() as con:
            self.assertEqual(app.get_settings(con)['github_username'], '')
        class Client:
            def get(self, route, params=None):
                return {'login': 'another-user'}
            def search(self, query):
                self_outer.assertIn('another-user', query)
                return [], True
        self_outer = self
        self.assertEqual(app.sync_github(Client())['status'], 'success')
        with app.db_conn() as con:
            self.assertEqual(app.get_settings(con)['last_synced_user'], 'another-user')

    def test_explicit_account_setting_prevents_mismatched_sync(self):
        with app.db_conn() as con:
            con.execute("UPDATE settings SET value=? WHERE key='github_username'", ('"my-account"',))
        class Client:
            def get(self, route, params=None):
                return {'login': 'different-account'}
            def search(self, query):
                raise AssertionError('Search must not proceed with mismatched login')
        with self.assertRaisesRegex(RuntimeError, 'different-account'):
            app.sync_github(Client())

    def test_no_user_specific_defaults(self):
        with app.db_conn() as con:
            settings = app.get_settings(con)
        self.assertEqual(settings['github_username'], '')
        self.assertEqual(settings['focus_orgs'], [])
        self.assertEqual(settings['theme'], 'system')

    def test_validation(self):
        for payload in ({'title':''},{'title':'test','url':'javascript:alert(1)'},{'title':'x','priority':7},{'title':'x','due_date':'2026-99-99'}):
            with self.assertRaises(ValueError):
                app.save_manual(payload)

    def test_sync_fake_client(self):
        class Client:
            def get(self, route, params=None):
                if route == '/user': return {'login':'sample-user'}
                if route == '/repos/example-org/demo-repo/pulls/104':
                    return {'requested_reviewers': [], 'requested_teams': []}
                raise AssertionError(route)
            def search(self, query):
                if query.startswith('is:pr author:') and 'is:open' in query:
                    return ([{'number':104,'title':'Open PR','body':'',
                              'repository_url':'https://api.github.com/repos/example-org/demo-repo',
                              'html_url':'https://github.com/example-org/demo-repo/pull/104',
                              'state':'open','draft':False,'created_at':app.utcnow(),'updated_at':app.utcnow(),
                              'pull_request':{},'labels':[]}],True)
                return [],True
        result=app.sync_github(Client())
        with app.db_conn() as con:
            self.assertEqual(app.get_settings(con)['last_synced_user'], 'sample-user')
        self.assertEqual(result['status'],'success')
        self.assertEqual(result['counts']['open_prs'],1)
        self.assertEqual(result['added'],1)
        self.assertEqual(app.sync_github(Client())['added'],0)
        with app.db_conn() as con:
            self.assertEqual(con.execute('SELECT count(*) FROM snapshots').fetchone()[0],2)


if __name__ == '__main__':
    unittest.main()
