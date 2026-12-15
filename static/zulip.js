'use strict';

const zulipView = {checked:false, connection:null, opened:false, before:null, filter:null, pending:null, messages:[]};

const zulipPost = (action, payload, signal) => request('/api/zulip/' + action,
  {method:'POST', body:JSON.stringify(payload), signal});

function setZulipConnection(connection) {
  if (zulipView.connection?.id !== connection?.id) {
    zulipView.pending?.abort();
    Object.assign(zulipView, {opened:false, before:null, filter:null, pending:null, messages:[]});
    $('zulip-messages').replaceChildren();
    $('zulip-message-status').textContent = '';
    $('zulip-older').classList.add('hidden');
    $('zulip-search-form').reset();
  }
  zulipView.connection = connection;
  $('zulip-mentions-option').classList.toggle('hidden', !connection);
  if (!connection) showMentionStatus('');
  $('zulip-connect').classList.toggle('hidden', !!connection);
  $('zulip-connected').classList.toggle('hidden', !connection);
  $('zulip-settings-status').textContent = connection ?
    `Connected as ${connection.name || connection.email} · ${new URL(connection.site).host}` : '';
  renderZulip(state.data);
  refreshNotifications();
}

function showMentionStatus(text) {
  for (const id of ['zulip-mentions-status', 'zulip-inbox-status']) {
    $(id).classList.toggle('hidden', !text);
    if ($(id).textContent !== text) $(id).textContent = text;
  }
}

async function loadZulipMentions() {
  const connection = zulipView.connection;
  if (!connection || state.data?.hosted || state.data?.phone_access?.remote) return null;
  try {
    const inbox = await request('/api/zulip/mentions');
    if (connection !== zulipView.connection) return null;
    if (inbox.connection && inbox.connection !== connection.id) {
      showMentionStatus('Zulip account changed. Reload Workdesk.');
      return null;
    }
    const toggle = $('zulip-mentions-enabled');
    if (!toggle.disabled) toggle.checked = inbox.enabled !== false;
    showMentionStatus(inbox.error ? 'Zulip mentions · ' + inbox.error :
      inbox.enabled === false ? 'Zulip mention checks are off.' :
      inbox.checked_at ? 'Zulip mentions · Last checked ' + formatTime(new Date(inbox.checked_at * 1000).toISOString()) :
      'Starting Zulip mention checks. Older messages will stay quiet.');
    return inbox;
  } catch (error) {
    showMentionStatus('Could not load Zulip mentions. ' + error.message);
    return null;
  }
}

async function loadZulipSettings() {
  zulipView.checked = true;
  $('zulip-settings-retry').classList.add('hidden');
  $('zulip-settings-status').textContent = 'Checking Zulip connection…';
  try {
    setZulipConnection((await request('/api/zulip/settings')).connection);
  } catch (error) {
    $('zulip-settings-status').textContent = error.message;
    $('zulip-settings-retry').classList.remove('hidden');
  }
}

function renderZulip(data) {
  const local = !data.hosted && !data.phone_access?.remote;
  const connected = local && !!zulipView.connection;
  const showing = state.view === 'zulip';
  $('zulip-settings').classList.toggle('hidden', !local);
  $('nav-zulip').classList.toggle('hidden', !connected);
  $('zulip-panel').classList.toggle('hidden', !showing);
  $('zulip-search-form').classList.toggle('hidden', !connected);
  $('zulip-markdown-option').classList.toggle('hidden', !connected);
  setAIZulipConnection(connected ? zulipView.connection.id : null);
  if (!local) {
    if (showing) $('zulip-message-status').textContent = 'Zulip is available on your local Workdesk computer.';
    return;
  }
  if (!zulipView.checked) loadZulipSettings();
  if (showing && !connected) $('zulip-message-status').textContent = 'Connect a Zulip account in Settings to view messages.';
  if (showing && connected && !zulipView.opened) loadZulipMessages();
}

