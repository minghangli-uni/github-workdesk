"""Optional private-gateway Web Push. No subscriptions in workspace backups."""
from contextlib import closing
import hashlib
import os
import secrets
import sqlite3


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

    # Never reuse subscriptions across Tailscale owners or private origins.
    owner = owner_id(config, origin)
    directory = folder / 'phone-push' / owner
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / 'device.key'
    if not path.exists():
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as out:
            out.write(secrets.token_urlsafe(32))
    identity = Identity(directory, {'SECRET_KEY': path.read_text(), 'OWNER_ID': owner, 'ORIGIN': origin})
    return Push(identity, db_conn, private_phone=True)
