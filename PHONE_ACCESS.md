# Workdesk on your Mac and phone

Your Mac runs Workdesk and keeps its SQLite database and automatic backups. Your
iPhone or Android phone opens that same workspace through a private HTTPS connection provided by
Tailscale. Install it as a web app. No database migration or second GitHub login is needed.

## One-time setup

1. Start Workdesk on your Mac by double-clicking `start.command`. Open
   <http://127.0.0.1:8765>.
2. Install [Tailscale for Mac](https://tailscale.com/download/mac) and
   [Tailscale for iPhone](https://tailscale.com/download/ios) or
   [Android](https://tailscale.com/download/android). Open each app, sign
   in to the **same Tailscale account**, approve its VPN setup, and connect it.
   Use your own account on both devices; tagged devices are not supported.
3. In [Tailscale DNS settings](https://login.tailscale.com/admin/dns), enable
   **MagicDNS** and **HTTPS Certificates**. Tailscale's HTTPS setup explains the
   certificate transparency implications for your Mac's DNS name.
4. In Workdesk on the Mac, open **Settings → Connect to your Mac**. Click
   **Check connection**, then **Enable phone access**.
5. Copy the displayed private address (it ends in `.ts.net:8443`). Open it in
   **Safari on iPhone** or **Chrome on Android**, with Tailscale connected.
6. On iPhone, use **Share → Add to Home Screen**. If Safari offers **Open as Web App**, leave
   it enabled. Launch Workdesk from the new icon. On Android you can also
   choose **Add to Home screen** in Chrome.

On a Mac with macOS Sonoma or later, Safari's **File → Add to Dock** installs the
local Workdesk address as a web app. The icon opens Workdesk; it does not start
the Python server. Choose **Start Workdesk at login** in **Connect to your Mac**
to start it in the background at subsequent macOS logins. Keep the checkout and
Python environment in place. If you move them, turn startup off and on again.
**Turn off login startup** cancels future starts and leaves the current session running.
Make sure Tailscale also connects on login. Workdesk waits for it without changing
your VPN settings.

Tailscale's [Personal plan](https://tailscale.com/pricing) is free for eligible
non-commercial personal use. Check its terms for work use. Tailscale coordinates
your private connection; it does not host the Workdesk database. This setup does
not sign you up for a paid plan.

## Optional DeskMate and history

1. On the Mac, connect a model in **DeskMate**. Open **Settings → Connect to your Mac**
   and select **Enable phone chat**. This is off by default.
2. Reload Workdesk on the phone. If it was already open from the Home Screen,
   close it in the app switcher and reopen the same icon.
3. Tap **DeskMate** at the bottom right. Use **History** to read earlier chats and
   continue those using the current connection. **New chat** starts a conversation.
   The Mac stores the same history for both devices.

All devices allowed through your private Workdesk address can then read saved
chats, including saved Zulip quotes, and send messages through your active model.
Usage limits and provider fees apply. Use **Extra context** to attach work records.
Model setup, keys, account management, history deletion, live Zulip searches and
Workdesk dictation stay on the Mac. You can use your phone keyboard for dictation.
Choose **Turn off phone chat** on the Mac to revoke access without deleting chats.

## Optional system notifications

Phone access works with the standard library. For alerts, install the optional
packages in the same environment that runs Workdesk. From the repository root
with the server stopped, run

```sh
python3 -m venv .venv  # only if you do not already have one
.venv/bin/python -m pip install -r requirements-phone.txt
.venv/bin/python app.py
```

If you switch Python environments, set up login startup again.

1. On the Mac, enable **Automatically check GitHub** and connect Zulip with
   alerts enabled. Keep Workdesk running and the Mac awake and online.
2. On iPhone (iOS 16.4 or later), open Workdesk from the Home Screen icon.
   On Android, open it in Chrome. Select **Set up notifications** or go to
   **Settings → Workdesk everywhere**. New subscriptions default to **Show lock
   screen previews**. Uncheck it for counts only. Select **Enable device
   notifications**, allow notifications and use **Send test alert**.
3. On iPhone, check **Settings → Notifications → Workdesk → Lock Screen**.
   Select **Show Previews → Always** only if anyone nearby may read private
   messages. Choose **When Unlocked** to require unlocking. On Android check
   lock screen visibility and sensitive content in notification settings.
4. Close the web app if you like. GitHub alerts show the activity, repository,
   title and a recent comment excerpt when available. Zulip alerts show the
   sender, channel and topic or DM type, and a short excerpt when available.
   GitHub opens the inbox over Tailscale. Detailed Zulip alerts can open the
   message on zulipchat.com. Other destinations fall back to the Workdesk inbox.
5. Use **Update notifications** to change the preview setting. Existing GitHub-only
   subscriptions keep their previous behavior until updated. The first subscription
   skips existing activity. Focus Mode holds alerts until switched off. Each check
   groups unread updates by service and previews the latest item.
6. Turn off notifications on that device to unsubscribe. Turning off phone access on
   the Mac revokes subscriptions. Enable notifications again after reconnecting.

## What works and what must stay on

- Tasks, contributions, notes, sync, settings, and notification history use the
  same Mac database. A successful Save on the phone is saved on the Mac.
- **Save backup on your Mac** creates a Mac backup. Download/export buttons save
  an additional copy on the device where you tap them.
- Keep the Mac awake, connected to the internet and Tailscale, and running
  Workdesk. A Home Screen icon does not make the phone independent of the Mac.
- After a successful online visit, the offline screen retries automatically when
  the connection returns. Workdesk checks the saved identity and HTTPS route
  again after a restart. It will not sign in to Tailscale on your behalf.
- With the Mac offline, Workdesk shows an offline message. Private work records
  are not cached for offline use; unfinished edits are not saved automatically.
- Turn off access from **Settings → Turn off phone access** on the Mac. The
  gateway stops accepting requests immediately. Saved work is not deleted.

## Troubleshooting

- **Lost the shortcut or address?** On the Mac, open
  <http://127.0.0.1:8765> and choose **Settings → Connect to your Mac → Copy address**.
  Open it on the phone and add it to your Home Screen again. Your records stay on the Mac.
- **The icon opens an empty workspace but Safari works:** close Workdesk from
  the app switcher and reopen the same icon. If the page is still loading,
  use **reload the page**. No new GitHub sync or reinstall is required.
- **Tailscale not found:** open it after installing. With the Standalone Mac
  version, enable its **Settings → CLI integration** if needed. Click Check
  connection again.
- **HTTPS setup failed:** confirm both devices are connected, and enable HTTPS
  certificates and MagicDNS in Tailscale DNS settings. Retry Enable phone access.
- **Port 8443 already in use:** Workdesk leaves existing Serve/Funnel mappings
  alone. Review `tailscale serve status` and free that port if appropriate. Do not
  reset all routes just to install Workdesk.
- **Wrong account / access denied:** sign in to the same Tailscale account on
  both devices. The GitHub and Tailscale accounts may use different emails.
- **Mac account or DNS name changed:** turn phone access off and on again from
  the Mac, then use the new address on the phone.
- **Phone cannot connect:** check the Mac is awake and Workdesk is running, then
  use Check connection. Tailscale access rules must allow your phone to reach
  this Mac on TCP 8443. A successful configuration check is not an end-to-end
  phone connectivity test.
- If the private route disappeared, choose **Repair connection** on the Mac.
  This only restores the saved account and address on an unused port.
- If a test alert is missing, check the browser and system notification settings,
  including Focus or Do Not Disturb. Re-enable notifications after clearing site
  data or reinstalling the web app.

## Implementation and security

The existing Mac endpoint stays on `127.0.0.1:8765`. Phone access creates a second
loopback listener at `127.0.0.1:8766` and a **Tailscale Serve** HTTPS reverse proxy
on port 8443. It never enables public Funnel access. Only the setup account's
`Tailscale-User-Login` identity is accepted. Missing identities (including Funnel
and tagged-device traffic), other users, unexpected hosts and cross-origin
writes are rejected. OS controls and connection setup remain Mac-only.

The gateway trusts the local Tailscale proxy. As with the existing local app,
other programs running as your Mac user can access local Workdesk data. Keep
Tailscale updated. See [Serve identity headers](https://tailscale.com/docs/features/tailscale-serve#identity-headers).

The owner login and private hostname are stored in `phone-access.json` beside the
database with owner-only file permissions. They are excluded from database
exports/backups; set up phone access again after moving to another Mac. No GitHub
token or Tailscale password is copied into this file. The service worker caches
only a generic offline page and its reconnect script. The browser can reuse
versioned scripts and styles. The gateway compresses dashboard and inbox responses
for compatible browsers and sends them with `Cache-Control: no-store`.
