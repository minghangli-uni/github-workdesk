"""Share GitHub's retry deadline between the server and background jobs."""

from contextlib import closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import time


MESSAGE = 'GitHub temporarily rate-limited requests. Saved work was preserved.'


def init_db(con):
    con.execute('''CREATE TABLE IF NOT EXISTS github_cooldown (
        id INTEGER PRIMARY KEY CHECK(id=1), until INTEGER NOT NULL, strikes INTEGER NOT NULL
    )''')


def deadline(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def active(con):
    row = con.execute('SELECT until FROM github_cooldown WHERE id=1 AND until>?', (time.time(),)).fetchone()
    return deadline(row[0]) if row else None


class SearchPacer:
    """Spread one sync's search pages over the remaining GitHub search window."""

    def __init__(self):
        self.next_search = 0

    def wait(self):
        delay = self.next_search - time.monotonic()
        if delay > 0:
            time.sleep(delay)

    def update(self, headers):
        delay = 1.0
        try:
            remaining = int(headers.get('X-RateLimit-Remaining', ''))
            window = int(headers.get('X-RateLimit-Reset', '')) + 1 - time.time()
            if 0 < window <= 65 and remaining >= 0:
                delay = max(delay, window / max(1, remaining))
        except (ValueError, TypeError):
            pass
        self.next_search = time.monotonic() + delay


def is_rate_limit(status, headers, message):
    return status == 429 or (status == 403 and (
        headers.get('Retry-After') is not None or headers.get('X-RateLimit-Remaining') == '0'
        or 'rate limit' in str(message).casefold()))


def delay_from_headers(headers, now):
    retry = headers.get('Retry-After', '')
    try:
        seconds = int(retry)
    except ValueError:
        try:
            seconds = int(parsedate_to_datetime(retry).timestamp()) - now + 1
        except (ValueError, OverflowError, OSError):
            seconds = 0
    if headers.get('X-RateLimit-Remaining') == '0':
        try:
            seconds = max(seconds, int(headers.get('X-RateLimit-Reset', '0')) - now + 1)
        except ValueError:
            pass
    return max(0, min(86400, seconds))


class RateLimited(RuntimeError):
    def __init__(self, retry_at):
        super().__init__(MESSAGE)
        self.retry_at = retry_at


class Cooldown:
    def __init__(self, db_conn):
        self.db_conn = db_conn

    def check(self):
        with closing(self.db_conn()) as con:
            retry_at = active(con)
        if retry_at:
            raise RateLimited(retry_at)

    def record(self, headers):
        now = int(time.time())
        delay = delay_from_headers(headers, now)
        with closing(self.db_conn()) as con, con:
            con.execute('BEGIN IMMEDIATE')
            old = con.execute('SELECT until,strikes FROM github_cooldown WHERE id=1').fetchone()
            until, strikes = old or (0, 0)
            if until <= now:
                strikes = min(strikes + 1, 7) if until > now - 3600 else 1
                until = now + (delay or min(3600, 60 * 2 ** (strikes - 1)))
            else:
                until = max(until, now + delay)
            con.execute('INSERT OR REPLACE INTO github_cooldown VALUES (1,?,?)', (until, strikes))
        return RateLimited(deadline(until))
