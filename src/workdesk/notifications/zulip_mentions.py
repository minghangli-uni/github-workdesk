"""Read account-specific Zulip mentions without storing message bodies or changing read flags."""

from contextlib import closing
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
import sqlite3
import time
from uuid import uuid4

from . import mac_alerts
from ..zulip import reader


NARROW = [{'operator': 'is', 'operand': 'mentioned'}]


class Targets(HTMLParser):
    """Use Zulip's rendered IDs, including disambiguated names and renamed groups."""

    def __init__(self, html, user_id):
        super().__init__()
        self.direct = False
        self.groups = set()
        self.channel_alias = None
        self.in_wildcard = False
        self.user = str(user_id)
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.in_wildcard = False
        if tag != 'span':
            return
        fields = dict(attrs)
        classes = (fields.get('class') or '').split()
        if 'silent' in classes:
            return
        self.in_wildcard = 'user-mention' in classes and fields.get('data-user-id') == '*'
        if 'user-mention' in classes and fields.get('data-user-id') == self.user:
            self.direct = True
        if 'user-group-mention' in classes and fields.get('data-user-group-id'):
            self.groups.add(fields['data-user-group-id'])

    def handle_endtag(self, tag):
        self.in_wildcard = False

    def handle_data(self, data):
        if self.in_wildcard and data in ('@everyone', '@all', '@channel', '@stream'):
            self.channel_alias = data

    def broadcasts(self, flags):
        # Older servers only send wildcard_mentioned. Newer ones also set it for @topic.
        topic = 'topic_wildcard_mentioned' in flags
        channel = 'stream_wildcard_mentioned' in flags or ('wildcard_mentioned' in flags and not topic)
        if channel:
            yield self.channel_alias or '@channel'
        if topic:
            yield '@topic'


def memberships(connection):
    groups = reader.get_json(connection, 'user_groups').get('user_groups')
    if not isinstance(groups, list):
        raise reader.ZulipError('Zulip did not return group membership details.', 502)
    active = {g['id']: g for g in groups if not g.get('deactivated')}
    mine = {key for key, group in active.items() if connection['user_id'] in group.get('members', [])}
    # A mention of a parent group can reach a member through a nested group.
    while True:
        parents = {key for key, group in active.items() if mine.intersection(group.get('direct_subgroup_ids', []))}
        if parents <= mine:
            break
        mine.update(parents)
    return {str(key): active[key]['name'] for key in mine}


def clean(text):
    return ' '.join(text.split())[:200] if isinstance(text, str) else ''


def private_chat_label(message, user_id):
    recipients = message.get('display_recipient')
    if not isinstance(recipients, list) or not all(
            isinstance(person, dict) and reader.message_id(person.get('id')) for person in recipients):
        return 'Private chat'
    others = {person['id'] for person in recipients} - {user_id}
    if len(others) > 1:
        return 'Group DM'
    if others == {message.get('sender_id')}:
        return '1:1 DM'
    return 'Private chat'


