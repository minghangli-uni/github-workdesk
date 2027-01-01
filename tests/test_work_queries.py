import io
import json
import os
from datetime import date, datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from src.workdesk import app
from src.workdesk.ai import assistant, work_queries as work


TODAY = date(2026, 12, 17)
ZONE = ZoneInfo('Australia/Melbourne')
PROMPT = 'Summarize open pull requests I authored. Mark drafts and include links.'


def query(view='prs', **extra):
    return dict({'view':view, 'dates':None, 'drafts':'all', 'org':'', 'repo':''}, **extra)


def item(number, **extra):
    return dict({'number':number, 'user':{'login':'Sample'}, 'state':'open', 'title':'Sample [link](evil)',
                 'created_at':'2026-11-30T14:00:00Z', 'draft':number % 2 == 0,
                 'html_url':f'https://github.com/sample/demo/pull/{number}'}, **extra)


class WorkQueryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, {'WORKDESK_DATA_DIR':folder.name})
        env.start()
        self.addCleanup(env.stop)
        app.init_db()
        self.ai = assistant.Assistant(lambda: Path(folder.name), 'Test')
        self.client = Mock()
        self.client.get.return_value = {'login':'Sample'}
        self.payload = dict(provider='nemotron', chat_id=None, work_queries=True, connection='',
                            messages=[{'role':'user', 'content':PROMPT}])

    def ask(self, plan, client=None):
        with app.db_conn() as con:
            return work.answer(con, client or self.client, app.get_settings(con), plan, TODAY, ZONE,
                               app.public_work_repositories)

    def test_account_scoped_prs_skip_other_authors_deduplicate_and_keep_drafts(self):
        items = [item(i) for i in range(1, 11)]
        self.client.search.return_value = (items + [item(3), item(11, user={'login':'other'}),
            item(12, state='closed'), item(13, html_url='https://example.org/sample/demo/pull/13')], True)
        with patch.object(self.ai, 'complete', return_value='{"view":"prs"}') as model:
            result = self.ai.chat(self.payload, workspace=lambda plan, *_: self.ask(plan), today=TODAY, zone=ZONE)
        self.assertEqual(model.call_count, 1)
        self.client.search.assert_called_once_with('is:public is:open is:pr author:sample')
        reply = result['reply']
        self.assertEqual(reply.count('https://github.com'), 10)
        self.assertEqual(reply.count('**Draft**'), 5)
        self.assertNotIn('/pull/11', reply)
        self.assertIn('Partial', reply)
        self.assertIn(r'\[link\]', reply)
        self.assertEqual(result['lookups'], ['workspace'])
        self.assertEqual(self.ai.history(result['chat_id'])['messages'][-1]['content'], reply)

    def test_date_controls_apply_to_historical_queries_without_overriding_requested_dates(self):
        selected = {'start':'2026-12-01', 'end':'2026-12-10'}
        for view, period, expected in (
            ('contributions', 'all', None),
            ('activity', 'selected', (date(2026,12,1), date(2026,12,10))),
            ('notifications', 'today', (TODAY,TODAY)),
            ('prs', 'selected', None),
        ):
            workspace = Mock(return_value='Work records')
            with patch.object(self.ai, 'complete', return_value=json.dumps(dict(view=view, period=period))):
                self.ai.chat(dict(self.payload, work_range=selected), workspace=workspace, today=TODAY)
            self.assertEqual(workspace.call_args.args[0]['dates'], expected)
        workspace = Mock()
        with patch.object(self.ai, 'complete', return_value='{"view":"completed"}'):
            self.ai.chat(dict(self.payload, work_range={'start':'invalid','end':'2026-12-01'}),
                         workspace=workspace, today=TODAY)
        workspace.assert_not_called()

    def test_missing_draft_flags_and_workspace_date_boundary(self):
        self.client.search.side_effect = [([item(1, draft=None), item(2, draft=None)], True), ([item(2)], False)]
        text = self.ask(query(dates=(date(2026,12,1),)*2))
        self.assertIn('Draft status unknown', text)
        self.assertIn('**Draft**', text)
        self.assertIn('draft:true', self.client.search.call_args.args[0])

    def test_invalid_scope_or_identity_cannot_expand_to_personal_search(self):
        for plan in ({'repo':'owner/repo'}, {'org':'try'}, {'repo':'unrelated/elsewhere'},
                     {'period':'range','start':'2026-12-31','end':'2026-12-01'}, {'user':'sample'}):
            with self.assertRaises(ValueError):
                work.interpret(lambda *_: json.dumps({'view':'prs', **plan}), self.payload['messages'], TODAY)
        self.client.get.side_effect = RuntimeError()
        self.assertIn('verify', self.ask(query()))
        self.client.search.assert_not_called()
        with self.assertRaises(ValueError):
            work.interpret(lambda *_: '{"view":"prs"}', [{'role':'user','content':'My PRs in sample/demo'}], TODAY)
        self.assertEqual(work.dates({'period':'last_month'}, date(2027,1,1)), (date(2026,12,1),date(2026,12,31)))

    def test_saved_priorities_and_fallback_require_matching_account_and_public_visibility(self):
        with app.db_conn() as con:
            con.execute("""INSERT OR REPLACE INTO settings VALUES ('last_synced_user','"sample"')""")
            for name in ('demo','private'):
                raw = item(1, title=name, html_url=f'https://github.com/sample/{name}/pull/1', pull_request={})
                task = app.normalize_gh(raw, 'author')
                app.merge_gh_task(con, task, 'author', app.utcnow(), 'sample')
                app.merge_gh_task(con, task, 'review', app.utcnow(), 'sample')
        self.client.graphql.return_value = {'data':{'r0':{'visibility':'PUBLIC'}, 'r1':{'visibility':'PRIVATE'}}}
        self.client.search.side_effect = RuntimeError()
        for view in ('prs', 'attention', 'priorities'):
            text = self.ask(query(view))
            self.assertIn('sample/demo', text)
            self.assertNotIn('sample/private', text)
            self.assertIn('incomplete', text)
        self.assertNotIn('sample/demo', self.ask(query('priorities', dates=(date(2025,1,1),)*2)))
        with app.db_conn() as con:
            con.execute("UPDATE settings SET value=? WHERE key='last_synced_user'", (json.dumps('different'),))
        self.client.get.return_value = {'login':'different'}
        self.assertNotIn('sample/demo', self.ask(query()))

    def test_stale_readiness_does_not_create_blockers(self):
        snap = dict(data={'state':'OPEN', 'checks':{'status':'failed'}},
                    checked_at=datetime.now(timezone.utc).isoformat())
        self.assertEqual(work.blockers(snap, None), ['Checks failed'])
        self.assertFalse(work.blockers(dict(snap, checked_at='2020-01-01T00:00:00Z'), None))
        self.assertFalse(work.blockers(dict(snap, unavailable=True), None))

    def test_snapshot_starter_uses_only_attached_group_and_no_model(self):
        row = dict(repo='sample/demo', title='Draft', url=item(1)['html_url'], pr=True, draft=True, labels=[])
        data = dict(starter='prs', coverage='Saved snapshot', groups={'prs':[row], 'reviews':[dict(row,title='Hidden')]})
        workspace = Mock()
        with patch.object(self.ai, 'complete') as model:
            result = self.ai.chat(dict(self.payload, context=json.dumps(data), context_only=True, work_snapshot=True),
                                  today=TODAY, zone=ZONE, workspace=workspace)
        workspace.assert_not_called()
        model.assert_not_called()
        self.assertIn('**Draft**', result['reply'])
        self.assertNotIn('Hidden', result['reply'])

    def test_qwen_download_uses_only_fixed_local_endpoint_and_preserves_default(self):
        for invalid in ('compatible','qwen:latest',None,{}):
            with self.assertRaises(assistant.AIError):
                self.ai.download_model(invalid)
        with patch.object(assistant,'upstream',return_value=io.BytesIO(b'{"status":"success"}\n')) as post:
            self.ai._pull('qwen')
            post.assert_called_once_with('http://127.0.0.1:11434/api/pull', local=True, timeout=120,
                                         body={'model':'qwen3:8b','stream':True})
        self.assertEqual(self.ai.settings()['provider'], 'nemotron')
        self.assertEqual(self.ai.configure({'provider':'qwen'})['provider'],'qwen')
        with patch.object(assistant, 'json_response',return_value={'message':{'content':'{"view":"prs"}'}}) as post:
            self.ai.chat(dict(self.payload, provider='qwen'), workspace=lambda *_:'No results', today=TODAY)
            body = post.call_args.kwargs['body']
            self.assertEqual(body['model'], 'qwen3:8b')
            self.assertEqual(body['format'], work.SCHEMA)
