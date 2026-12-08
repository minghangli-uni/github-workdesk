# GitHub Workdesk

[![CI](https://github.com/minghangli-uni/github-workdesk/actions/workflows/tests.yml/badge.svg?branch=main&event=push)](https://github.com/minghangli-uni/github-workdesk/actions/workflows/tests.yml?query=branch%3Amain+event%3Apush) [![Python coverage](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fapi.github.com%2Frepos%2Fminghangli-uni%2Fgithub-workdesk%2Fcommits%2Fmain%2Fstatuses&query=%24%5B0%5D.description&label=Python%20coverage)](https://github.com/minghangli-uni/github-workdesk/actions/workflows/tests.yml?query=branch%3Amain+event%3Apush) [![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB)](#quick-start) [![MIT license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

A local dashboard for your GitHub pull requests, reviews, issues, notifications, and personal tasks. Workdesk runs in your browser and saves your workspace in a SQLite database on your computer.

[![Windows](https://github.com/minghangli-uni/github-workdesk/actions/workflows/windows.yml/badge.svg?branch=main&event=push)](https://github.com/minghangli-uni/github-workdesk/actions/workflows/windows.yml?query=branch%3Amain+event%3Apush) [![macOS](https://github.com/minghangli-uni/github-workdesk/actions/workflows/macos.yml/badge.svg?branch=main&event=push)](https://github.com/minghangli-uni/github-workdesk/actions/workflows/macos.yml?query=branch%3Amain+event%3Apush) [![Linux](https://github.com/minghangli-uni/github-workdesk/actions/workflows/linux.yml/badge.svg?branch=main&event=push)](https://github.com/minghangli-uni/github-workdesk/actions/workflows/linux.yml?query=branch%3Amain+event%3Apush)

Platform checks start the local dashboard, save a task, restart Workdesk, and verify a SQLite backup. See [optional features](#optional-features) for platform-specific setup.

[![CodeQL](https://github.com/minghangli-uni/github-workdesk/actions/workflows/codeql.yml/badge.svg?branch=main&event=push)](https://github.com/minghangli-uni/github-workdesk/actions/workflows/codeql.yml?query=branch%3Amain+event%3Apush) [![Security policy](https://img.shields.io/badge/security-policy-blue)](SECURITY.md)

## Quick start

1. **Install [Python 3.10 or newer](https://www.python.org/downloads/)**. For GitHub sync and notifications, also install [GitHub CLI](https://github.com/cli/cli#installation) or provide a GitHub token.
2. **Download the source ZIP** from [Releases](https://github.com/minghangli-uni/github-workdesk/releases), or use **Code → Download ZIP** for the current development branch. Extract it and open a terminal in the folder containing `app.py`. On Windows, open that folder in File Explorer, type `powershell` in the address bar, and press Enter.
3. **Sign in before your first sync.** Run the commands below, follow the browser prompts, and confirm that `gh auth status` shows the right account. Skip this if the correct account is already signed in or you supply a GitHub token through your environment.

   ```sh
   gh auth login --hostname github.com --git-protocol https --web
   gh auth status --hostname github.com
   ```

4. **Start Workdesk.** Run the command for your system in the same terminal.

   | System | Where | Command |
   | --- | --- | --- |
   | Windows | PowerShell | `py app.py` |
   | macOS or Linux | Terminal | `python3 app.py` |

5. **Open [http://127.0.0.1:8765](http://127.0.0.1:8765)** in your browser and click **Sync GitHub**. Keep the terminal running while you use Workdesk. You can start it and create personal tasks before signing in.

![Current Workdesk overview showing fictional pull requests, review requests, and personal tasks](docs/dashboard-demo.png)

## What you can do

- Track PRs and reviews, see CI checks and merge blockers, and follow dependencies across repositories.
- Find your contributions, including co-authored commits and submitted reviews. Turn activity into a daily or weekly Markdown report.
- Keep private notes and tasks, and check the notification inbox for mentions, replies, assignments, and review requests.

## Optional features

The base app runs on Python's standard library. Starting it creates the local workspace and backups. TypeWhisper, speech models, and other add-ons are set up separately when you want the features below.

| Feature | Setup |
| --- | --- |
| Ask AI | Choose an AI provider. The **Continue with ChatGPT** option requires a Python package. [AI setup](docs/user-guide.md#ask-ai) |
| Zulip | Read and search Zulip on your local Workdesk. [Connect a Zulip account](docs/user-guide.md#zulip) |
| Built-in dictation | On an Apple Silicon Mac, install TypeWhisper and download the Qwen3-ASR model in TypeWhisper. [Dictation setup](docs/user-guide.md#dictation-on-apple-silicon-macs) |
| Desktop alerts | Windows and Linux use browser alerts while Workdesk is open. On macOS, the floating panel and browser-tab reuse use a local helper built with Xcode Command Line Tools. [Notification setup](docs/user-guide.md#notifications) |
| iPhone access | Set up Tailscale on your Mac and iPhone, then keep the Mac running Workdesk. [iPhone setup](PHONE_ACCESS.md) |

## Saving everything locally

Workdesk reads from GitHub and keeps your tasks, notes, downloaded metadata, and automatic backups on your computer in local mode. See [backup and restore](docs/user-guide.md#saving-everything-locally) and the [security and privacy policy](SECURITY.md) for storage, network access, and private vulnerability reporting.

[Contributing](CONTRIBUTING.md) · [Roadmap](ROADMAP.md) · [Security](SECURITY.md) · [MIT License](LICENSE)