def alerts(connection, messages):
    groups = None
    for message in messages:
        if message.get('sender_id') == connection['user_id']:
            continue
        flags = message.get('flags', [])
        targets = Targets(message['content'], connection['user_id'])
        broadcasts = list(targets.broadcasts(flags))
        if 'mentioned' in flags:
            if targets.groups and groups is None:
                groups = memberships(connection)
            teams = sorted('@' + clean(groups[key]) for key in targets.groups if groups and key in groups)
            names = (['you'] if targets.direct else []) + teams
            if targets.direct:
                reason = 'zulip_both' if teams else 'zulip_direct'
            else:
                reason = 'zulip_team' if teams else 'zulip_mention'
        elif broadcasts:
            names = []
            reason = 'zulip_topic' if broadcasts == ['@topic'] else 'zulip_channel'
        else:
            continue
        names.extend(broadcasts)
        audience = ', '.join(names[:-1]) + ' and ' + names[-1] if len(names) > 1 else ''.join(names)
        view = reader.message_for_display(message, connection)
        sender = clean(view['sender']) or 'Someone'
        location = clean(view['conversation'])
        if view['direct']:
            channel = private_chat_label(message, connection['user_id'])
            topic = location if channel == 'Group DM' else ''
        else:
            channel = '#' + location
            topic = clean(view['topic']) or 'No topic'
        yield {'id': view['id'], 'kind': 'Zulip', 'reason': reason,
               'title': sender + (' mentioned ' + audience if audience else ' · Zulip mention'),
               'activity': topic, 'repo': channel, 'url': view['url'],
               'updated_at': datetime.fromtimestamp(view['timestamp'], timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}


def init_db(con):
    con.executescript('''
        CREATE TABLE IF NOT EXISTS zulip_monitor (
            id INTEGER PRIMARY KEY CHECK(id=1), connection TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
            cursor INTEGER, next_check INTEGER NOT NULL DEFAULT 0, checked_at INTEGER, claim TEXT, error TEXT
        );
        CREATE TABLE IF NOT EXISTS zulip_mentions (
            id INTEGER PRIMARY KEY, title TEXT NOT NULL, activity TEXT NOT NULL, repo TEXT NOT NULL,
            url TEXT NOT NULL, reason TEXT NOT NULL, updated_at TEXT NOT NULL, unread INTEGER NOT NULL DEFAULT 1
        );
    ''')


def clear(con):
    con.execute('DELETE FROM zulip_monitor')
    con.execute('DELETE FROM zulip_mentions')
    con.execute("DELETE FROM mac_alerts WHERE kind='Zulip'")


class Monitor:
    def __init__(self, db_conn, zulip, mac_delivery):
        self.db_conn = db_conn
        self.zulip = zulip
        self.mac_delivery = mac_delivery

    def disconnect(self, payload):
        with closing(self.db_conn()) as con, con:
            con.execute('BEGIN IMMEDIATE')
            result = self.zulip.disconnect(payload)
            clear(con)
            return result

    def settings(self, payload):
        enabled = payload.get('enabled')
        if type(enabled) is not bool:
            raise reader.ZulipError('Choose whether to check for Zulip mentions.')
        with closing(self.db_conn()) as con, con:
            con.execute('BEGIN IMMEDIATE')
            connection = self.zulip.check_connection(payload.get('connection'))
            self.state(con, connection)
            con.execute('''UPDATE zulip_monitor SET enabled=?, cursor=NULL, claim=NULL,
                           next_check=0, error=NULL, checked_at=NULL WHERE enabled<>?''', (enabled, enabled))
        return {'enabled': enabled}

    @staticmethod
    def state(con, connection):
        state = con.execute('SELECT * FROM zulip_monitor').fetchone()
        if not state or state['connection'] != connection['id']:
            clear(con)
            con.execute('INSERT INTO zulip_monitor(id,connection) VALUES(1,?)', (connection['id'],))
            state = con.execute('SELECT * FROM zulip_monitor').fetchone()
        return state

    def poll(self):
        # The foreground app and Mac background checker can wake up at the same time.
        with closing(self.db_conn()) as con, con:
            now = int(time.time())
            due = con.execute('SELECT next_check, enabled FROM zulip_monitor').fetchone()
            if due and (not due['enabled'] or due['next_check'] > now):
                return
            if not due and not self.zulip.path.exists():
                return
            con.execute('BEGIN IMMEDIATE')
            connection = self.zulip.read()
            if not connection:
                if con.execute('SELECT 1 FROM zulip_monitor').fetchone():
                    clear(con)
                return
            state = self.state(con, connection)
            if not state['enabled'] or state['next_check'] > now:
                return
            cursor = state['cursor']
            claim = uuid4().hex
            con.execute('UPDATE zulip_monitor SET claim=?, next_check=?', (claim, now + 60))
        try:
            # Only the first check is silent. Page forward so bursts never skip earlier mentions.
            page = {'before': 1} if cursor is None else {'anchor': cursor, 'before': 0, 'after': reader.PAGE_SIZE}
            rows, info = reader.fetch_messages(connection, NARROW, rendered=True, **page)
            fresh = {row['id']: row for row in rows if row['id'] > (cursor or 0)}
            items = list(alerts(connection, fresh.values())) if cursor is not None else []
        except (reader.ZulipError, KeyError, ValueError, TypeError, OverflowError, OSError) as error:
            message = str(error) if isinstance(error, reader.ZulipError) else 'Could not process Zulip mentions.'
            delay = 300 if getattr(error, 'status', 0) in (401, 403, 429) else 60
            with closing(self.db_conn()) as con, con:
                con.execute('UPDATE zulip_monitor SET error=?,next_check=?,claim=NULL WHERE claim=?',
                            (message, int(time.time()) + delay, claim))
            return
        with closing(self.db_conn()) as con, con:
            con.execute('BEGIN IMMEDIATE')
            if not con.execute('SELECT 1 FROM zulip_monitor WHERE claim=?', (claim,)).fetchone():
                return
            self.zulip.check_connection(connection['id'])
            settings = {key: json.loads(value) for key, value in con.execute(
                "SELECT key,value FROM settings WHERE key IN ('notification_interval','desktop_notifications','desktop_alert_mode')")}
            delay = 5 if fresh and info.get('found_newest') is False else settings['notification_interval']
            checked = int(time.time())
            con.execute('''UPDATE zulip_monitor SET cursor=?,checked_at=?,next_check=?,error=NULL,claim=NULL''',
                        (max(fresh, default=cursor or 0), checked, checked + delay))
            con.executemany('''INSERT INTO zulip_mentions(id,title,activity,repo,url,reason,updated_at)
                               VALUES(:id,:title,:activity,:repo,:url,:reason,:updated_at)''', items)
            con.execute('DELETE FROM zulip_mentions WHERE id NOT IN (SELECT id FROM zulip_mentions ORDER BY id DESC LIMIT 200)')
            if items and self.mac_delivery() and settings['desktop_notifications']:
                mac_alerts.enqueue(con, items, '', settings['desktop_alert_mode'])

    def snapshot(self):
        with closing(self.db_conn()) as con, con:
            con.execute('BEGIN')
            connection = self.zulip.read()
            state = con.execute('SELECT * FROM zulip_monitor').fetchone()
            if not connection or not state or state['connection'] != connection['id']:
                return {'items': [], 'connection': None}
            return {'connection': connection['id'], 'enabled': bool(state['enabled']),
                    'checked_at': state['checked_at'], 'error': state['error'], 'latest': state['cursor'],
                    'items': [dict(row) for row in con.execute('SELECT * FROM zulip_mentions ORDER BY id DESC')]}

    def mark_read(self, payload):
        ids = payload.get('ids')
        if not isinstance(ids, list) or len(ids) > 200 or not all(map(reader.message_id, ids)):
            raise reader.ZulipError('Choose up to 200 Zulip mentions.')
        with closing(self.db_conn()) as con, con:
            con.execute('BEGIN IMMEDIATE')
            self.zulip.check_connection(payload.get('connection'))
            con.executemany('UPDATE zulip_mentions SET unread=0 WHERE id=?', [(key,) for key in ids])
        return {'ok': True}

    def check(self):
        try:
            self.poll()
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
            print('Zulip notification check failed. Verify the local connection and storage.')

    def run(self, stop):
        while not stop.is_set():
            self.check()
            stop.wait(5)
