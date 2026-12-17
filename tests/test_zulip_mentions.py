import json
import os
import tempfile
import unittest
from unittest.mock import patch

from src.workdesk import app
from src.workdesk.notifications import mac_alerts, zulip_mentions
from src.workdesk.zulip import reader


DIRECT = '<span class="user-mention" data-user-id="7">@Owner</span>'
GROUP = '<span class="user-group-mention" data-user-group-id="18">@Old name</span>'
GROUPS = {'user_groups': [
    {'id': 16, 'name': 'Models', 'members': [7]},
    {'id': 18, 'name': 'Climate team', 'members': [], 'direct_subgroup_ids': [16]},
    {'id': 20, 'name': 'Other', 'members': [8]},
]}


def message(key, content=DIRECT, **overrides):
    return {'id': key, 'sender_id': 8, 'sender_full_name': 'Example Peer', 'display_recipient': 'science',
            'subject': 'Forecasts 1.0', 'type': 'stream', 'stream_id': 19, 'flags': ['mentioned'],
            'timestamp': 1795000000 + key, 'content': content, **overrides}


def dm(key, *, sender=8, recipients=(7, 8), **overrides):
    return message(key, 'Private body', type='private', flags=[], sender_id=sender,
                   display_recipient=[{'id': user} for user in recipients], **overrides)


