# GitHub Workdesk user guide

Follow the [quick start](../README.md#quick-start) for first-time setup.

## Installation help

If you lose the dashboard, run the start command again with the same port. Workdesk checks the local service and reopens the running dashboard without starting another server. On Mac it first tries to bring an existing Chrome or Safari tab forward. Use `--no-browser` to print the address without opening a tab. If another application occupies the port, try `python3 app.py --port 8767` (`py app.py --port 8767` on Windows).

On Windows, use PowerShell in the folder that contains `app.py`. If your Python installation provides `python` in place of `py`, use `python app.py`. Reopen PowerShell after installing Python or GitHub CLI so it can find the new commands.

If you have Git installed, you can clone the source instead of downloading the ZIP.

```bash
git clone https://github.com/minghangli-uni/github-workdesk.git
cd github-workdesk
```

Workdesk reads a configured `GH_TOKEN` or `GITHUB_TOKEN` before consulting GitHub CLI. If your CLI session is using the wrong account, check `gh auth status --hostname github.com` and select the intended account with `gh auth switch`. Private repositories require account access and may also require organization SSO authorization.

Use **Settings & backup** to choose focus organizations, a theme, and the history window. With no focus organizations set, Workdesk shows work across accessible repositories. Create local tasks using **New task**.

The workspace time zone picker groups countries and cities by region. City names come from [GeoNames (CC BY 4.0)](https://www.geonames.org/export/) and time-zone identifiers come from the [IANA Time Zone Database](https://www.iana.org/time-zones).

## Mac and phone shortcuts

On a Mac, double-click `start.command` to start Workdesk. On macOS Sonoma or later, open Workdesk in Safari and choose **File → Add to Dock** for a shortcut.

For iPhone and Android, follow the [private access guide](../PHONE_ACCESS.md). Keep the Mac awake, connected to Tailscale and running Workdesk. Enable login startup on the Mac and opt into GitHub alerts on each phone to receive system notifications even with the web app closed.

## DeskMate

For iPhone or Android, enable [phone chat and shared history](../PHONE_ACCESS.md#optional-deskmate-and-history) on the Mac after connecting a model.

New installations default to [NVIDIA Nemotron 3 Nano 4B](https://ollama.com/library/nemotron-3-nano:4b). [Qwen3 8B](https://ollama.com/library/qwen3:8b) is optional. Install and start [Ollama](https://ollama.com/download) on the Workdesk computer. In **Settings & backup → DeskMate connections**, choose either model. Select **Download** if needed (2.9 GB for Nemotron or 5.2 GB for Qwen). When it finishes, choose **Use connection**. Downloading alone keeps your current model active.

Both presets use the local Ollama service at `127.0.0.1:11434` without an API key. If the model is unavailable, DeskMate reports the error. It never switches providers automatically. Optional lookups can still contact external services.

Drag the closed DeskMate button to move it, or click it to open the chat. Drag the title bar to move the window and its top-left corner to resize it. Your browser remembers the button and window positions separately. Double-click the title bar to return to the bottom right.

Existing installations keep the selected connection. To switch, open **Settings & backup → DeskMate connections**, select a model, then choose **Use connection**. Other options include ChatGPT sign-in, OpenAI or Claude API keys and OpenAI-compatible servers. For another Ollama model, use `http://127.0.0.1:11434/v1` and enter its installed model name.

### ChatGPT sign-in

ChatGPT sign-in uses an optional Python dependency. Stop Workdesk with Ctrl+C and run the commands for your system from the folder containing `app.py`.

**macOS and Linux**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-ai.txt
.venv/bin/python app.py
```

**Windows PowerShell**

```powershell
py -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements-ai.txt
& .\.venv\Scripts\python.exe app.py
```

In Workdesk, choose **Continue with ChatGPT** and select a model.

While DeskMate is working, type or dictate another detail and choose **Add details** or press **Shift+Enter**. Workdesk combines the submitted text into one question and runs the analysis again with the original context and source permissions. An interrupted answer is discarded. Each new analysis can use additional plan or API quota. Some providers and lookups must finish the current call before the update can start. If the previous answer was already being saved, your addition is sent as a follow-up in the same chat. Unsent drafts are kept separate from the model request.

The combined question has a limit of 18,000 characters. **Extract work items** is a separate operation and needs to finish before you can submit more text.

With **Message** empty, press **↑** to recall your latest question across all saved chats, even in **New chat**. Keep pressing **↑** for older questions or use **↓** for newer ones. Moving past the newest clears the box. Pressing **↓** in an empty box starts with the oldest. Edit the text and choose **Send** when ready. Recalling a prompt does not load the old conversation or contact the model. Deleting a chat removes its prompts from recall. Older chats without individual turn times are grouped by their last update.

Type any question in **Message**, or pick an example to fill in an editable draft. **More examples** includes review requests, assigned issues and stand-up updates. Examples preselect relevant Workdesk sources. The dates and daily hours are visible above **Message**. **Auto** uses public records and applies the dates to activity, contributions, completed work and notifications unless your question specifies a period. **Daily Work** attaches your work log for those dates and hours. Open **More sources** for individual sources or combinations. Choose **Auto** to clear attachments. Attachments contain selected titles, statuses, timestamps, and links. Open pull requests and issues reflect current state. When an attachment reaches its size limit, Workdesk includes record counts and as many recent rows as fit.

For personal work lists, DeskMate uses the selected model to interpret the question. This can add a model call. Workdesk formats the counts, draft flags and linked records. Expand a repository to see its items. Authored open PRs, review requests and open issues use account-scoped public GitHub search. A date filter on these open lists applies to the opening date. Questions about activity, priorities, notifications or PR blockers use saved public records with coverage notes. Select **More sources** to use a specific snapshot, including private records when visible. Only select records you want to share with your provider. After upgrading, run **Sync GitHub** to verify the account for previously saved PRs and issues. DeskMate omits unverified roles from saved summaries.

Choose **Summarize my Daily Work** or choose **Daily Work** and type a summary request. With additional lookups off, DeskMate uses the selected dates, daily hours and workspace time zone. It counts each item once per group and separates merged PRs, closed issues and completed tasks from opening events and PRs without a confirmed merge. The summary highlights selected examples. Expand **Source records** below the answer to see the full timeline, including repeated activity on the same item.

DeskMate can look up your GitHub activity for annual reports, project recaps and follow-up questions. Ask for a few outcomes or name the integrations you want to highlight. Workdesk checks saved contributions and searches public GitHub discussions involving your verified account. It sends short topic queries to GitHub and shares public titles, links, descriptions and dated excerpts with your model. A discussion can provide context even when someone else opened it. Use **More sources** to share other saved records, such as private work or manual Daily Work entries.

For reports, DeskMate checks unclear project names against verified public repositories. It can suggest a correction for a misheard name and ask you to confirm when the intended project is unclear.

DeskMate can look up public GitHub issues, pull requests and matching comment excerpts during ordinary chat. Give it a repository name or link in your question or in a follow-up. With no repository specified, it uses your focus organizations and extra contribution repositories, or recently synced repositories when no focus organization is set. For example, ask “Find the issue about startup crashes and automatic retries in ACCESS-NRI/access-om3-configs.” The reply includes verified GitHub links and flags incomplete searches. Workdesk sends short search terms to GitHub and public matches to your model provider. Private workspace records are available through the context sources you choose to attach.

For questions like “Did anyone ask me to review a PR in this repository?”, Workdesk verifies the active GitHub account and uses its login for the search. The reply identifies the account and distinguishes formal review requests from direct @mentions. These live searches cover public PRs. Workdesk shares the verified login and matching public records with the configured AI provider.

In desktop chat, ask in your own language to log one task for today or yesterday. You can dictate, mix languages or refer to the task in your previous message. For example, say “I ran the benchmark, please log that for yesterday.” Leave **Allow Zulip search** off. If the task is unclear, give the exact title when asked.

Workdesk uses your connected model to interpret the request and makes a second model call to verify a proposed save using only your own messages and the proposed item. The title must come from your current or preceding message. Workdesk records it at 07:00 in the workspace time zone, checks GitHub for a matching issue or PR using title keywords and confirms the result in chat. A repeated title at the same time reuses the existing item. To add work without a model or GitHub search, use **Daily Work → Add Work Item**.

For meeting notes, select **Extract work items** and enter the GitHub handle used for you in the notes. Paste the notes and choose **Extract**. Review the individual actions, edit their titles, statuses and shared date, then choose **Add selected to Daily Work**. Entries are saved as local work items with any matching GitHub links from the notes.

Messages with Markdown formatting open in a rendered view, with an option to view the original Markdown. **Copy request** and **Copy response** copy the original message text. Choose **Copy chat** next to **New chat** to copy the full conversation as raw Markdown, including saved Zulip links and quotes. To copy an earlier conversation, open it from **History** first.

### Dictation on Apple Silicon Macs

**Dictate** in the DeskMate composer records through your browser and sends audio to the running TypeWhisper app on the same Mac. Install [TypeWhisper](https://www.typewhisper.com/en/docs/mac/installation/) and enable its [local API Server](https://www.typewhisper.com/en/docs/mac/api/) with **Require API Token** on. In the [Qwen3 ASR add-on](https://www.typewhisper.com/en/addons/qwen3-asr/macos/), download and load **Qwen3-ASR 1.7B (6-bit)** for Macs with at least 16 GB of memory, or **Qwen3-ASR 0.6B (6-bit)** for Macs with less memory. Both models run locally without API fees. Workdesk prefers 1.7B when it is downloaded and shows the active model while recording.

Allow the Workdesk page to use your microphone the first time you dictate. Live audio bars and a timer show up to four hours of continuous recording. Keep the Workdesk tab open and your Mac awake. You can collapse DeskMate during recording and reopen it to stop. Workdesk transcribes segments of at most one minute as you record. The browser temporarily buffers pending audio on this Mac and releases it as transcription finishes. If the buffer fills, Workdesk stops recording and processes the audio captured so far.

Select **Stop recording** or let the timer reach the limit to add the combined transcript to your draft. You can retry failed segments or use the available text. If your draft exceeds the 18,000-character chat limit, choose **Download draft** to save the full text, or shorten it before sending. Workdesk sends the edited draft to the chat provider when you choose **Send**.

API keys, ChatGPT credentials and saved chats live in a separate owner-only SQLite file on this computer, outside Workdesk exports and backups. Use **History** to reopen chats and **New chat** to start with a blank conversation. Successful chat messages and replies are saved automatically. Work-item extraction previews are temporary. Sending a message shares recent conversation turns and selected context with the connected provider. ChatGPT usage is managed in [ChatGPT settings](https://chatgpt.com/settings/usage).

To remove a conversation, choose **History → Delete** beside its title and confirm. This permanently deletes the chat and its saved Zulip quotes from the local Workdesk database. If the chat was open, the conversation clears and your unsent draft stays in the composer. Other chats, work items, original Zulip messages and any copies held by your AI provider are unaffected.

## Zulip

1. In Zulip, open **Personal settings → Account & privacy → Manage your API key** and copy your [personal API key](https://zulip.com/api/api-keys).
2. In local Workdesk, open **Settings & backup → Zulip**. Enter your organization's HTTPS address, your Zulip account email and the key, then select **Connect Zulip**.
3. Open **Zulip** in the sidebar. Browse or search your direct messages and channel history. Use **Public channel history** to search public channels beyond your personal feed, **Load older messages** to page back, or **Open in Zulip** to open the original message.

Workdesk reads one organization at a time using your existing account permissions. Zulip controls which messages and how much history are available. Viewing a message or marking an alert read in Workdesk leaves its read status in Zulip unchanged.

**Zulip alerts** are enabled when you connect. Incoming **1:1 DMs** trigger a notification even without an @mention. Group DMs and channels still require a mention or broadcast that reaches you. A DM with a mention produces one alert. The first successful check of each feed sets a starting point quietly, including when upgrading from mention-only alerts. New alerts show the sender, channel and topic or direct chat. Workdesk checks your group membership for team mentions. Channel broadcasts (`@everyone`, `@channel`, `@all`) and `@topic` appear when Zulip flags them for your account. One card lists all applicable targets, even if someone mentions you and your team alongside a broadcast. Your own messages stay quiet. Filter **Notifications → Type → Zulip** to see recent alerts. Choose **Zulip · Direct message** under **Reason** for DMs without a mention.

The **Personal** badge means someone mentioned you directly. Check the conversation label to see where it happened. **1:1 DM** is a private conversation with one other person. **Group DM** lists the other participants. **Channel** shows the channel name and topic. If Zulip provides insufficient participant details, Workdesk shows **Private chat**.

On Mac, teal cards follow your desktop alert, opacity and Focus Mode settings. **Open in Zulip** and message links for your connected organization in local Workdesk prefer the desktop app. If the app is unavailable, Workdesk opens the web link. Option-click a floating alert to use the browser directly.

If your Zulip version cannot handle external links, select the organization in Zulip first. Choose **Set Up Accessibility** on the first click, enable **Workdesk Notifications** under **System Settings → Privacy & Security → Accessibility**, then click the link again. Workdesk uses the Zulip search box to find the conversation by message ID. macOS may ask again after a helper update.

If you prefer to skip this permission or Workdesk cannot confirm the destination, choose **Copy Search**. In Zulip, press **⌘K**, paste and press **Return**. You can also choose **Open in Browser**.

Use **Settings & backup → Zulip** to pause or resume Zulip alerts. Checks follow the notification interval and run independently of GitHub sign-in. On Mac the background watcher also checks Zulip. The local inbox keeps the latest 200 Zulip alerts. **Disconnect** removes the saved key, alert list and pending Zulip cards from this workspace.

**Render Markdown** in the Zulip message list is on by default. Clear it to see the original message text.

With **More sources** selected, DeskMate defaults to **Selected records only**. Open **Source records** below the answer for the dates, counts and links. The list stays in the current tab. Large attachments may include only some examples for the model, while the list retains all matching rows. To use other tools, enable **Allow additional lookups and Daily Work actions** or explicitly allow Zulip search.

**Auto lookup** shows the sources available to DeskMate. It can answer directly, look up public GitHub issues and pull requests, or check Workdesk activity. Workdesk has no general web search. **Allow Zulip search** adds a choice on desktop. Most questions use at most one lookup. Review queues and work profiles can combine GitHub and Zulip. Direct Daily Work saving pauses while this option is on.

Each new reply identifies the lookup attempted, even when there are no matches. **No new lookup** means DeskMate answered from the conversation, model knowledge or any **More sources** you attached. Turning off Zulip prevents new searches. Earlier quotes remain in the conversation.

With **Allow Zulip search** on, paste a message link from the connected organization into DeskMate. Send the link alone for a summary or add a request such as “Draft a short reply in English.” In the same chat, ask “What changed since then?” to check the discussion again. Workdesk reads up to 18 messages, including the linked message and recent replies, within the context limit. Long conversations may be partial. Replies are drafts for you to review and send. Updates are checked on request.

Once connected, turn on **Allow Zulip search** in DeskMate when you want to search your organization's chats. The switch starts off in new and reopened chats. If you ask to look up chat messages while it is off, choose **Search Zulip and retry** to search with the same question. Ask in English or Chinese, name a sender or describe the discussion without one, and ask for a summary, interpretation or exact quote. Workdesk checks a named sender against the directory and asks when the identity is unclear. For a remembered message, include the sender, channel, and gist if you know them. You can tell DeskMate when a detail such as the duration of a plan was a guess. Citations beside answers and links under **Zulip sources** show the sender and conversation. Click one to open the exact message in Zulip. Use **View Raw Markdown** below any request or source to see the exact text, and **Copy Zulip message** to copy the source text, including Markdown syntax.

To find pending reviews, ask “What needs my review across Zulip, GitHub issues and PRs?” with **Allow Zulip search** enabled. The answer shows the date range in your workspace time zone. “Recent” covers 14 calendar days including today. “Last week through this week” starts on the previous Monday. You can also give exact dates.

Workdesk checks when you or your team were asked, when you were mentioned and whether public issues and PRs are still open. It checks for later reviews, replies and new requests. With both sources enabled it also checks public GitHub links in incoming Zulip mentions and DMs, even when the wording differs from the search phrases. Each linked PR is checked separately. Expand **Other open PRs mentioned** under the reply to inspect additional PRs and their sources. These are references without a confirmed pending request. Saved chats reflect the time of the lookup. Nearby replies can help identify work already delivered. Informal requests can still need confirmation. Searches are bounded, so older or unavailable evidence may be missing. If a live check fails, **My reviews** lets you inspect saved records separately.

To build a work profile, enable **Allow Zulip search** and ask DeskMate to use GitHub and Zulip together. For example, ask for your work directions, collaborators and demonstrated skills over a specific period, with links. For another person, supply their Zulip name and GitHub `@handle` or profile URL. DeskMate can use the available source while you clarify a missing identity. A work profile draws on public GitHub activity and a bounded sample of matching Zulip messages and nearby conversations. It defaults to the last 30 days and can be scoped to a date range, repository, organization or Zulip channel.

With **Allow Zulip search** enabled, all results from that bounded lookup go to the selected model, including private messages that match. Quotes displayed in a reply are saved in the local chat history. The Zulip API key stays in Workdesk.

## My contributions

Open **My contributions** after **Sync GitHub**. **Active** shows open PRs you helped with; **History** contains merged/closed PRs and standalone commits. Filter by repository, role, PR status or your contribution date; sort by the latest PR activity or your own latest contribution. Discussion-only participation is optional. A review request alone does not count as a submitted review. Verified roles also appear on matching PR rows in the main work table. Contribution-only PRs remain in My contributions. Choosing Merged or Closed without merge switches the contributions view to History; choosing Open or Draft switches to Active.

Expand **Your contribution** to see the exact commit/review links behind each badge and add private notes. **PR author**, **Code contributor**, **Co-author**, **Committer** and **Reviewer** describe distinct kinds of involvement. Co-author credits match email addresses in trailing `Co-authored-by` metadata; names alone are not used. Previously recorded evidence is retained and labelled if later removed by a force-push or review deletion. “Reviewed” reflects a current-head approval, not a guarantee that all merge requirements are satisfied.

Discovery combines authored/reviewed/commented PR searches, default-branch commit searches and commit-to-PR associations. Because [GitHub commit search only covers default branches](https://docs.github.com/en/search-github/searching-on-github/searching-commits), Workdesk also scans open PRs in discovered repositories. **Settings → Contribution discovery** accepts extra `owner/repository` entries for shared work elsewhere, plus your older/alternate commit emails. Verified GitHub emails are used when existing credentials permit access; no additional permission is requested automatically. The configured history window controls initial historical discovery; saved evidence remains available afterward.

A sync checks up to 30 repositories for open PRs, 200 candidate PRs and 500 API requests; explicit extra repositories are prioritised. Commit-to-PR association checks are limited to 100 commits or a smaller available request budget. Search results, API errors and GitHub's 250-commit PR endpoint limit may leave gaps. **Discovery coverage** separates coverage notes from requests that failed; previously saved work and private notes are preserved. Expand **GitHub synced** to see optional email access and scan limits. These notes do not require a retry. Timeouts, authentication failures and other failed requests appear under **Requests to retry**, with a Retry sync action. All reasons are available in the expanded report. Existing saved sync reports are reclassified when upgrading; genuine failures are retained. CLI sync exits successfully for coverage-only limits. The section is a record of discovered contributions, not an exhaustive GitHub contribution audit.

If one of your saved PRs disappears from a complete search for open PRs, Workdesk checks it directly. A confirmed closure or merge updates the task. If GitHub returns 404 or 410, Workdesk keeps your notes and last known state, labels the PR **PR unavailable**, and pauses direct checks. Later syncs resume checks only if the PR returns in GitHub search. You see a coverage note the first time the PR becomes unavailable. Each sync can verify up to eight newly missing PRs directly.

Workdesk spaces out search requests using the remaining GitHub search quota. It retries a temporary PR readiness timeout or gateway error once. If a lookup fails, the report identifies the affected PR or batch. Workdesk retains saved review dates and commit links when the corresponding lookup fails.

**Follow updates** tracks a PR through the notification watcher even when GitHub does not send you a participating thread. It checks the PR's latest activity timestamp while automatic notification checks run, and sends updates to the same local inbox and desktop alert system. Up to 50 PRs can be followed. It does not subscribe you on GitHub. Notes, follow preferences, evidence and discovery state are included in local JSON/SQLite backups and separated by GitHub account.

## Hide private repositories

In **Settings & backup → Sync preferences**, turn on **Hide private repositories** to show only repositories GitHub has confirmed are public. The switch applies immediately across the workspace and reloads connected views. Save unsent drafts first. Workdesk checks metadata when you enable it and during GitHub sync. Private, internal and unverified repositories stay hidden, including linked tasks, contributions, Daily Work, dependency links, inbox threads, desktop alerts and phone pushes. Retry **Sync GitHub** if public repositories are missing.

Workdesk keeps syncing and retaining records. Turn the switch off to restore the full workspace, including earlier chats, saved filters and historical totals. DeskMate uses a separate chat history and prompt recall while hiding is on. New alerts suppressed during this time remain in the inbox without being replayed as new pushes.

This is a display preference. Full JSON exports and database backups still contain hidden records. It cannot retract messages already sent to a provider or delivered to a device, or redact references in unrelated free text, public discussions or Zulip.

## Notifications

If GitHub rate-limits requests, Workdesk preserves saved data and pauses GitHub sync and notification checks until the retry time shown in the dashboard. Notification polling resumes on its normal schedule. You can start another sync once the cooldown clears.

Automatic notification checks are enabled by default while the Workdesk server runs. Open **Notifications** to see your inbox, or **Settings & backup → Notifications** to pause checks, change the interval, or disable desktop alerts. The first successful check imports existing unread threads quietly; later new or updated threads trigger an alert. Read status in Workdesk is local and never changes GitHub. Repository filters on the work queue do not hide notifications.

The watcher uses GitHub's participating notifications: mentions (including team mentions), replies in conversations you participate in, assignments, and review requests. “Messages” means GitHub discussion/comment activity reported by this feed, not email, chat, or direct messages. Threads combine multiple updates between checks; the inbox and Mac alerts open the comment GitHub identifies for the notification when available. Review requests and status changes open the conversation. Delivery depends on your GitHub notification subscriptions and access. It is polling, not instant push: normally about a minute while awake and online, plus any GitHub delivery delay. GitHub's `X-Poll-Interval` and rate-limit backoff may extend this. The inbox shows the last successful check and how many new alerts that check found. Errors and overdue checks appear on the dashboard, and an active Mac desktop alert setting also shows a persistent warning when a check fails. Select **Check GitHub notifications** in the inbox to request a one-time check. The result stays below the button, including when there are no new alerts or GitHub requires a wait. Automatic and manual checks honour GitHub’s minimum polling interval and rate limits.

Review alerts and the notification inbox show the result of that specific review, such as **Approved by**, **Changes requested by** or **Commented by**, followed by the reviewer. If GitHub omits the result, Workdesk shows **PR review by** without guessing. **Open review** opens the submitted review. The PR opener appears on a separate line when available.

For comments and inline replies, **Open comment** takes you directly to the message. When GitHub omits the link or supplies an older comment, Workdesk checks the PR timeline and recent inline replies around the notification time. If it cannot identify the message or verify a recent push for a mention, the alert opens the PR conversation.

For PR openings and updates, **Open commit** takes you to the exact revision Workdesk saw during that check. Each alert keeps its own link, including during Focus Mode. Workdesk shows the PR opener, the commit author and a separate committer when they differ. **Pushed by** appears only when GitHub confirms a push or force push to that exact revision on the source branch, including forks. Some accounts and branch activity may be unavailable. If Workdesk cannot verify a commit link, it keeps the original destination.

When GitHub provides matching activity, alerts show who opened the PR, wrote the comment or requested the review. Requests for you and requests for a team you belong to identify the recipient separately. If the details are unavailable, Workdesk still shows the alert.

GitHub's [Notifications API](https://docs.github.com/en/rest/activity/notifications) requires a classic token with `notifications` or `repo` scope and does not support fine-grained tokens. If your CLI credentials need the scope, run `gh auth refresh -h github.com -s notifications`. Private organization access may also need SSO authorization. Credentials stay in the environment or GitHub CLI credential store.

On **macOS**, desktop alerts float above other windows. Drag the header to move the panel. Workdesk remembers its position and width.

- **Auto** is the default. The panel grows and shrinks with the alerts, up to half the available height of the current display. Scroll to see older alerts. Drag a side edge to change the width without leaving Auto.
- **Fixed** keeps the height you choose. Drag the top, bottom or a corner to change the height and switch to Fixed. Click **Fixed** to resume automatic sizing. Click **Auto** to restore the last manual height, including a height saved in earlier versions. If you have never set a height, clicking **Auto** locks the current height.

New alerts appear at the top, and each stays until you dismiss it by default. Edits to the same comment update its inbox entry without creating another alert. Cards show why you were notified, the repository and item number when available, and the update time. Reviewer requests, direct @mentions and team @mentions have distinct text labels, icons and colours. A review request can be addressed to you or to a team you belong to. When GitHub identifies who closed an issue, closed a PR without merging, or merged a PR, the alert shows their GitHub handle. Closure alerts open the issue or PR. Click the title or **Open GitHub** to open the related page, or use × to dismiss the card. Clicking a web link in the local Mac dashboard or a GitHub link in an alert brings the matching Chrome or Safari tab forward from any window. Comment links jump to the comment on that page. If the target page is missing, Workdesk opens a new tab in an existing browser window. Workdesk opens a new window only when none is open. The dashboard offers a direct link if the browser blocks this request, and the alert offers to copy the link if macOS blocks automation. Allow Workdesk Notifications to control the browser under **System Settings → Privacy & Security → Automation**. **Clear all** dismisses the cards currently shown. Dismissing a card leaves its inbox entry in place. Under **Settings & backup → Notifications → Mac alert display**, you can choose to dismiss new alerts automatically after eight seconds. The Mac needs the Xcode Command Line Tools to build the panel on first use. Select **Enable background checks** to install a per-user LaunchAgent that runs while you are logged in, even after closing the browser and server. It uses `gh auth login` credentials; environment tokens are never saved to its plist. Remove it with **Remove background checks** or `python3 app.py remove-notifications`. The foreground server continues checking until paused in notification settings.

On Mac, use the opacity slider in the floating alert’s header. The panel changes as you drag, and Workdesk saves your choice when you release the slider. You can also adjust the same setting under **Settings & backup → Notifications → Mac alert opacity**. The default is 92%. Lower values show more of the background, and 100% keeps the panel fully opaque.

In local Workdesk on Mac, toggle **Focus Mode** next to the date and notification bell in the shared top bar. The button is dark when on and light when off. Open alerts are hidden and new desktop alerts queue while the inbox continues to update. Turn Focus Mode off to replay the queue one card at a time, oldest first. Each replayed card has a sequence number and the original update time in your Mac’s local timezone. The latest card sits at the top of the stack.

On **Linux and Windows**, select **Allow browser alerts** and leave the tab open for desktop notifications (browser support varies). The local inbox works without browser notification permission. All platforms retain unread threads and deduplicate updates across restarts. The inbox loads up to 200 threads at a time, unread first. Combine the **Read status**, **Reason**, **Type**, and **Repository** filters to narrow the list. Choose **Mark merged PRs & closed issues as read** to check the displayed unread threads against GitHub and mark only confirmed matches as read in Workdesk. Open or reopened items, PRs closed without merging, unverified threads and Zulip messages stay unread. New replies received during the check stay unread too. **Mark displayed as read** marks all unread threads in the filtered list. **Clear filters** restores the full loaded list.

## Saving everything locally

Local mode is the default. See the [quick start](../README.md#quick-start) for your system.

Every successful task/note/settings save, notification update and GitHub sync writes
to your local SQLite database. Saved records remain when you close the browser,
restart Workdesk, or restart your computer. This includes the GitHub records
Workdesk has discovered, manual tasks, priorities, due dates, bookmarks, snoozes,
notes, contribution evidence/follow preferences, notification history/read status,
sync reports, activity history and appearance/discovery/notification settings.
Choose **Save** for forms; unfinished edits are not committed automatically.
An existing browser theme is migrated into the database on first load.

**Settings & backup** shows the database path and the latest backup. **Save backup**
creates a consistent copy of the whole database under `backups/` in the data folder.
**Open data folder** opens it in your system’s file manager. JSON, CSV and SQLite are
available as downloads. CSV contains the task list. SQLite contains the saved workspace.

Automatic backups are enabled in local mode. A backup is made at startup if no
automatic copy exists from the last 24 hours; checks continue every 10 minutes
while the local server runs. CLI sync and background notification checks also
check whether a daily backup is due. No backup job runs while the computer is asleep
or off; it catches up when Workdesk next runs. Keep the latest seven automatic
copies; manual copies are never pruned. A backup failure is shown in Settings
and does not block ordinary saves or sync.

Backups contain saved workspace data. GitHub authentication stays in your CLI
credential store or environment. For a backup that survives the loss of the
computer, copy an export to your usual backup storage.

To restore a SQLite backup, stop Workdesk and its scheduled checks, keep a copy of
the existing data folder, and use the backup as `workdesk.sqlite3` in a **new** data
folder. On macOS or Linux, start with
`WORKDESK_DATA_DIR=/absolute/path/to/new-folder python3 app.py`. On Windows, set
`$env:WORKDESK_DATA_DIR = "C:\path\to\new-folder"` in PowerShell, then run
`py app.py`. Using a new folder avoids mixing an old database with leftover
SQLite WAL files. Re-enable scheduled checks for that folder if needed. The original data stays
available until you choose to remove it.

Optional hosted code is retained separately for future use; it is not started by
local mode and no deployment is required. See [hosting guide](../HOSTING.md) only if you
later choose to revisit hosting.

## Data and privacy

By default, Workdesk runs locally. Opening or publishing this **source repository** does not publish your GitHub work data. Local mode stores data in a per-user SQLite database:

| OS | Default database location |
| --- | --- |
| macOS | `~/Library/Application Support/GitHub Workdesk/workdesk.sqlite3` |
| Linux | `~/.local/share/github-workdesk/workdesk.sqlite3` |
| Windows | `%LOCALAPPDATA%/GitHub Workdesk/workdesk.sqlite3` |

Override with `WORKDESK_DATA_DIR=/custom/path`. Local `app.py` listens on `127.0.0.1`; do not expose that server to the internet. Optional `cloud.py` provides authenticated single-owner hosting behind HTTPS. In hosted mode, work records and encrypted GitHub credentials reside on your chosen host, and requests to GitHub originate there. Both modes use GitHub read-only. See [security guide](../SECURITY.md) and [hosting guide](../HOSTING.md).

**Migration:** If you previously used an older, individually customized release, its SQLite database may have been stored in a differently named directory. This clean public release starts with its own database to avoid mixing installations. Back up the old database before considering any manual migration.

## Command-line commands

On Windows, use `py` in place of `python3`.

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

## Publishing your own fork or copy

To create a *new* repository from a downloaded source folder, install Git and GitHub CLI, authenticate with `gh auth login`, then run:

```bash
bash publish-to-github.command --public
```

This script detects your **own** GitHub username and asks you to explicitly confirm publication. It does not contain anyone else's GitHub identity. Use `--private` instead for a private repo. If a repository already exists at the target, the script refuses to overwrite it. Standard GitHub fork/clone flows are better for an existing repository.
