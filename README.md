# GitHub Workdesk

**A local-first, open-source dashboard for managing your GitHub pull requests, requested reviews, issues, and personal to-dos.** Runs in your browser; your notes and synced metadata stay on your own machine. No hosted Workdesk account, Python dependencies, or server subscription required.

![GitHub Workdesk demo with fictional data](docs/dashboard-demo.png)

## Install on Mac or iPhone

On Mac, start `start.command`, open `http://127.0.0.1:8765` in Safari and use
**File → Add to Dock** (macOS Sonoma or later). Keep Workdesk running.

For iPhone, open **Settings → Connect to your Mac** in Workdesk. Set up Tailscale
on both devices, enable private access, and open the displayed HTTPS address in
Safari → **Share → Add to Home Screen**. The Mac must stay awake and connected;
all saved work stays on your Mac. [Setup and troubleshooting](PHONE_ACCESS.md).
Closed-app iPhone push alerts are not enabled by this connection.

## What it does

- **PR tracking:** authored open and draft PRs, and recently closed or merged PRs.
- **Next action:** filter My pull requests and My reviews by work that needs your attention, approvals, CI, or merge readiness. Expand a PR to see its last synced checks, links to unresolved review discussions, and merge blockers GitHub reports.
- **Depends on:** in a PR's Next action details, add upstream GitHub PR links from any repository. Sync GitHub to check which dependencies are open, merged, or closed without merging. Dependencies are saved in your Workdesk.
- **My contributions:** active and historical PRs, authored/co-authored commits, submitted reviews, contribution evidence, private notes, and followed PR updates.
- **Review queue:** requests for your review; removed requests are not automatically assumed to have been reviewed.
- **Weekly Work Report:** in Daily Work, select This week or Last week for a Monday–Sunday report in your workspace time zone and selected daily hours. Work items stay together in date order, with a status marker for each. Under Review lists pending requests dated within the range. Awaiting Reviewer lists newly opened PRs that require approval and have no pending reviewer. Copy Markdown also includes your review queue and current cross-repository blockers.
- **Workspace time zone:** search by country or city in Settings. The offline picker groups capitals and representative cities by region. City names come from [GeoNames (CC BY 4.0)](https://www.geonames.org/export/), and time-zone identifiers come from the [IANA Time Zone Database](https://www.iana.org/time-zones).
- **Issues:** assigned issues and issues you created.
- **Personal tasks:** title, priority, due date, notes, links, completion status and history, independent of GitHub.
- **Roles and status:** separate role badges backed by contribution evidence, with purple Merged, red Closed without merge, green Open and grey Draft badges across the work table and contributions. A removed review request never implies a submitted review.
- **Filters:** repository, text, time range, role and precise status. Choices are saved in the Workdesk database separately for each view; Reset filters restores that view’s defaults.
- **Activity:** timestamped task updates and work-count snapshots.
- **Appearance:** choose Follow System or one of 22 light and dark palettes from **Theme** beside the notification bell or in Settings. Your choice is saved with your Workdesk data and included in backups.
- **Local backups:** daily automatic snapshots, a “Save backup on this Mac” button, and JSON/CSV/SQLite downloads.
- **Notifications:** a local inbox for mentions, replies, assignments, and review requests; automatic checks every minute, unread badges, and desktop alerts. Optional macOS background checks continue after closing Workdesk.
- **Reminders:** optional macOS scheduled daily sync and desktop notification (Linux/Windows users can sync manually or schedule the CLI command themselves).

GitHub operations are **read-only**. You can edit your own tasks and local tracking notes; Workdesk will not post comments, edit issues, merge PRs, or change repositories.

## Requirements

- Python 3.10 or newer (standard library for Workdesk and API-key connections)
- A GitHub account and network connection for GitHub synchronization
- [GitHub CLI (`gh`)](https://cli.github.com/) signed in with `gh auth login` **or** a suitable `GH_TOKEN` / `GITHUB_TOKEN` environment variable

## Install and start

```bash
git clone https://github.com/YOUR_USERNAME/github-workdesk.git
cd github-workdesk
python3 app.py
```

Or download the source ZIP and run `python3 app.py` from its folder. On macOS, you can also double-click `start.command` (after approving the file in macOS if prompted). The app opens **http://127.0.0.1:8765**.

### Workdesk AI

Open **Ask AI** in the bottom-right corner of local Workdesk. Connect with your ChatGPT plan, an OpenAI or Claude API key, or an Ollama or OpenAI-compatible server. For Ollama, use `http://127.0.0.1:11434/v1` and enter the name of a model installed on that server. For another compatible provider, enter its API base URL and model ID.

To enable ChatGPT sign-in, install the optional OAuth dependency in a virtual environment. Restart using `start.command` on macOS or the environment's Python, then choose **Continue with ChatGPT** and select a model.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-ai.txt
.venv/bin/python app.py
```

Ask a free-form question or choose a starter for a recap, pull request overview, notifications, or annual report. **Workdesk context** is off in a new chat. Select the sources and dates you want to attach. Attachments contain selected titles, statuses, timestamps, and links. Open pull requests and issues reflect current state. When the attachment reaches its size limit, Workdesk includes record counts and as many recent rows as fit.

Direct requests such as “Add draft release notes to today’s work” or “帮我记一下今天的工作：跑 4K 基准” create a Daily Work item and save a confirmation in the chat. Workdesk uses the workspace time zone and searches GitHub using keywords from the item title. When it finds a clear issue or PR match, it adds the link to the item.

For meeting notes, select **Extract work items** and enter the GitHub handle used for you in the notes. Paste the notes and choose **Extract**. Review the individual actions, edit their titles, statuses and shared date, then choose **Add selected to Daily Work**. Entries are saved as local work items with any matching GitHub links from the notes.

Messages with Markdown formatting open in a rendered view, with an option to view the original Markdown. **Copy request** and **Copy response** copy the original message text.

On an Apple Silicon Mac, **Dictate** in the Ask AI composer records through your browser and sends audio to the running TypeWhisper app on the same Mac. Install [TypeWhisper](https://www.typewhisper.com/en/docs/mac/installation/) and enable its [local API Server](https://www.typewhisper.com/en/docs/mac/api/) with **Require API Token** on. In the [Qwen3 ASR add-on](https://www.typewhisper.com/en/addons/qwen3-asr/macos/), download and load **Qwen3-ASR 1.7B (6-bit)** for Macs with at least 16 GB of memory, or **Qwen3-ASR 0.6B (6-bit)** for Macs with less memory. Both models run locally without API fees. Workdesk prefers 1.7B when it is downloaded and shows the active model while recording.

Allow the Workdesk page to use your microphone the first time you dictate. Live audio bars and a timer appear during up to ten minutes of continuous recording. Workdesk transcribes segments of at most one minute as you record. Select **Stop recording** or let the timer reach the limit to finish and add the combined transcript to your draft. If a segment fails, you can retry it or use the available text. Workdesk sends only the edited draft to the chat provider when you select **Send**.

API keys, ChatGPT credentials and saved chats live in a separate owner-only SQLite file on this computer, outside Workdesk exports and backups. Use **History** to reopen chats and **New chat** to start with a blank conversation. Successful chat messages and replies are saved automatically. Work-item extraction previews are temporary. Sending a message shares recent conversation turns and selected context with the connected provider. ChatGPT usage is managed in [ChatGPT settings](https://chatgpt.com/settings/usage).

1. Sign in to your own GitHub account with `gh auth login` (skip this if an authorized token is already in your environment).
2. Click **Sync GitHub**. Your GitHub username is detected automatically. No code edits are needed.
3. Use **Settings & backup** to optionally pin a GitHub username, set focus organizations, choose your preferred theme, and configure history lookback.
4. Create local tasks with **New task**. GitHub sync does not overwrite your private notes or local priorities.

When **Focus organizations** is empty, the app shows work from *all* accessible repositories. To narrow the list, enter an organization or repository owner in Settings, then select the **Focus organizations** filter. GitHub access is limited by your authenticated account permissions; private repositories require appropriate authorization and, when necessary, organization SSO approval.

## Command-line commands

```bash
python3 app.py                   # local web UI
python3 app.py --port 8799       # custom port
python3 app.py check-notifications  # one notification check (respects the next allowed poll time)
python3 app.py install-notifications  # macOS: check even when Workdesk is closed
python3 app.py remove-notifications   # macOS: remove background checks
python3 app.py backup            # save a complete backup in your local data folder
python3 app.py sync              # one-time GitHub sync
python3 app.py sync --notify     # sync and notify (macOS)
python3 app.py install-reminder --time 09:00  # macOS only
python3 app.py remove-reminder   # macOS only
python3 -m unittest discover -s tests -v
node --test tests/test_*_ui.js  # contributor UI tests; Node 18+
```

The macOS scheduled sync runs while you're logged in and the system executes the LaunchAgent. It does not require the browser page to stay open. On other operating systems, notification checks run with the Workdesk server; browser desktop alerts require permission and an open Workdesk tab. The daily summary and background scheduling are macOS-only.

## My contributions

Open **My contributions** after **Sync GitHub**. **Active** shows open PRs you helped with; **History** contains merged/closed PRs and standalone commits. Filter by repository, role, PR status or your contribution date; sort by the latest PR activity or your own latest contribution. Discussion-only participation is optional. A review request alone does not count as a submitted review. Verified roles also appear on matching PR rows in the main work table. Contribution-only PRs remain in My contributions. Choosing Merged or Closed without merge switches the contributions view to History; choosing Open or Draft switches to Active.

Expand **Your contribution** to see the exact commit/review links behind each badge and add private notes. **PR author**, **Code contributor**, **Co-author**, **Committer** and **Reviewer** describe distinct kinds of involvement. Co-author credits match email addresses in trailing `Co-authored-by` metadata; names alone are not used. Previously recorded evidence is retained and labelled if later removed by a force-push or review deletion. “Reviewed” reflects a current-head approval, not a guarantee that all merge requirements are satisfied.

Discovery combines authored/reviewed/commented PR searches, default-branch commit searches and commit-to-PR associations. Because [GitHub commit search only covers default branches](https://docs.github.com/en/search-github/searching-on-github/searching-commits), Workdesk also scans open PRs in discovered repositories. **Settings → Contribution discovery** accepts extra `owner/repository` entries for shared work elsewhere, plus your older/alternate commit emails. Verified GitHub emails are used when existing credentials permit access; no additional permission is requested automatically. The configured history window controls initial historical discovery; saved evidence remains available afterward.

A sync checks up to 30 repositories for open PRs, 200 candidate PRs and 500 API requests; explicit extra repositories are prioritised. Commit-to-PR association checks are limited to 100 commits or a smaller available request budget. Search results, API errors and GitHub's 250-commit PR endpoint limit may leave gaps. **Discovery coverage** separates coverage notes from requests that failed; previously saved work and private notes are preserved. Optional email access and scan limits produce an informational **Synced with limited contribution coverage** notice. Timeouts, authentication failures and other failed requests appear under **Requests to retry**, with a Retry sync action. All reasons are available in the expanded report. Existing saved sync reports are reclassified when upgrading; genuine failures are retained. CLI sync exits successfully for coverage-only limits. The section is a record of discovered contributions, not an exhaustive GitHub contribution audit.

**Follow updates** tracks a PR through the notification watcher even when GitHub does not send you a participating thread. It checks the PR's latest activity timestamp while automatic notification checks run, and sends updates to the same local inbox and desktop alert system. Up to 50 PRs can be followed. It does not subscribe you on GitHub. Notes, follow preferences, evidence and discovery state are included in local JSON/SQLite backups and separated by GitHub account.

## Notifications

Automatic notification checks are enabled by default while the Workdesk server runs. Open **Notifications** to see your inbox, or **Settings & backup → Notifications** to pause checks, change the interval, or disable desktop alerts. The first successful check imports existing unread threads quietly; later new or updated threads trigger an alert. Read status in Workdesk is local and never changes GitHub. Repository filters on the work queue do not hide notifications.

The watcher uses GitHub's participating notifications: mentions (including team mentions), replies in conversations you participate in, assignments, and review requests. “Messages” means GitHub discussion/comment activity reported by this feed, not email, chat, or direct messages. Threads combine multiple updates between checks; the inbox and Mac alerts open the comment GitHub identifies for the notification when available. Review requests and updates without a comment link open the conversation. Delivery depends on your GitHub notification subscriptions and access. It is polling, not instant push: normally about a minute while awake and online, plus any GitHub delivery delay. GitHub's `X-Poll-Interval` and rate-limit backoff may extend this. The inbox shows the last successful check and how many new alerts that check found. Errors and overdue checks appear on the dashboard, and an active Mac desktop alert setting also shows a persistent warning when a check fails. Select **Check GitHub notifications** in the inbox to request a one-time check. Automatic and manual checks honour GitHub’s minimum polling interval and rate limits.

GitHub's [Notifications API](https://docs.github.com/en/rest/activity/notifications) requires a classic token with `notifications` or `repo` scope and does not support fine-grained tokens. If your CLI credentials need the scope, run `gh auth refresh -h github.com -s notifications`. Private organization access may also need SSO authorization. Credentials stay in the environment or GitHub CLI credential store.

On **macOS**, desktop alerts float above other windows. Drag the header to move the panel, or drag an edge or corner to resize it. Workdesk remembers the position and any size you set. New alerts appear at the top, and each stays until you dismiss it by default. Cards show why you were notified, the repository and item number when available, and the update time. Reviewer requests, direct @mentions and team @mentions have distinct text labels, icons and colours. A review request can be addressed to you or to a team you belong to. Click the title or **Open GitHub** to open the related page, or use × to dismiss the card. Clicking a web link in the local Mac dashboard or a GitHub link in an alert brings the matching Chrome or Safari tab forward from any window. Comment links jump to the comment on that page. If the target page is missing, Workdesk opens a new tab in an existing browser window. Workdesk opens a new window only when none is open. The dashboard offers a direct link if the browser blocks this request, and the alert offers to copy the link if macOS blocks automation. Allow Workdesk Notifications to control the browser under **System Settings → Privacy & Security → Automation**. **Clear all** dismisses the cards currently shown. Dismissing a card leaves its inbox entry in place. Under **Settings & backup → Notifications → Mac alert display**, you can choose to dismiss new alerts automatically after eight seconds. The Mac needs the Xcode Command Line Tools to build the panel on first use. Select **Enable background checks** to install a per-user LaunchAgent that runs while you are logged in, even after closing the browser and server. It uses `gh auth login` credentials; environment tokens are never saved to its plist. Remove it with **Remove background checks** or `python3 app.py remove-notifications`. The foreground server continues checking until paused in notification settings.

In local Workdesk on Mac, toggle **Focus Mode** next to the date and notification bell in the shared top bar. The button is dark when on and light when off. Open alerts are hidden and new desktop alerts queue while the inbox continues to update. Turn Focus Mode off to replay the queue one card at a time, oldest first. Each replayed card has a sequence number and the original update time in your Mac’s local timezone. The latest card sits at the top of the stack.

On **Linux and Windows**, select **Allow browser alerts** and leave the tab open for desktop notifications (browser support varies). The local inbox works without browser notification permission. All platforms retain unread threads and deduplicate updates across restarts. Only the newest 200 threads are displayed at once, unread first; marking displayed threads read reveals older unread threads.

## Saving everything locally

Local mode is the default. No Render account, hosting setup or subscription is needed.
Run `python3 app.py` or double-click `start.command`.

Every successful task/note/settings save, notification update and GitHub sync writes
to your local SQLite database. Saved records remain when you close the browser,
restart Workdesk, or restart your computer. This includes the GitHub records
Workdesk has discovered, manual tasks, priorities, due dates, bookmarks, snoozes,
notes, contribution evidence/follow preferences, notification history/read status,
sync reports, activity history and appearance/discovery/notification settings.
Choose **Save** for forms; unfinished edits are not committed automatically.
An existing browser theme is migrated into the database on first load.

**Settings & backup → Saved on this Mac** shows the actual database path, the latest
backup and its folder. **Save backup on this Mac** creates a consistent copy of the
whole database directly under `backups/` in the data folder. **Open data folder**
reveals it in Finder. JSON, CSV and SQLite downloads are still available; CSV is a
task list, while SQLite contains the whole saved workspace.

Automatic backups are enabled in local mode. A backup is made at startup if no
automatic copy exists from the last 24 hours; checks continue every 10 minutes
while the local server runs. CLI sync and background notification checks also
check whether a daily backup is due. No backup job runs while the Mac is asleep
or off; it catches up when Workdesk next runs. Keep the latest seven automatic
copies; manual copies are never pruned. A backup failure is shown in Settings
and does not block ordinary saves or sync.

Backups contain Workdesk data, not GitHub credentials, repository clones, or
unsaved form edits. GitHub authentication remains in your local CLI credential
store or environment. These backups are on the same computer; copy an export
to your normal backup storage if you need protection from loss of the device.

To restore a SQLite backup, stop Workdesk and its scheduled checks, keep a copy of
the existing data folder, and use the backup as `workdesk.sqlite3` in a **new** data
folder. Start with `WORKDESK_DATA_DIR=/absolute/path/to/new-folder python3 app.py`.
Using a new folder avoids mixing an old database with leftover SQLite WAL files.
Re-enable scheduled checks for that data folder if needed. The original data stays
available until you choose to remove it.

Optional hosted code is retained separately for future use; it is not started by
local mode and no deployment is required. See [HOSTING.md](HOSTING.md) only if you
later choose to revisit hosting.

## Data and privacy

By default, Workdesk runs locally. Opening or publishing this **source repository** does not publish your GitHub work data. Local mode stores data in a per-user SQLite database:

| OS | Default database location |
| --- | --- |
| macOS | `~/Library/Application Support/GitHub Workdesk/workdesk.sqlite3` |
| Linux | `~/.local/share/github-workdesk/workdesk.sqlite3` |
| Windows | `%LOCALAPPDATA%/GitHub Workdesk/workdesk.sqlite3` |

Override with `WORKDESK_DATA_DIR=/custom/path`. Local `app.py` listens on `127.0.0.1`; do not expose that server to the internet. Optional `cloud.py` provides authenticated single-owner hosting behind HTTPS. In hosted mode, work records and encrypted GitHub credentials reside on your chosen host, and requests to GitHub originate there. Both modes use GitHub read-only. See [SECURITY.md](SECURITY.md) and [HOSTING.md](HOSTING.md).

**Migration:** If you previously used an older, individually customized release, its SQLite database may have been stored in a differently named directory. This clean public release starts with its own database to avoid mixing installations. Back up the old database before considering any manual migration.

## Publishing your own fork or copy

To create a *new* repository from a downloaded source folder, install Git and GitHub CLI, authenticate with `gh auth login`, then run:

```bash
bash publish-to-github.command --public
```

This script detects your **own** GitHub username and asks you to explicitly confirm publication. It does not contain anyone else's GitHub identity. Use `--private` instead for a private repo. If a repository already exists at the target, the script refuses to overwrite it. Standard GitHub fork/clone flows are better for an existing repository.

## Contributing and license

Suggestions, issues and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). See [ROADMAP.md](ROADMAP.md) for proposed future enhancements. Licensed under the [MIT License](LICENSE). This is an independent community project and is not affiliated with or endorsed by GitHub.