class TestZulipMentions(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, {'WORKDESK_DATA_DIR': folder.name})
        env.start()
        self.addCleanup(env.stop)
        app.init_db()
        self.monitor = zulip_mentions.Monitor(app.db_conn, app.ZULIP, lambda: True)
        self.login = {'site': 'https://team.example.test', 'email': 'owner@example.test', 'key': 'fixture-key'}
        self.profile = {'user_id': 7, 'full_name': 'Owner'}
        with patch.object(reader, 'get_json', return_value=self.profile):
            self.connection = app.ZULIP.connect(self.login)['connection']['id']
        clock = patch.object(zulip_mentions.time, 'time', return_value=1800000000)
        self.now = clock.start()
        self.addCleanup(clock.stop)

    def poll(self, rows, dms=(), **info):
        self.now.return_value += 60
        def respond(connection, route, params=None):
            if route == 'user_groups':
                return GROUPS
            if json.loads(params['narrow']) == zulip_mentions.DM_NARROW:
                if isinstance(dms, Exception):
                    raise dms
                return {'messages': list(dms)}
            return {'messages': rows, **info}
        with patch.object(reader, 'get_json', side_effect=respond) as api:
            self.monitor.poll()
        return api

    def test_quiet_baseline_and_one_card_per_message_across_processes(self):
        initial = self.poll([message(3)])
        query = initial.call_args_list[0].args[2]
        self.assertEqual(json.loads(query['narrow']), [{'operator': 'is', 'operand': 'mentioned'}])
        self.assertEqual(query['anchor'], 'newest')
        self.assertEqual(query['apply_markdown'], 'true')
        self.assertEqual(self.monitor.snapshot()['items'], [])
        group = message(5, GROUP + GROUP.replace('"18"', '"20"') + 'private body')
        api = self.poll([message(3), message(4), group, group, message(6, DIRECT + GROUP),
                         message(7, flags=['read']), message(8, sender_id=7)])
        self.assertEqual(api.call_args_list[0].args[2]['anchor'], 3)
        self.assertEqual(api.call_count, 3)
        self.assertEqual(api.call_args_list[1].args[1], 'user_groups')
        snapshot = self.monitor.snapshot()
        both, team, direct = snapshot['items']
        self.assertEqual([row['reason'] for row in snapshot['items']], ['zulip_both', 'zulip_team', 'zulip_direct'])
        self.assertEqual(both['title'], 'Example Peer mentioned you and @Climate team')
        self.assertEqual(team['title'], 'Example Peer mentioned @Climate team')
        self.assertEqual(direct['title'], 'Example Peer mentioned you')
        self.assertEqual((team['repo'], team['activity']), ('#science', 'Forecasts 1.0'))
        self.assertEqual(team['url'], 'https://team.example.test/#narrow/channel/19/topic/Forecasts.201.2E0/near/5')
        self.assertNotIn('private body', json.dumps(snapshot))
        self.assertNotIn('fixture-key', json.dumps(snapshot))
        self.assertEqual(app.NOTIFICATIONS.snapshot()['items'], [])
        with patch.object(reader, 'get_json') as get:
            zulip_mentions.Monitor(app.db_conn, app.ZULIP, lambda: True).poll()
            get.assert_not_called()
        self.poll([group, message(8)])
        with app.db_conn() as con:
            cards = list(con.execute('SELECT kind,reason,title FROM visible_mac_alerts'))
            self.assertEqual(len(cards), 3)
            self.assertTrue(all(row['kind'] == 'Zulip' for row in cards))
        self.monitor.mark_read({'connection': self.connection, 'ids': [5]})
        self.assertEqual([i['unread'] for i in self.monitor.snapshot()['items']], [1, 0, 1])

    def test_one_to_one_messages_without_mentions_alert_once_and_keep_content_private(self):
        initial = self.poll([message(90)], [dm(10)])
        query = initial.call_args_list[1].args[2]
        self.assertEqual(query['anchor'], 'newest')
        self.assertEqual(json.loads(query['narrow']), [
            {'operator': 'is', 'operand': 'private'}, {'operator': 'is', 'operand': 'mentioned', 'negated': True}])
        self.assertEqual(self.monitor.snapshot()['items'], [])
        tagged = message(91, type='private', display_recipient=[{'id': 7}, {'id': 8}])
        rows = [dm(10), dm(11), dm(11), dm(12, sender=7), dm(13, recipients=(7, 8, 9)),
                dm(14, recipients=()), dm(15, recipients=(9,)), message(16, flags=[])]
        api = self.poll([tagged], rows)
        self.assertEqual([call.args[2]['anchor'] for call in api.call_args_list], [90, 10])
        snapshot = self.monitor.snapshot()
        mention, direct = snapshot['items']
        self.assertEqual(mention['reason'], 'zulip_direct')
        self.assertEqual((direct['id'], direct['reason'], direct['repo']), (11, 'zulip_dm', '1:1 DM'))
        self.assertEqual(direct['title'], 'Example Peer sent you a message')
        self.assertTrue(direct['url'].endswith('/dm/8/near/11'))
        self.assertNotIn('Private body', json.dumps(snapshot))
        self.poll([tagged], rows)
        self.monitor.mark_read({'connection': self.connection, 'ids': [91]})
        # A later edit removes the mention from the same message.
        self.poll([], [dm(91), dm(92, sender=7)])
        self.assertEqual(self.monitor.snapshot()['items'][0]['unread'], 0)
        with app.db_conn() as con:
            cards = list(con.execute('SELECT reason,detail,url,activity FROM visible_mac_alerts ORDER BY id'))
            self.assertEqual(len(cards), 2)
            self.assertEqual(tuple(cards[0]), ('zulip_dm', '1:1 DM', direct['url'], ''))

    def test_dm_upgrade_is_quiet_and_failure_does_not_block_mentions_or_lose_dms(self):
        self.poll([message(3)])
        with app.db_conn() as con:
            con.execute('ALTER TABLE zulip_monitor RENAME COLUMN dm_cursor TO old_cursor')
        app.init_db()
        self.poll([message(4)], [dm(12)])
        self.assertEqual([i['id'] for i in self.monitor.snapshot()['items']], [4])
        self.poll([message(5)], reader.ZulipError('Timed out', 504))
        state = self.monitor.snapshot()
        self.assertEqual((state['latest'], state['dm_latest'], state['error']), (5, 12, 'Timed out'))
        with app.db_conn() as con:
            mac_alerts.set_focus(con, True)
        self.poll([], [dm(13)])
        self.assertIsNone(self.monitor.snapshot()['error'])
        self.assertEqual([i['id'] for i in self.monitor.snapshot()['items']], [13, 5, 4])
        with app.db_conn() as con:
            self.assertEqual(mac_alerts.focus_status(con)['queued'], 1)
            mac_alerts.set_focus(con, False)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM visible_mac_alerts WHERE reason='zulip_dm'").fetchone()[0], 1)
        self.monitor.settings({'connection': self.connection, 'enabled': False})
        self.assertEqual(self.poll([], [dm(14)]).call_count, 0)
        self.monitor.settings({'connection': self.connection, 'enabled': True})
        self.poll([], [dm(15)])
        self.assertEqual([i['id'] for i in self.monitor.snapshot()['items']], [13, 5, 4])

    def test_broadcast_scope_comes_from_flags_and_alias_from_rendered_mention(self):
        self.poll([])
        channel = ['stream_wildcard_mentioned', 'wildcard_mentioned']
        topic = ['topic_wildcard_mentioned', 'wildcard_mentioned']
        tag = '<span class="user-mention channel-wildcard-mention" data-user-id="*">@{}</span>'
        self.poll([
            message(1, tag.format('everyone'), flags=channel),
            message(2, tag.format('all'), flags=['wildcard_mentioned']),
            message(3, tag.format('channel') + GROUP, flags=channel),
            message(4, 'Text about @everyone and @topic', flags=topic),
            message(5, DIRECT + GROUP + tag.format('all'), flags=channel + ['mentioned']),
            message(6, tag.format('channel'), flags=['read']),
            message(7, tag.format('all'), flags=channel, sender_id=7),
            message(8, DIRECT + tag.format('channel'), flags=['mentioned']),
            message(9, '@everyone', flags=['stream_wildcard_mentioned']),
        ])
        items = self.monitor.snapshot()['items']
        self.assertEqual([(i['reason'], i['title'].removeprefix('Example Peer mentioned ')) for i in reversed(items)], [
            ('zulip_channel', '@everyone'), ('zulip_channel', '@all'), ('zulip_channel', '@channel'),
            ('zulip_topic', '@topic'), ('zulip_both', 'you, @Climate team and @all'),
            ('zulip_direct', 'you'), ('zulip_channel', '@channel'),
        ])
        with app.db_conn() as con:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM visible_mac_alerts').fetchone()[0], len(items))

    def test_personal_mentions_distinguish_private_participants_from_channels(self):
        self.poll([])
        owner = {'id': 7, 'full_name': 'Owner'}
        peer = {'id': 8, 'full_name': 'Example Peer'}
        other = {'id': 9, 'full_name': 'Example Peer'}
        self.poll([
            message(1),
            message(2, type='private', display_recipient=[owner, peer]),
            message(3, type='private', display_recipient=[owner, peer, other]),
            message(4, type='private', display_recipient=[peer, other]),
            message(5, type='private', display_recipient=[]),
        ])
        items = self.monitor.snapshot()['items']
        self.assertEqual([i['repo'] for i in reversed(items)],
                         ['#science', '1:1 DM', 'Group DM', 'Group DM', 'Private chat'])
        self.assertTrue(all(i['reason'] == 'zulip_direct' for i in items))
        self.assertTrue(items[-2]['url'].endswith('/dm/8/near/2'))
        self.assertEqual(items[-2]['activity'], '')
        with app.db_conn() as con:
            labels = con.execute("SELECT detail FROM visible_mac_alerts ORDER BY updated_at DESC")
            self.assertEqual([r[0] for r in labels], [i['repo'] for i in items])

    def test_focus_group_dm_and_disconnect_isolate_alerts(self):
        self.poll([])
        with app.db_conn() as con:
            mac_alerts.set_focus(con, True)
        participants = [{'id': 7, 'full_name': 'Owner'}, {'id': 9, 'full_name': 'Sam'},
                        {'id': 8, 'full_name': 'Example Peer'}]
        self.poll([message(9, type='private', display_recipient=participants)])
        item, = self.monitor.snapshot()['items']
        self.assertEqual((item['repo'], item['activity']), ('Group DM', 'Sam, Example Peer'))
        self.assertTrue(item['url'].endswith('/dm/8,9/near/9'))
        with app.db_conn() as con:
            self.assertEqual(mac_alerts.focus_status(con), {'enabled': True, 'queued': 1})
            self.assertIsNone(con.execute('SELECT id FROM visible_mac_alerts').fetchone())
            mac_alerts.set_focus(con, False)
            self.assertEqual(con.execute('SELECT url FROM visible_mac_alerts').fetchone()[0], item['url'])
            mac_alerts.enqueue_check_warning(con, True, '2026-01-01T00:00:00Z')
        self.monitor.disconnect({'connection': self.connection})
        self.assertEqual(self.monitor.snapshot()['items'], [])
        with app.db_conn() as con:
            self.assertEqual([r[0] for r in con.execute('SELECT reason FROM mac_alerts')], ['notification_check_failed'])
        with patch.object(reader, 'get_json') as get:
            self.monitor.poll()
            get.assert_not_called()

    def test_retry_keeps_cursor_and_pause_restarts_quietly(self):
        self.poll([message(1)])
        self.now.return_value += 60
        with patch.object(reader, 'get_json', side_effect=reader.ZulipError('Slow down', 429)):
            self.monitor.poll()
        self.assertEqual(self.monitor.snapshot()['error'], 'Slow down')
        self.assertEqual(self.poll([message(2)]).call_count, 0)
        self.now.return_value += 300
        with app.db_conn() as con:
            con.execute("UPDATE settings SET value='false' WHERE key='desktop_notifications'")
        self.assertEqual(self.poll([message(2)]).call_args_list[0].args[2]['anchor'], 1)
        self.assertIsNone(self.monitor.snapshot()['error'])
        with app.db_conn() as con:
            self.assertIsNone(con.execute('SELECT * FROM mac_alerts').fetchone())
        self.monitor.settings({'connection': self.connection, 'enabled': False})
        self.assertEqual(self.poll([message(3)]).call_count, 0)
        self.monitor.settings({'connection': self.connection, 'enabled': True})
        self.poll([message(4)])
        self.assertEqual([i['id'] for i in self.monitor.snapshot()['items']], [2])

    def test_connection_change_during_request_does_not_publish(self):
        self.poll([])
        self.now.return_value += 60

        def disconnect(*args):
            self.monitor.disconnect({'connection': self.connection})
            return {'messages': [message(5)]}

        with patch.object(reader, 'get_json', side_effect=disconnect):
            self.monitor.poll()
        self.assertEqual(self.monitor.snapshot()['items'], [])
        with app.db_conn() as con:
            self.assertIsNone(con.execute('SELECT * FROM mac_alerts').fetchone())
