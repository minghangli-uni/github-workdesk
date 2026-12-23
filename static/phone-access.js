'use strict';
let phoneAccessStatus = null;
let phoneAccessLoading = false;
let phoneAccessStarted = false;
let phoneStatusChecked = 0;

function renderPhoneAccess() {
  const data = state.data;
  const remote = !!data?.phone_access?.remote;
  $('private-phone-settings').classList.toggle('hidden', !!data?.hosted);
  if (!data || data.hosted) return;
  $('private-phone-controls').classList.toggle('hidden', remote);
  $('private-phone-chat-controls').classList.toggle('hidden', remote || !phoneAccessStatus?.enabled);
  $('private-phone-setup').classList.toggle('hidden', remote || !!phoneAccessStatus?.enabled);
  const url = remote ? data.phone_access.url : phoneAccessStatus?.url;
  $('private-phone-address-row').classList.toggle('hidden', !url);
  $('private-phone-address').value = url || '';
  if (remote) {
    $('private-phone-status').textContent = 'Connected to your Mac through Tailscale. Changes are saved on your Mac.';
    $('private-phone-description').textContent = 'You are using the same tasks, contributions, notes and inbox as your Mac. Keep your Mac awake, connected and running Workdesk.';
    $('auth-description').textContent = 'GitHub is connected through your Mac. Workdesk reads GitHub activity and saves your tracking changes on your Mac.';
    $('auth-hint').textContent = 'If GitHub needs reconnecting, run “gh auth login” on your Mac.';
    for (const id of ['notification-browser-permission', 'notification-background-install', 'notification-background-remove', 'notification-local-note', 'local-reminder-card']) $(id).classList.add('hidden');
    $('notification-alert-label').textContent = 'Show alerts on your Mac';
    $('notification-delivery-note').textContent = 'Enable phone notifications separately under Workdesk everywhere. Your Mac needs to be awake and connected.';
    $('private-phone-hint').textContent = 'Keep Tailscale connected to open your inbox. No additional GitHub sign-in is required.';
    $('private-phone-login').classList.add('hidden');
    return;
  }
  const status = phoneAccessStatus;
  $('private-phone-status').textContent = phoneAccessLoading ? 'Checking your private connection…' : status?.message || (status?.installed ? 'Tailscale is installed. Connect it, then enable phone access.' : 'Install and connect Tailscale on both devices to get started.');
  $('private-phone-enable').disabled = phoneAccessLoading || !status?.installed || !!status?.enabled;
  $('private-phone-enable').classList.toggle('hidden', !!status?.enabled);
  $('private-phone-check').disabled = phoneAccessLoading;
  $('private-phone-disable').disabled = phoneAccessLoading;
  $('private-phone-disable').classList.toggle('hidden', !status?.enabled);
  $('private-phone-repair').classList.toggle('hidden', !status?.enabled || status.verified);
  $('private-phone-repair').disabled = phoneAccessLoading;
  $('private-phone-login').classList.toggle('hidden', data.platform !== 'darwin');
  $('private-phone-login').disabled = phoneAccessLoading || !status;
  $('private-phone-login').textContent = status?.start_at_login ? 'Turn off login startup' : 'Start Workdesk at login';
  $('private-phone-chat').disabled = phoneAccessLoading || (!status?.verified && !status?.chat);
  $('private-phone-chat').textContent = status?.chat ? 'Turn off phone chat' : 'Enable phone chat';
  $('private-phone-hint').textContent = [status?.start_at_login ? 'Workdesk starts automatically at Mac login.' : '',
    status?.push_error || (status?.push_devices ? 'Devices registered for alerts: ' + status.push_devices :
      status?.verified ? 'No devices registered for alerts. Open Workdesk on your phone and go to Settings → Workdesk everywhere.' : '')].filter(Boolean).join(' ');
  if (!phoneAccessStarted || (!phoneAccessLoading && Date.now() - phoneStatusChecked > 30000)) loadPhoneAccess();
}

async function loadPhoneAccess() {
  phoneAccessStarted = true;
  phoneStatusChecked = Date.now();
  try { phoneAccessStatus = await request('/api/phone-access'); }
  catch (error) { phoneAccessStatus = {...phoneAccessStatus, message: 'Could not check phone access: ' + error.message}; }
  renderPhoneAccess();
}

async function changePhoneAccess(action) {
  if (phoneAccessLoading) return;
  phoneAccessLoading = true; renderPhoneAccess();
  try {
    phoneAccessStatus = await request('/api/phone-access', {method: 'POST', body: JSON.stringify({action})});
    toast(action.endsWith('-at-login') ? 'Login preference saved.' : action.endsWith('-chat')
      ? (phoneAccessStatus.chat ? 'Phone chat enabled.' : 'Phone chat disabled.') : phoneAccessStatus.message);
  } catch (error) {
    await loadPhoneAccess();
    phoneAccessStatus = {...phoneAccessStatus, message: error.message};
    toast(error.message, true);
  } finally { phoneAccessLoading = false; renderPhoneAccess(); }
}

function bindPhoneAccess() {
  $('private-phone-enable').onclick = () => changePhoneAccess('enable');
  $('private-phone-check').onclick = () => changePhoneAccess('check');
  $('private-phone-repair').onclick = () => changePhoneAccess('repair');
  $('private-phone-chat').onclick = () => changePhoneAccess(phoneAccessStatus?.chat ? 'disable-chat' : 'enable-chat');
  $('private-phone-login').onclick = () => changePhoneAccess(phoneAccessStatus?.start_at_login ? 'stop-at-login' : 'start-at-login');
  $('private-phone-disable').onclick = () => changePhoneAccess('disable');
  $('private-phone-copy').onclick = async () => {
    try { await navigator.clipboard.writeText($('private-phone-address').value); toast('Private address copied. Open it on your phone with Tailscale connected.'); }
    catch (_) { $('private-phone-address').select(); toast('Select and copy the private address above.'); }
  };
}
