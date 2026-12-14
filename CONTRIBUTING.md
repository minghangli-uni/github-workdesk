# Contributing

Thanks for considering a contribution to GitHub Workdesk.

1. Check existing issues and the [roadmap](ROADMAP.md) before proposing a large feature.
2. Keep GitHub interactions read-only by default and preserve local notes across synchronization.
3. Use fictional data in tests, screenshots, logs, and examples. Never commit GitHub tokens, local databases, or private repository metadata.
4. Run `python3 -m unittest discover -s tests -v` before submitting a PR.
5. Write your issue/PR description in English and explain the change, test coverage, and any new permissions.

The core app uses the Python standard library and vanilla JavaScript, with no required build step. Prefer keeping the local install straightforward.

The Python implementation lives in `src/workdesk/`. The root `app.py` and `cloud.py` launch local and hosted Workdesk. Browser assets live in `static/`, and development utilities live in `scripts/`.

| Package | Owns |
| --- | --- |
| `ai/` | Ask AI, activity reports, lookup planning, and dictation |
| `github/` | Sync, contributions, rate limits, and pull request data |
| `hosting/` | Hosted Workdesk, authentication, push, and phone access |
| `notifications/` | GitHub notifications and macOS alerts |
| `workspace/` | Local backups, work item filters, and links |
| `zulip/` | Zulip connection, message reader, and search |

## CI and coverage

The platform checks run the same local smoke test on Windows, macOS, and Linux
with Python 3.12. Run it with `python3 -m unittest discover -s tests -p smoke_local.py -v`.

GitHub Actions runs the Python and JavaScript tests and builds the optional hosted container on pushes and pull requests. The hosted job measures Python branch coverage and includes the report in its run summary and the `python-coverage` artifact. On successful default-branch runs, the `coverage/python` commit status shows the percentage and links to the report.

## Codex PR reviews

The **Codex PR review** workflow uses the standard `pull_request` event. It checks the PR author's GitHub account ID and runs only for non-draft PRs from this repository opened by `minghangli-uni`. Opening, reopening, marking a PR ready, or pushing new commits triggers the check. Codex reads the PR diff and the base commit for context and posts a comment review on the reviewed commit.

To enable it, add an OpenAI API key as the `OPENAI_API_KEY` repository secret under **Settings → Secrets and variables → Actions**. Without this secret, the eligibility check explains the skip in the run summary and both `review` and `publish` are skipped. If GitHub's Codex integration also has automatic reviews enabled for this repository, turn those off to use only this author-filtered workflow.

## Publishing a release

On GitHub, open **Actions → Release → Run workflow**, select `main`, and enter a version tag such as `v0.1.0`. The workflow checks the selected commit on Windows, macOS, and Linux, then creates the tag and publishes a release with generated notes and source downloads. Use a suffix such as `-rc.1` for a prerelease.

You can also push a version tag that points to a commit on `main`. To create a GPG-signed tag on the latest remote `main`, run:

```sh
git fetch origin main
git tag -s v0.1.0 origin/main -m "GitHub Workdesk v0.1.0"
git push origin refs/tags/v0.1.0
```

Both paths use the same workflow and its built-in GitHub token. Choose a new version for each release.
