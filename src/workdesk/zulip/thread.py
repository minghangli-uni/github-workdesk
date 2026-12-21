"""Resolve a user-supplied Zulip permalink on the connected organization."""

from dataclasses import dataclass
import json
import re
from urllib.parse import urlsplit

from . import reader


@dataclass(frozen=True)
class ThreadLink:
    site: str
    anchor: int
    channel: int | None = None
    participants: tuple[int, ...] = ()


def user_link(text):
    """Keep the numeric anchor. Encoded topic names and channel slugs can change."""
    links = set()
    for raw in re.findall(r'https://[^\s<>"\x60()\[\]\u3002\uff0c\uff1f\uff01]+', text):
        try:
            url = urlsplit(raw.rstrip('.,;:!?}*'))
            if url.path not in ('', '/') or url.query or not url.fragment.startswith('narrow/'):
                continue
            site = reader.site_origin('https://' + url.netloc)
            parts = url.fragment.split('/')[1:]
            if not re.fullmatch(r'[1-9][0-9]{0,15}', parts[-1]):
                continue
            anchor = int(parts[-1])
            if not reader.message_id(anchor):
                continue
            if len(parts) == 2 and parts[0] in ('id', 'with'):
                links.add(ThreadLink(site, anchor))
            elif (len(parts) == 6 and parts[0] in ('channel', 'stream')
                  and parts[2] == 'topic' and parts[4] in ('with', 'near')):
                channel = parts[1].partition('-')[0]
                if re.fullmatch(r'[1-9][0-9]{0,15}', channel):
                    links.add(ThreadLink(site, anchor, channel=int(channel)))
            elif len(parts) == 4 and parts[0] == 'dm' and parts[2] == 'near':
                ids = parts[1].partition('-')[0].split(',')
                if all(re.fullmatch(r'[1-9][0-9]{0,15}', key) for key in ids):
                    links.add(ThreadLink(site, anchor, participants=tuple(sorted(map(int, ids)))))
        except ValueError:
            continue
    return next(iter(links)) if len(links) == 1 else None


def conversation(row, user_id):
    if row.get('type') == 'stream' and reader.message_id(row.get('stream_id')) and isinstance(row.get('subject'), str):
        return row['stream_id'], row['subject']
    recipients = row.get('display_recipient')
    if row.get('type') == 'private' and isinstance(recipients, list) and recipients and all(
            isinstance(person, dict) and reader.message_id(person.get('id')) for person in recipients):
        ids = {person['id'] for person in recipients}
        return None, tuple(sorted(ids - {user_id} or ids))
    return None


def read_thread(connection, link, max_messages, budget):
    if link.site != connection['site']:
        raise reader.ZulipError('This link belongs to a different Zulip organization.')
    narrow = [{'operator': 'with', 'operand': link.anchor}]
    rows, page = reader.fetch_messages(connection, narrow, anchor=link.anchor, before=max_messages,
                                      after=max_messages, include=True)
    anchor = next((row for row in rows if row['id'] == link.anchor), None)
    scope = conversation(anchor, connection['user_id']) if anchor else None
    if (not scope or (link.channel and scope[0] != link.channel)
            or (link.participants and scope != (None, link.participants))):
        raise reader.ZulipError('The linked Zulip message is unavailable or its conversation could not be verified.')

    partial = bool(page.get('history_limited') or not page.get('found_oldest'))
    detail = ''
    if not page.get('found_newest'):
        partial = True
        # Include the latest developments even when the permalink points to an old post.
        if scope[0] is not None:
            try:
                latest, _ = reader.fetch_messages(connection, narrow, before=max_messages // 2)
                rows = [*rows, *latest]
            except reader.ZulipError as error:
                detail = 'Could not refresh the latest replies. ' + str(error)

    verified = {row['id']: row for row in rows if conversation(row, connection['user_id']) == scope
                and isinstance(row.get('content'), str)}
    if link.anchor not in verified:
        raise reader.ZulipError('The linked Zulip message has no readable content.')
    # Keep the original question when available, the posts around the anchor
    # and the latest updates. Present the selected messages in time order.
    keys = sorted(verified)
    index = keys.index(link.anchor)
    nearby = keys[max(0, index - 2):index + 3]
    order = dict.fromkeys([link.anchor, keys[-1], keys[0], *nearby, *reversed(keys)])
    matches = []
    for key in order:
        if len(matches) == max_messages:
            break
        row = verified[key]
        item = reader.message_for_display(row, connection)
        item['from_you'] = row.get('sender_id') == connection['user_id']
        size = len(json.dumps(item, ensure_ascii=False))
        if size > budget:
            partial = True
            if key != link.anchor:
                continue
            item['content'] = item['content'][:budget // 8] + '…'
            size = len(json.dumps(item, ensure_ascii=False))
            if size > budget:
                raise reader.ZulipError('The linked message is too large to include.')
        matches.append(item)
        budget -= size
    report = {'status': 'matches', 'linked_message_id': link.anchor,
              'partial': partial or len(matches) < len(verified),
              'matches': sorted(matches, key=lambda item: item['id'])}
    if detail:
        report['detail'] = detail
    return report
