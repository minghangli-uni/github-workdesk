# GitHub Workdesk agent guidance

## Working in this repository

- Keep the local app runnable with Python 3.10+ and `python3 app.py`. The core uses the Python standard library and vanilla JavaScript. Keep optional integrations separate from the base install.
- Backend code lives in `src/workdesk/`, browser assets in `static/`, and tests in `tests/`. The root `app.py` and `cloud.py` are the local and hosted entry points.
- Use English for source comments, built-in prompts, UI copy, and documentation. Ask AI should understand and reply to users in their language.
- Follow [CONTRIBUTING.md](CONTRIBUTING.md) for development and releases, and [SECURITY.md](SECURITY.md) for data and network boundaries.

## Code Review Rules

- Flag sync changes that can erase local tasks, notes, or saved results after a partial failure. Keep GitHub operations read-only and respect API cooldowns.
- Flag AI changes that infer the signed-in account from conversation text or expose unrelated workspace records. Use verified account identity and honor the requested repository scope and date range. Require explicit context selection before sharing private records with a provider.
- Flag hard-coded language or keyword triggers for ordinary Ask AI questions and reports. Let the model interpret the conversation and validate its structured requests on the server.
- Keep credentials, real work records, and private repository metadata out of fixtures, screenshots, logs, and examples. Use fictional data.

## Verification and commits

- Run Python tests with `python3 -m unittest discover -s tests -v`.
- Run UI logic tests with `node --test tests/test_*_ui.js`.
- Verify local startup and storage with `python3 -m unittest discover -s tests -p smoke_local.py -v`.
- For authorized commits, use the configured signing key and report the commit message. Ask the maintainer if signing requires their input. Rewrite remote history only with explicit authorization and use `--force-with-lease`.
