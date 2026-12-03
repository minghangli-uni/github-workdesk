# Contributing

Thanks for considering a contribution to GitHub Workdesk.

1. Check existing issues and the [roadmap](ROADMAP.md) before proposing a large feature.
2. Keep GitHub interactions read-only by default and preserve local notes across synchronization.
3. Use fictional data in tests, screenshots, logs, and examples. Never commit GitHub tokens, local databases, or private repository metadata.
4. Run `python3 -m unittest discover -s tests -v` before submitting a PR.
5. Write your issue/PR description in English and explain the change, test coverage, and any new permissions.

The core app uses the Python standard library and vanilla JavaScript, with no required build step. Prefer keeping the local install straightforward.

The Python implementation lives in `src/workdesk/`. The root `app.py` and `cloud.py` are launchers for the local and hosted modes. Browser assets live in `static/`, and development utilities live in `scripts/`.

## CI and coverage

The platform checks run the same local smoke test on Windows, macOS, and Linux
with Python 3.12. Run it with `python3 -m unittest discover -s tests -p smoke_local.py -v`.

GitHub Actions runs the Python and JavaScript tests and builds the optional hosted container on pushes and pull requests. The hosted job measures Python branch coverage and includes the report in its run summary and the `python-coverage` artifact. The README shows the coverage published for the current `main` commit. GitHub Actions supplies its own repository token for that update.
