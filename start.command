#!/bin/bash
# Double-click on macOS to start GitHub Workdesk.
set -e
cd "$(dirname "$0")"
if [ -x .venv/bin/python ]; then
    exec .venv/bin/python app.py
fi
exec python3 app.py