function zulipMessage(item) {
  const article = document.createElement('article');
  article.className = 'zulip-message';
  const header = document.createElement('header');
  const context = document.createElement('span');
  context.className = 'event-meta';
  const location = [item.direct ? 'Direct message' : '#' + item.conversation,
    item.direct && item.conversation !== 'Direct message' ? item.conversation : item.topic];
  context.textContent = [...location, item.sender, item.timestamp ? formatTime(item.timestamp * 1000) : '']
    .filter(Boolean).join(' · ');
  const link = document.createElement('a');
  link.href = item.url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  link.textContent = 'Open in Zulip ↗';
  header.append(context, link);
  const body = document.createElement('div');
  body.className = 'zulip-message-body';
  const rendered = $('zulip-render-markdown').checked ? aiMessageMarkdown(item.content || '') : null;
  if (rendered) {
    body.classList.add('ai-markdown');
    body.innerHTML = rendered.html;
  } else body.textContent = item.content;
  article.append(header, body);
  return article;
}

async function loadZulipMessages(older = false) {
  const connection = zulipView.connection;
  if (!connection || (older && (!zulipView.before || zulipView.pending))) return;
  const list = $('zulip-messages');
  const status = $('zulip-message-status');
  const more = $('zulip-older');
  if (!older) {
    zulipView.pending?.abort();
    zulipView.before = null;
    zulipView.filter = {scope:$('zulip-scope').value, query:$('zulip-search').value.trim()};
    zulipView.messages = [];
    list.replaceChildren();
    more.classList.add('hidden');
  }
  zulipView.opened = true;
  const pending = new AbortController();
  zulipView.pending = pending;
  more.disabled = true;
  status.textContent = older ? 'Loading older messages…' : 'Loading messages…';
  try {
    const page = await zulipPost('messages', {connection:connection.id, before:zulipView.before, ...zulipView.filter}, pending.signal);
    if (pending !== zulipView.pending) return;
    zulipView.messages.push(...page.messages);
    list.append(...page.messages.map(zulipMessage));
    zulipView.before = page.next_before;
    more.classList.toggle('hidden', !page.next_before);
    if (page.history_limited) status.textContent = 'Zulip limits the history available for this view.';
    else status.textContent = list.childElementCount ? `${list.childElementCount} messages shown` : 'No matching messages.';
  } catch (error) {
    if (pending === zulipView.pending) status.textContent = error.message;
  } finally {
    if (pending === zulipView.pending) {
      zulipView.pending = null;
      more.disabled = false;
    }
  }
}

function bindZulip() {
  $('zulip-mentions-enabled').onchange = async event => {
    const toggle = event.target;
    toggle.disabled = true;
    try {
      await zulipPost('mentions/settings', {connection:zulipView.connection.id, enabled:toggle.checked});
      await refreshNotifications();
    } catch (error) {
      toggle.checked = !toggle.checked;
      showMentionStatus(error.message);
    } finally {
      toggle.disabled = false;
    }
  };
  $('zulip-connect').onsubmit = async event => {
    event.preventDefault();
    const button = $('zulip-connect-button');
    button.disabled = true;
    $('zulip-settings-status').textContent = 'Verifying your Zulip account…';
    try {
      const {connection} = await zulipPost('connect', {
        site:$('zulip-site').value.trim(), email:$('zulip-email').value.trim(), key:$('zulip-key').value.trim(),
      });
      $('zulip-connect').reset();
      setZulipConnection(connection);
    } catch (error) {
      $('zulip-settings-status').textContent = error.message;
    } finally {
      button.disabled = false;
    }
  };
  $('zulip-disconnect').onclick = async () => {
    const button = $('zulip-disconnect');
    button.disabled = true;
    try {
      await zulipPost('disconnect', {connection:zulipView.connection.id});
      setZulipConnection(null);
      $('zulip-settings-status').textContent = 'Zulip disconnected.';
    } catch (error) {
      $('zulip-settings-status').textContent = error.message;
    } finally {
      button.disabled = false;
    }
  };
  $('zulip-settings-retry').onclick = loadZulipSettings;
  $('zulip-open-settings').onclick = () => {
    switchView('settings');
    $('zulip-settings').scrollIntoView({block:'start'});
  };
  $('zulip-open').onclick = () => switchView('zulip');
  $('zulip-search-form').onsubmit = event => {event.preventDefault(); loadZulipMessages();};
  $('zulip-scope').onchange = () => loadZulipMessages();
  $('zulip-render-markdown').onchange = () => {
    $('zulip-messages').replaceChildren(...zulipView.messages.map(zulipMessage));
  };
  $('zulip-older').onclick = () => loadZulipMessages(true);
}
