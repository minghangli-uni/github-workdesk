# Security and privacy

## Report a vulnerability

Use GitHub’s [private vulnerability reporting form](https://github.com/minghangli-uni/github-workdesk/security/advisories/new).
Include the Workdesk commit or version, your operating system, and the affected
mode. Use fictional data in screenshots and logs. Keep tokens, real work records,
and vulnerability details out of public issues.

## Local storage and network access

- Local Workdesk binds to `127.0.0.1` and checks the exact local host and port.
  Browser writes require same-origin JSON requests. The local service trusts
  software on your computer that can reach its loopback port. Keep the service
  off the public internet and use authenticated hosted mode for public access.
- The workspace and backups use ordinary SQLite files. On macOS and Linux,
  newly created data folders are owner-only and Workdesk restricts the workspace
  database to its owner. On Windows, access depends on the data folder’s
  Windows permissions. Enable operating-system disk encryption if you need
  protection at rest. Treat backup and export copies as sensitive.
- GitHub sync and notifications send requests to GitHub. Workdesk uses a local
  `gh` session or an environment token, and its repository integration reads
  GitHub data. Local edits are saved to your workspace.
- If you enable DeskMate, the connected provider receives messages you send,
  relevant chat history, and the workspace context you choose to include.
  Local dictation sends audio to TypeWhisper on the same Mac. AI credentials
  and chat history are stored in a separate database excluded from workspace
  backups and exports.
- The optional Zulip reader sends authenticated GET requests to the HTTPS organization you configure. A personal API key acts as your Zulip account. Workdesk keeps the key in a separate local credentials file, outside workspace exports and backups, and removes the saved key when you disconnect. Alert checks read the personal mention feed and direct messages. Workdesk checks participant IDs locally to distinguish one-to-one messages from group chats and looks up group membership to identify team mentions. The local workspace and SQLite backups can contain alert metadata including names, topics, recipients and links. Background checks do not store message bodies, mark messages read, or send messages to AI. Disconnecting removes the active alert data but does not change earlier backups. When you enable **Allow Zulip search** in DeskMate, the selected AI provider receives all results from the bounded lookup, including matching private messages. For review queues, this can include short follow-up excerpts from the same conversation by you or the requester. When you use both sources, Workdesk also searches incoming mentions and direct messages for GitHub links independently of search terms. It checks repository names and issue or PR numbers from GitHub links against GitHub without sending message text. Displayed quotes and links are part of local AI chat history. Workdesk keeps the Zulip key out of model requests.

On macOS, opening a Zulip message can optionally use Accessibility access for Workdesk Notifications. This is a broad macOS permission. Workdesk uses it to open search in the active Zulip desktop app, verify the organization and search field, enter a numeric message lookup and check the resulting URL. Only the explicit **Copy Search** action replaces clipboard contents. You can leave access off or revoke it in System Settings and use manual search or browser links.

## Automated checks

GitHub CodeQL analyzes the Python and JavaScript source on changes to `main`,
pull requests, and a weekly schedule. Dependabot checks dependency advisories
and proposes updates. The CodeQL badge reports the workflow result. A passing
scan does not guarantee the absence of vulnerabilities.

## Hosted mode

Hosted mode requires an HTTPS origin, GitHub OAuth credentials, a random encryption
secret, and the owner's numeric GitHub ID. OAuth uses state, PKCE, an expiring
one-time flow and a browser-bound cookie. Only a verified matching account receives
a session. Sessions use random opaque cookies with Secure/HttpOnly/SameSite=Lax;
the server stores their hashes and checks expiry. Mutations require the configured
origin and a per-session CSRF token. All work APIs and exports require authentication.

OAuth/refresh tokens and push subscriptions are encrypted in a separate identity
database, excluded from JSON/SQLite work exports. Session and identity endpoints
return no bearer tokens. Keep the persistent disk and matching secret protected.
GitHub OAuth's `repo` scope includes write privileges; Workdesk's repository code
only performs reads. OAuth token exchange/refresh and delivery to push services
necessarily use POST; these do not modify GitHub issues or repositories.

Push subscriptions accept only supported Apple, Google and Mozilla HTTPS push
hosts, reject credentials/custom ports, validate encryption keys and disable
redirects. Lock-screen messages omit private titles and repository names. Alerts
are opt-in per device and signing out removes that session's subscriptions.

Run one container/process behind an HTTPS proxy, with persistent storage. This
implementation is for one owner's devices, not shared multi-user SaaS. No offline
work cache is maintained. See [HOSTING.md](HOSTING.md) for operation and recovery.

## Optional private phone access

Phone access uses a separate loopback-only gateway behind Tailscale Serve. It
accepts only the setup account's verified Tailscale identity header and exact
private hostname. Writes require same-origin HTTPS requests with JSON bodies.
Connection controls and Mac OS integration endpoints are inaccessible through
this gateway. It does not enable Funnel, expose the ordinary local endpoint, or
store GitHub credentials in the access configuration. See [PHONE_ACCESS.md](PHONE_ACCESS.md)
for the local-process trust boundary and device requirements.

Phone chat requires a separate opt-in on the local computer. This allows all
devices using the permitted Tailscale identity to read saved conversations
(including saved quotes) and submit new turns through the active connection.
The phone receives the model label, provider, readiness and an opaque connection
identifier. API keys, provider endpoints and OAuth tokens stay on the Mac.
The gateway rejects AI account changes, chat deletion, live Zulip queries and
voice uploads. Turning off chat blocks new requests. It cannot retract messages
already delivered to a device or model provider.

Optional phone alerts use Web Push. The browser push service sees the destination,
timing and sender origin. On the private gateway, new subscriptions include
GitHub and Zulip. With **Show lock screen previews** selected, encrypted alerts
can include private names, repositories, titles, channels, topics, excerpts and
Zulip message links. Anyone who can read device notifications may see this data.
Workdesk reuses recent GitHub comment excerpts in memory and can request the
latest matching Zulip message from the connected account for the preview.
It does not save these excerpts in the subscription store or workspace database.
Uncheck previews for counts only. Previously registered devices retain GitHub
counts until explicitly updated. Hosted alerts remain GitHub counts only.
Workdesk stores encrypted subscriptions and the signing key under
`phone-push/`, separately from workspace backups. The local encryption secret
lives alongside this store, so anyone with access to the whole directory can
decrypt it. Protect the macOS account and disk. Turning off private access
revokes the stored subscriptions. Login startup uses a per-user LaunchAgent
without embedding credentials.
