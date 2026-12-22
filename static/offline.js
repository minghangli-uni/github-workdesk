'use strict';
let busy = false;
let destination = location.pathname === '/' ? location.href : '/';
async function reconnect() {
  if (busy || document.hidden) return;
  busy = true;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 7000);
  try {
    const response = await fetch('/api/health', {cache:'no-store',signal:controller.signal});
    if (response.ok && (await response.json()).ok) location.replace(destination);
    else if (response.status === 403) document.getElementById('status').textContent = 'Check that both devices use the same Tailscale account.';
  } catch (_) {
    document.getElementById('status').textContent = 'Still offline. Retrying automatically…';
  } finally { clearTimeout(timeout); busy = false; }
}
window.addEventListener('online', reconnect);
document.addEventListener('visibilitychange', reconnect);
navigator.serviceWorker?.addEventListener('message', e => {
  if (e.data?.type === 'OPEN_NOTIFICATIONS') { destination = '/?view=notifications'; reconnect(); }
});
setInterval(reconnect, 10000);
reconnect();
