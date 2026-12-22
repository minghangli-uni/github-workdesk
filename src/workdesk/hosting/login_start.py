"""Start the local web server at the next macOS login without opening a tab."""
import os
from pathlib import Path
import plistlib
import sys

from .. import PROJECT_ROOT

LABEL = 'local.github-workdesk.server'


def path():
    return Path.home() / 'Library' / 'LaunchAgents' / (LABEL + '.plist')


def configure(enabled, data_dir, port):
    if sys.platform != 'darwin':
        raise ValueError('Login startup is only supported on macOS.')
    target = path()
    if not enabled:
        target.unlink(missing_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    env = {'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin'}
    if os.environ.get('WORKDESK_DATA_DIR'):
        env['WORKDESK_DATA_DIR'] = str(data_dir)
    config = {
        'Label': LABEL, 'RunAtLoad': True,
        'ProgramArguments': [sys.executable, str(PROJECT_ROOT / 'app.py'), '--no-browser', '--port', str(port)],
        'WorkingDirectory': str(PROJECT_ROOT), 'EnvironmentVariables': env,
        'StandardErrorPath': str(data_dir / 'server.log'),
    }
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0), 0o600), 'wb') as out:
        plistlib.dump(config, out)
