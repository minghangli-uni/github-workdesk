"""Optional private-gateway Web Push. No subscriptions in workspace backups."""
from collections import OrderedDict
from contextlib import closing
import hashlib
import os
import secrets
import sqlite3
import threading
import time


def owner_id(config, origin):
    return hashlib.sha256((config['owner'] + '\n' + origin).encode()).hexdigest()


def revoke(folder, config, origin):
    # This must work even if Tailscale is offline or optional packages were removed.
    database = folder / 'phone-push' / owner_id(config, origin) / 'cloud-identity.sqlite3'
    if database.is_file():
        with closing(sqlite3.connect(database)) as con, con:
            con.execute('DELETE FROM subscriptions')


def create(folder, config, db_conn, origin):
    from .cloud_identity import Identity
    from .cloud_push import Push
    from ..zulip.reader import Reader

    # Never reuse subscriptions across Tailscale owners or private origins.
    owner = owner_id(config, origin)
    directory = folder / 'phone-push' / owner
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / 'device.key'
    if not path.exists():
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as out:
            out.write(secrets.token_urlsafe(32))
    identity = Identity(directory, {'SECRET_KEY': path.read_text(), 'OWNER_ID': owner, 'ORIGIN': origin})
    return Push(identity, db_conn, phone=PhonePreviews(Reader(lambda: folder)))


def zulip_snapshot(con):
    # Both feeds share this bounded table. DMs can arrive after higher-ID mentions.
    rows = con.execute('''SELECT z.*, m.connection, m.enabled FROM zulip_mentions z
                          JOIN zulip_monitor m ON m.id=1 ORDER BY z.id DESC''')
    return {f"{r['connection']}:{r['id']}": r for r in rows}


def excerpt(text, limit):
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


class PhonePreviews:
    """Reuse recently fetched GitHub snippets only while a phone requests previews."""

    def __init__(self, reader):
        self.reader = reader
        self.comments = OrderedDict()
        self.lock = threading.Lock()
        self.enabled = False

    def refresh(self, enabled):
        with self.lock:
            self.enabled = enabled
            while self.comments and (not enabled or next(iter(self.comments.values()))[0] <= time.monotonic()):
                self.comments.popitem(last=False)

    def remember(self, username, comment):
        link, body = comment.get('html_url'), comment.get('body')
        if not isinstance(link, str) or not link or not isinstance(body, str):
            return
        with self.lock:
            if self.enabled:
                key = username, link.casefold()
                self.comments[key] = time.monotonic() + 300, excerpt(body, 140)
                self.comments.move_to_end(key)
                if len(self.comments) > 64:
                    self.comments.popitem(last=False)

    def github(self, items):
        item = items[0]
        activity = item['activity'].splitlines()
        title = activity[0] if activity else item['reason'].replace('_', ' ').capitalize()
        with self.lock:
            entry = self.comments.get((item['username'], item['comment_url'].casefold()))
        body = f"{excerpt(item['repo'], 70)} · {excerpt(item['title'], 90)}"
        if entry and entry[0] > time.monotonic():
            body += '\n' + entry[1]
        return {'title': 'GitHub · ' + excerpt(title, 90), 'body': body + remaining(items)}


def remaining(items):
    return f' (+{len(items) - 1} more)' if len(items) > 1 else ''


def zulip_preview(reader, items):
    item = items[0]
    location = ' › '.join(filter(None, (item['repo'], item['activity'])))
    body = excerpt(location, 100)
    try:
        connection = reader.check_connection(item['connection'])
        message = reader.message({'connection': item['connection'], 'site': connection['site'], 'id': item['id']})
        body += '\n' + excerpt(message['content'], 150)
    except (OSError, ValueError):
        # A deleted message or a temporary outage must not block the alert.
        pass
    result = {'title': 'Zulip · ' + excerpt(item['title'], 90), 'body': body + remaining(items)}
    if len(item['url']) <= 900:
        result['zulip_url'] = item['url']
    return result
