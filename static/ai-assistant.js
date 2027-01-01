'use strict';

const aiProviders = {
  nemotron:'NVIDIA Nemotron 3 Nano 4B', qwen:'Qwen3 8B', chatgpt:'ChatGPT plan', openai:'OpenAI API', claude:'Claude API', compatible:'Compatible API',
};
const aiPanel = {
  settings:null, messages:[], recall:null, chat:null, historyOpen:false, historyLoad:0, models:[], sending:false, pending:null, configuring:false,
  loading:false, setup:false, initializedRange:false, extractWorkItems:false, dictatedDraft:false, zulipConnection:null, poll:null,
};
const aiStarters = {
  daily: {sources:['daily'], prompt:'Summarize my Daily Work in this date range. Group completed work, work in progress, and reviews, with links.'},
  prs: {sources:['prs'], prompt:'Summarize open pull requests I authored. Mark drafts and include links.'},
  notifications: {sources:['notifications'], prompt:'Summarize my notifications in this date range. Tell me what I should look at first and why.'},
  reviews: {sources:['prs'], prompt:'List open pull requests where my review is requested. Group them by repository and include links.'},
  issues: {sources:['issues'], prompt:'Which open issues are assigned to me? Group them by repository and link to each issue.'},
  standup: {sources:['daily'], prompt:'Draft a short stand-up update from my Daily Work in this date range. Cover progress, next steps and any recorded blockers.'},
};

const aiPost = (path, payload = {}) => request('/api/ai/' + path, {method:'POST', body:JSON.stringify(payload)});
const aiSources = () => [...$('ai-context-options').querySelectorAll('input:checked')].map(input => input.value);

function aiStatus(id, text, error = false) {
  const status = $(id);
  status.hidden = !text;
  status.textContent = text;
  status.classList.toggle('ai-error', error);
}

function phoneAI() {
  return !!state.data?.phone_access?.remote;
}

function aiReady() {
  const settings = aiPanel.settings;
  if (!settings) return false;
  if (settings.phone) return settings.ready;
  const connection = settings.providers[settings.provider];
  if (!connection.model) return false;
  if (settings.provider === 'chatgpt') return settings.chatgpt.eligible;
  return ['nemotron','qwen','compatible'].includes(settings.provider) || connection.has_key;
}

function renderAIDock(data) {
  const phone = !!data.phone_access?.remote;
  $('ai-dock').hidden = !!data.hosted || (phone && !data.phone_access.chat);
  $('ai-voice').hidden = phone || data.platform !== 'darwin';
  $('ai-connections').hidden = phone;
  $('ai-work-item-toggle').hidden = phone;
}

function aiRange() {
  return {start:$('ai-start-date').value, end:$('ai-end-date').value,
    from:$('ai-from-time').value, to:$('ai-to-time').value};
}

function setAIRange(range) {
  $('ai-start-date').value = range.start;
  $('ai-end-date').value = range.end;
  $('ai-from-time').value = range.from;
  $('ai-to-time').value = range.to;
}

function showAISourceOptions(open) {
  $('ai-context').hidden = !open;
  $('ai-context-summary').setAttribute('aria-expanded', String(open));
}

function selectAISources(sources) {
  for (const input of $('ai-context-options').querySelectorAll('input')) input.checked = sources.includes(input.value);
  $('ai-auto-lookup').checked = false;
  $('ai-zulip-search').checked = false;
  showAISourceOptions(false);
  renderAISources();
}

function renderAISources() {
  const sources = aiSources();
  const zone = workspaceTimeZone(state.data.settings);
  const dailyOnly = sources.length === 1 && sources[0] === 'daily';
  $('ai-source-auto').setAttribute('aria-pressed', String(!sources.length));
  $('ai-source-daily').setAttribute('aria-pressed', String(dailyOnly));
  $('ai-context-summary').textContent = sources.length && !dailyOnly ? 'Sources (' + sources.length + ')' : 'More sources';
  $('ai-context-summary').classList.toggle('selected', !!sources.length && !dailyOnly);
  $('ai-zone').textContent = workspaceTimeZoneLabel(zone, state.data.settings);
  for (const id of ['ai-from-time','ai-to-time']) $(id).required = sources.includes('daily');
  if (!sources.length) $('ai-auto-lookup').checked = false;
  $('ai-auto-option').hidden = !sources.length;
  showAIZulipNote();
  const provider = aiPanel.settings?.provider;
  const destination = provider === 'compatible' && !aiPanel.settings.phone ? new URL(aiPanel.settings.providers.compatible.endpoint).host
    : aiProviders[provider] || 'the connected model';
  const ranges = 'Daily hours apply to Daily Work. Open PRs and issues show the current snapshot.';
  $('ai-context-note').textContent = sources.length
    ? `Selected titles, statuses, dates and links are sent to ${destination} with this message. ${ranges}`
    : 'Auto uses public records. Select sources to attach saved records, including visible private work. ' + ranges;
}

function applyAISettings(settings) {
  const previous = aiPanel.settings;
  aiPanel.settings = settings;
  if (previous && (previous.provider !== settings.provider ||
      previous.providers[previous.provider].connection !== settings.providers[settings.provider].connection)) {
    showAIChat(null);
  }
  const current = settings.providers[settings.provider];
  const label = ['nemotron','qwen'].includes(settings.provider) ? aiProviders[settings.provider] + ' · Local'
    : aiReady() ? `${aiProviders[settings.provider]} · ${current.model}` : 'Connect a model to start';
  $('ai-connection-label').textContent = label;
  if (!settings.phone) aiStatus('ai-current-provider', label);
  $('ai-connection-label').title = label;
  $('ai-plan-usage').hidden = settings.phone || !(settings.provider === 'chatgpt' && aiReady());
  renderAISources();
}

let aiLocalTimer, aiLocalCheck = 0;
async function checkLocalModel(provider, download = false) {
  const check = ++aiLocalCheck;
  clearTimeout(aiLocalTimer);
  const button = $('ai-download');
  button.hidden = true;
  $('ai-save').disabled = true;
  aiStatus('ai-local-status', 'Checking Ollama…');
  try {
    if (download) await aiPost('local-models', {provider});
    const result = await request('/api/ai/local-models');
    if (check !== aiLocalCheck || provider !== $('ai-provider').value) return;
    const job = result.download;
    if (result.installed.includes(provider)) {
      aiStatus('ai-local-status', 'Installed in Ollama. Runs on this computer.');
      $('ai-save').disabled = false;
    } else if (job.running) {
      aiStatus('ai-local-status', 'Downloading ' + aiProviders[job.provider] +
        (job.percent == null ? '…' : ' · ' + job.percent + '%'));
      aiLocalTimer = setTimeout(() => {
        if (aiPanel.setup && !$('ai-panel').hidden) checkLocalModel(provider);
      }, 1500);
    } else {
      const failed = job.failed && job.provider === provider;
      aiStatus('ai-local-status', failed ? 'Download failed. Check Ollama and available space, then retry.'
        : 'Download once with Ollama. Your current connection will stay active.', failed);
      button.hidden = false;
      button.textContent = 'Download ' + aiProviders[provider] + (provider === 'qwen' ? ' (5.2 GB)' : ' (2.9 GB)');
      button.onclick = () => checkLocalModel(provider, true);
    }
  } catch (error) {
    if (check !== aiLocalCheck || provider !== $('ai-provider').value) return;
    aiStatus('ai-local-status', error.message, true);
    button.hidden = false;
    button.textContent = 'Check again';
    button.onclick = () => checkLocalModel(provider);
  }
}

function fillAISetup(provider) {
  const settings = aiPanel.settings;
  const configuration = settings.providers[provider];
  const chatgpt = provider === 'chatgpt';
  const auth = settings.chatgpt;
  $('ai-provider').value = provider;
  $('ai-oauth-controls').hidden = !chatgpt;
  clearTimeout(aiLocalTimer);
  aiLocalCheck++;
  const local = ['nemotron','qwen'].includes(provider);
  $('ai-nemotron-note').hidden = !local;
  $('ai-oauth-label').textContent = auth.pending ? 'Complete authorization in the browser tab.'
    : !auth.available ? 'Install requirements-ai.txt with the Python used by Workdesk, then restart to enable sign-in.'
    : auth.eligible ? `Signed in${auth.email ? ' as ' + auth.email : ''}. Eligible requests use your ChatGPT plan.`
    : auth.signed_in ? 'ChatGPT is connected. Sign in again to grant ChatGPT plan access.'
    : 'Use your ChatGPT plan for eligible requests.';
  $('ai-oauth-start').textContent = auth.eligible ? 'Sign in again' : 'Continue with ChatGPT';
  $('ai-oauth-start').disabled = !auth.available || auth.pending;
  $('ai-oauth-link').hidden = !auth.pending || !$('ai-oauth-link').getAttribute('href');
  $('ai-endpoint-field').hidden = provider !== 'compatible';
  $('ai-endpoint').value = configuration.endpoint || '';
  $('ai-key-field').hidden = chatgpt || local;
  $('ai-key').value = '';
  $('ai-key').placeholder = configuration.has_key ? 'Key saved · leave blank to keep it'
    : provider === 'compatible' ? 'Optional for local models' : 'Enter your API key';
  $('ai-model-field').hidden = chatgpt || local;
  $('ai-model').value = configuration.model;
  $('ai-model').placeholder = provider === 'compatible' ? 'e.g. qwen3:8b' : 'Model ID';
  $('ai-chatgpt-model-field').hidden = !chatgpt || !auth.eligible;
  const models = aiPanel.models;
  const savedModel = configuration.model;
  const options = models.map(model => new Option(model.label, model.id));
  if (chatgpt && savedModel && !models.length) options.push(new Option(savedModel, savedModel));
  $('ai-chatgpt-model').replaceChildren(...(options.length ? options : [new Option('Load available models', '')]));
  $('ai-chatgpt-model').value = options.some(option => option.value === savedModel) ? savedModel : options[0]?.value || '';
  $('ai-models').hidden = !chatgpt || !auth.eligible;
  $('ai-disconnect').hidden = !(chatgpt ? auth.signed_in || auth.pending : configuration.has_key);
  $('ai-disconnect').textContent = chatgpt ? 'Disconnect' : 'Remove key';
  $('ai-save').disabled = chatgpt && (!auth.eligible || !$('ai-chatgpt-model').value);
  if (local) checkLocalModel(provider);
}

function resizeAIPrompt() {
  const prompt = $('ai-prompt');
  if (!prompt.offsetWidth) return;
  const scrollTop = prompt.scrollTop;
  prompt.style.height = 'auto';
  const borderHeight = prompt.offsetHeight - prompt.clientHeight;
  prompt.style.height = `${prompt.scrollHeight + borderHeight}px`;
  const atEnd = document.activeElement === prompt && prompt.selectionEnd === prompt.value.length;
  prompt.scrollTop = atEnd ? prompt.scrollHeight : scrollTop;
}

function setAIPrompt(value, dictated = false) {
  aiPanel.recall = null;
  aiPanel.starter = null;
  aiPanel.dictatedDraft = dictated;
  $('ai-prompt').value = value;
  resizeAIPrompt();
}

function showAISetup(show) {
  if (show && !phoneAI()) cancelAIVoice();
  aiPanel.setup = show;
  aiPanel.historyOpen = false;
  aiPanel.historyLoad++;
  renderAISection();
  $('ai-connections').setAttribute('aria-pressed', String(show));
  if ($('ai-panel').hidden) return;
  if (show) $('ai-provider').focus();
  else $('ai-prompt').focus();
}

async function loadAISettings() {
  if (phoneAI()) {
    const {provider, model, connection, ready} = await request('/api/ai/phone-model');
    applyAISettings({phone:true, ready, provider, providers:{[provider]:{model, connection}}});
    return aiPanel.settings;
  }
  applyAISettings(await request('/api/ai/settings'));
  fillAISetup(aiPanel.settings.provider);
  return aiPanel.settings;
}

async function toggleAI(open) {
  $('ai-panel').hidden = !open;
  $('ai-launch').setAttribute('aria-expanded', String(open));
  if (!open) {
    $('ai-launch').focus();
    return;
  }
  if (!phoneAI() && aiRecording) {
    resizeAIPrompt();
    $('ai-voice').focus();
    return;
  }
  if (!aiPanel.initializedRange) {
    const zone = workspaceTimeZone(state.data.settings);
    const today = workspaceTimeParts(new Date(), zone).day;
    setAIRange(state.view === 'daily-work' && dailyView.report ? dailyView.report
      : {start:today, end:today, from:'07:00', to:'19:00'});
    aiPanel.initializedRange = true;
  }
  renderAISources();
  if (aiPanel.loading || aiPanel.configuring || aiPanel.sending) return;
  aiPanel.loading = true;
  try {
    const settings = await loadAISettings();
    if (settings.chatgpt?.pending) pollAIAuth();
    if (!aiPanel.historyOpen) showAISetup(aiPanel.setup);
    if (settings.phone && !aiReady()) aiStatus('ai-chat-status', 'Connect a model in DeskMate on your Mac. You can still read History.');
    if (aiPanel.setup && settings.provider === 'chatgpt' && settings.chatgpt.eligible
        && !settings.providers.chatgpt.model) await loadAIModels();
  } catch (error) {
    showAISetup(false);
    aiStatus('ai-chat-status', error.message, true);
  } finally {
    aiPanel.loading = false;
  }
}

function stopAIAuthPoll() {
  if (aiPanel.poll) clearTimeout(aiPanel.poll);
  aiPanel.poll = null;
}

function pollAIAuth() {
  stopAIAuthPoll();
  const check = async () => {
    try {
      const settings = await request('/api/ai/settings');
      if (settings.chatgpt.pending) {
        aiPanel.poll = setTimeout(check, 1500);
        return;
      }
      aiPanel.poll = null;
      aiPanel.models = [];
      $('ai-oauth-link').removeAttribute('href');
      applyAISettings(settings);
      const auth = settings.chatgpt;
      if ($('ai-provider').value === 'chatgpt') {
        fillAISetup('chatgpt');
        aiStatus('ai-setup-status', auth.error || (auth.eligible ? 'ChatGPT connected. Choose a model to begin.'
          : 'ChatGPT sign-in ended. You can try again.'), !auth.eligible || !!auth.error);
        if (auth.eligible) await loadAIModels();
      }
    } catch (error) {
      aiPanel.poll = null;
      $('ai-oauth-start').disabled = false;
      aiStatus('ai-setup-status', error.message, true);
    }
  };
  aiPanel.poll = setTimeout(check, 1500);
}

async function startAIAuth() {
  const popup = window.open('', '_blank', 'popup,width=620,height=740');
  if (popup) popup.opener = null;
  $('ai-oauth-start').disabled = true;
  aiStatus('ai-setup-status', 'Opening ChatGPT sign-in…');
  try {
    const result = await aiPost('chatgpt/start');
    const signIn = new URL(result.url);
    if (signIn.origin !== 'https://auth.openai.com') throw Error('Invalid ChatGPT sign-in URL.');
    $('ai-oauth-link').href = signIn.href;
    $('ai-oauth-link').hidden = false;
    if (popup) popup.location.replace(signIn.href);
    aiStatus('ai-setup-status', 'Authorize your ChatGPT plan in the sign-in tab.');
    pollAIAuth();
  } catch (error) {
    popup?.close();
    $('ai-oauth-start').disabled = false;
    aiStatus('ai-setup-status', error.message, true);
  }
}

async function loadAIModels() {
  $('ai-models').disabled = true;
  try {
    aiPanel.models = (await aiPost('chatgpt/models')).models;
    if ($('ai-provider').value === 'chatgpt') fillAISetup('chatgpt');
    if (!aiPanel.models.length) aiStatus('ai-setup-status', 'This ChatGPT plan did not return available models.', true);
  } catch (error) {
    aiStatus('ai-setup-status', error.message, true);
  } finally {
    $('ai-models').disabled = false;
  }
}

async function saveAIConnection(event) {
  event.preventDefault();
  if (aiPanel.configuring || aiPanel.sending) return;
  const provider = $('ai-provider').value;
  const model = (provider === 'chatgpt' ? $('ai-chatgpt-model') : $('ai-model')).value.trim();
  if (!model) {
    aiStatus('ai-setup-status', 'Choose a model before saving this connection.', true);
    return;
  }
  if (provider === 'chatgpt' && aiPanel.settings.chatgpt.pending) return;
  aiPanel.configuring = true;
  $('ai-save').disabled = true;
  try {
    const settings = await aiPost('settings', ['nemotron','qwen'].includes(provider) ? {provider}
      : {provider, model, endpoint:$('ai-endpoint').value, key:$('ai-key').value});
    applyAISettings(settings);
    fillAISetup(provider);
    if (aiReady()) {
      aiStatus('ai-chat-status', '');
      aiStatus('ai-setup-status', '');
      showAISetup(false);
    } else {
      aiStatus('ai-setup-status', 'Enter an API key to use this connection.', true);
    }
  } catch (error) {
    aiStatus('ai-setup-status', error.message, true);
  } finally {
    aiPanel.configuring = false;
    $('ai-save').disabled = false;
  }
}

async function disconnectAI() {
  const provider = $('ai-provider').value;
  if (aiPanel.configuring || aiPanel.sending) return;
  aiPanel.configuring = true;
  try {
    applyAISettings(await aiPost('disconnect', {provider}));
    if (provider === 'chatgpt') {
      stopAIAuthPoll();
      aiPanel.models = [];
      $('ai-oauth-link').removeAttribute('href');
    }
    fillAISetup(provider);
    aiStatus('ai-setup-status', provider === 'chatgpt' ? 'ChatGPT disconnected from Workdesk.' : 'API key removed.');
  } catch (error) {
    aiStatus('ai-setup-status', error.message, true);
  } finally {
    aiPanel.configuring = false;
  }
}

function showAIZulipNote() {
  const enabled = $('ai-zulip-search').checked;
  const sources = aiSources();
  const scope = enabled ? 'Public GitHub, Workdesk, Zulip' : 'Public GitHub & Workdesk';
  const attached = sources.map(key => AI_SOURCES[key]).join(', ');
  $('ai-lookup-options').textContent = !attached ? 'Auto · ' + scope
    : attached + (enabled || $('ai-auto-lookup').checked ? ' + ' + scope : ' only');
  $('ai-zulip-note').hidden = !enabled;
}

function setAIZulipConnection(connection) {
  if (aiPanel.zulipConnection !== connection) {
    $('ai-zulip-search').checked = false;
    showAIZulipNote();
  }
  aiPanel.zulipConnection = connection;
  $('ai-search-scope').hidden = aiPanel.extractWorkItems;
  $('ai-zulip-option').hidden = !connection || aiPanel.extractWorkItems;
}

function aiTextButton(label) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'ai-text-button';
  button.textContent = label;
  return button;
}

// Decorate server-rendered Daily Work sections without changing copyable Markdown or link targets.
function styleDailyDigest(content) {
  const tones = {'✓':'completed', '◐':'progress', '◎':'reviews', '○':'other'};
  for (const heading of content.querySelectorAll('h3')) {
    const section = document.createElement('section');
    section.className = 'ai-daily-section';
    section.dataset.tone = tones[heading.textContent[0]] || 'other';
    heading.replaceWith(section);
    section.append(heading);
    if (section.nextElementSibling?.tagName === 'P') section.append(section.nextElementSibling);
    if (section.nextElementSibling?.tagName === 'UL') section.append(section.nextElementSibling);
    for (const link of section.querySelectorAll('li a')) {
      const suffix = link.nextSibling;
      if (suffix?.nodeType !== Node.TEXT_NODE) continue;
      const meta = document.createElement('small');
      meta.textContent = suffix.textContent.replace(/^ · /, '');
      suffix.replaceWith(meta);
    }
  }
}

function aiMarkdownView(content, text, {always = false, raw = false, button, zulipSources = [], grouped = false} = {}) {
  const markdown = aiMessageMarkdown(text);
  const render = () => {
    content.classList.toggle('ai-markdown', !!markdown && !raw);
    content.classList.toggle('ai-raw-markdown', raw);
    if (markdown && !raw) {
      content.innerHTML = markdown.html;
      if (content.classList.contains('ai-daily-digest')) styleDailyDigest(content);
      if (grouped) {
        const headings = content.querySelectorAll('h3');
        headings.forEach((heading, index) => {
          const list = heading.nextElementSibling;
          if (list?.tagName !== 'UL') return;
          const details = document.createElement('details');
          const summary = document.createElement('summary');
          summary.textContent = heading.textContent;
          details.open = index === 0 || headings.length <= 3;
          details.className = 'ai-work-group';
          heading.replaceWith(details);
          details.append(summary, list);
        });
      }
      if (zulipSources.length) labelAIInlineZulipLinks(content, zulipSources);
    } else content.textContent = text;
  };
  render();
  if (!always && !markdown?.switchable) return null;

  const toggle = button || aiTextButton('');
  const updateLabel = () => toggle.textContent = raw ? 'View Rendered Markdown' : 'View Raw Markdown';
  updateLabel();
  toggle.onclick = () => {
    raw = !raw;
    render();
    updateLabel();
  };
  return toggle;
}

function aiZulipSourceBody(item, source, site) {
  const body = document.createElement('div');
  body.className = 'ai-zulip-source-body';
  const actions = document.createElement('div');
  actions.className = 'ai-message-actions';
  const status = document.createElement('div');
  status.setAttribute('role', 'status');
  let original = source.quote;
  let pending;

  async function readSource() {
    if (typeof original === 'string') return original;
    if (!aiPanel.zulipConnection) throw new Error('Connect Zulip in Settings to view this message.');
    pending ??= zulipPost('message', {connection:aiPanel.zulipConnection, site, id:source.id})
      .then(({content}) => (original = content))
      .finally(() => { pending = null; });
    return pending;
  }

  const toggle = aiTextButton('View Raw Markdown');
  if (typeof original === 'string') {
    aiMarkdownView(body, original, {always:true, button:toggle});
  } else {
    toggle.onclick = async () => {
      toggle.disabled = true;
      status.textContent = 'Loading Zulip message…';
      try {
        const text = await readSource();
        aiMarkdownView(body, text, {always:true, raw:true, button:toggle});
        status.textContent = '';
      } catch (error) {
        status.textContent = error.message;
      } finally {
        toggle.disabled = false;
      }
    };
  }

  const copy = aiTextButton('Copy Zulip message');
  copy.onclick = async () => {
    copy.disabled = true;
    status.textContent = '';
    try {
      const text = await readSource();
      try {
        await navigator.clipboard.writeText(text);
        status.textContent = 'Zulip message copied.';
      } catch (_) {
        aiMarkdownView(body, text, {always:true, raw:true, button:toggle});
        status.textContent = 'Clipboard unavailable. You can select and copy the message.';
      }
    } catch (error) {
      status.textContent = error.message;
    } finally {
      copy.disabled = false;
    }
  };
  actions.append(toggle, copy);
  item.append(body, actions, status);
}

function aiZulipSourceURL(value) {
  let url;
  try { url = new URL(value); } catch (_) { return null; }
  if (url.protocol !== 'https:' || url.username || url.password || !url.hash.startsWith('#narrow/')) return null;
  return url;
}

function labelAIZulipLink(link, source, url) {
  const author = document.createElement('span');
  author.className = 'ai-zulip-author';
  author.textContent = source.sender || 'Unknown sender';
  const location = document.createElement('span');
  location.className = 'ai-zulip-location';
  const channel = url.hash.startsWith('#narrow/channel/') && source.conversation ?
    '#' + source.conversation : source.conversation;
  location.textContent = [channel, source.topic].filter(Boolean).join(' › ') || 'Zulip message';
  link.classList.add('ai-zulip-link');
  link.title = 'Open message in Zulip';
  link.replaceChildren(author, ' · ', location);
}

function createAIZulipLink(source, url) {
  const link = document.createElement('a');
  link.href = url.href;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  labelAIZulipLink(link, source, url);
  return link;
}

function aiZulipWords(text) {
  return ' ' + ((text || '').normalize('NFKC').toLowerCase().match(/[\p{L}\p{M}\p{N}]+/gu) || []).join(' ') + ' ';
}

function labelAIInlineZulipLinks(content, sources) {
  const trustedLinks = new Map();
  for (const source of sources) {
    const url = aiZulipSourceURL(source.url);
    if (url) trustedLinks.set(url.href, {source, url});
  }
  const linkedPoints = new Set();
  for (const link of content.querySelectorAll('a')) {
    const match = trustedLinks.get(link.href);
    if (match) {
      labelAIZulipLink(link, match.source, match.url);
      linkedPoints.add(link.closest('li'));
    }
  }
  // Older replies can contain the sender and topic but have no inline source links.
  for (const point of content.querySelectorAll('li')) {
    if (linkedPoints.has(point)) continue;
    const ownText = [...point.childNodes].filter(node => !['UL', 'OL'].includes(node.nodeName))
      .map(node => node.textContent).join(' ');
    const words = aiZulipWords(ownText);
    const mentions = value => {
      const label = aiZulipWords(value);
      return label.trim() && words.includes(label);
    };
    const authors = [...trustedLinks.values()].filter(({source}) => mentions(source.sender));
    if (!authors.length) continue;
    const byTopic = authors.filter(({source}) => mentions(source.topic));
    const byChannel = authors.filter(({source}) => mentions(source.conversation));
    const matches = byTopic.length ? byTopic : byChannel.length ? byChannel : authors;
    const citations = document.createElement('span');
    citations.className = 'ai-zulip-point-sources';
    if (matches.length > 1) citations.append('Related Zulip messages ');
    for (const {source, url} of matches) citations.append(createAIZulipLink(source, url));
    point.insertBefore(citations, point.querySelector(':scope > ul, :scope > ol'));
  }
}

function aiZulipReferences(sources, expand = false) {
  const details = document.createElement('details');
  details.className = 'ai-zulip-references';
  details.open = expand || sources.some(source => typeof source.quote === 'string');
  const summary = document.createElement('summary');
  summary.textContent = 'Zulip sources';
  details.append(summary);
  for (const source of sources) {
    const url = aiZulipSourceURL(source.url);
    if (!url) continue;
    const item = document.createElement('div');
    item.className = 'ai-zulip-reference';
    const meta = document.createElement('div');
    meta.className = 'ai-zulip-reference-meta';
    meta.append(createAIZulipLink(source, url));
    const sent = new Date(source.timestamp * 1000);
    if (source.timestamp && Number.isFinite(sent.getTime())) {
      const time = document.createElement('time');
      time.dateTime = sent.toISOString();
      time.textContent = formatTime(sent.getTime());
      meta.append(time);
    }
    item.append(meta);
    aiZulipSourceBody(item, source, url.origin);
    details.append(item);
  }
  return details;
}

function savedAIReviews(scope, data) {
  const account = data.settings.last_synced_user?.toLowerCase();
  if (!account || [scope.viewer, data.settings.github_username, data.contributions?.username]
    .some(login => login && login.toLowerCase() !== account)) return [];
  return data.tasks.filter(task => task.source === 'github' && task.kind === 'pr' && task.role_review &&
    task.github_state === 'open' && (!scope.repo || task.repo.toLowerCase() === scope.repo.toLowerCase()) &&
    (!scope.org || task.repo.toLowerCase().startsWith(scope.org.toLowerCase() + '/')));
}

function appendSavedAIReviews(message, scope) {
  const items = savedAIReviews(scope, state.data);
  if (!items.length) return;
  const block = document.createElement('div');
  block.className = 'ai-saved-reviews';
  block.textContent = 'Live check incomplete. Saved reviews may be out of date.';
  const open = aiTextButton('My reviews');
  open.onclick = () => switchView('reviews');
  block.append(open);
  message.append(block);
}

function aiReplyLabel(lookups) {
  if (!Array.isArray(lookups)) return 'Assistant';
  if (lookups.includes('daily')) return 'DeskMate · Daily Work';
  const names = {workspace:'Public work', snapshot:'Selected records', github:'Public GitHub', workdesk:'Workdesk activity', zulip:'Zulip'};
  const used = lookups.filter(key => Object.hasOwn(names, key)).map(key => names[key]);
  return used.length ? 'Assistant · Lookup · ' + used.join(' + ') : 'Assistant · No new lookup';
}

function aiReviewReferences(items) {
  const details = document.createElement('details');
  details.className = 'ai-zulip-references ai-review-references';
  const summary = document.createElement('summary');
  details.append(summary);
  let count = 0;
  for (const item of items) {
    const url = aiGitHubLink(item.url);
    const match = /^https:\/\/github\.com\/([\w.-]+\/[\w.-]+)\/pull\/(\d+)$/.exec(url);
    if (!match) continue;
    const row = document.createElement('div');
    row.className = 'ai-zulip-reference ai-zulip-reference-meta';
    const link = (href, label) => {
      const anchor = document.createElement('a');
      anchor.href = href;
      anchor.textContent = label;
      anchor.target = '_blank';
      anchor.rel = 'noopener noreferrer';
      row.append(anchor);
    };
    link(url, match[1] + '#' + match[2]);
    row.append(item.date);
    const zulip = aiZulipSourceURL(item.source);
    const github = aiGitHubLink(item.source);
    if (zulip) link(zulip.href, 'Zulip message');
    else if (github && github !== url) link(github, 'GitHub comment');
    details.append(row);
    count++;
  }
  summary.textContent = 'Other open PRs mentioned (' + count + ') · Review unconfirmed';
  return details;
}

function appendAIMessage(role, text, scroll = true, zulipSources = [], lookups, reviewLinks = []) {
  const message = document.createElement('article');
  message.className = 'ai-message ai-' + role;
  const label = document.createElement('span');
  label.className = 'ai-message-label';
  label.textContent = role === 'user' ? 'You' : aiReplyLabel(lookups);
  const content = document.createElement('div');
  content.className = 'ai-message-content';
  if (lookups?.includes('daily')) content.classList.add('ai-daily-digest');
  const toggle = aiMarkdownView(content, text, {always:role === 'user', zulipSources,
    grouped:lookups?.some(key => ['workspace','snapshot'].includes(key))});
  const actions = document.createElement('div');
  actions.className = 'ai-message-actions';
  const copy = aiTextButton(role === 'user' ? 'Copy request' : 'Copy response');
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(text);
      copy.textContent = 'Copied';
    } catch (_) {
      aiStatus('ai-chat-status', 'Clipboard unavailable. You can select and copy the message.', true);
    }
  };
  actions.append(copy);
  if (toggle) actions.append(toggle);
  message.append(label, content, actions);
  if (reviewLinks.length) message.append(aiReviewReferences(reviewLinks));
  if (zulipSources.length) message.append(aiZulipReferences(zulipSources, !content.querySelector('.ai-zulip-link')));
  $('ai-welcome').hidden = true;
  $('ai-messages').append(message);
  if (scroll) {
    const transcript = $('ai-transcript');
    transcript.scrollTop = role === 'assistant' ? message.offsetTop - transcript.offsetTop : transcript.scrollHeight;
  }
  return message;
}

function aiChatMarkdown(messages) {
  return messages.map(({role, content, zulip_sources = [], review_links = []}) => {
    const sections = [role === 'user' ? '## You' : '## Assistant', content];
    if (review_links.length) {
      sections.push('### Other open PRs mentioned (review unconfirmed)',
        review_links.map(item => '- ' + item.date + ' · ' + item.url + (item.source !== item.url ? ' · ' + item.source : '')).join('\n'));
    }
    const sources = [];
    for (const source of zulip_sources) {
      const url = aiZulipSourceURL(source.url);
      if (!url) continue;
      const label = [source.sender, source.conversation, source.topic].filter(Boolean).join(' · ') || 'Zulip message';
      const escaped = label.replace(/[\r\n]+/g, ' ').replace(/[\\[\]*_`<>]/g, '\\$&');
      sources.push(`[${escaped}](<${url.href}>)`);
      if (source.quote) sources.push(source.quote.replace(/^/gm, '> '));
    }
    if (sources.length) sections.push('### Zulip sources', ...sources);
    return sections.join('\n\n');
  }).join('\n\n');
}

let aiCopyTimer;

function resetAIChatCopy() {
  clearTimeout(aiCopyTimer);
  const button = $('ai-copy-chat');
  button.disabled = !aiPanel.messages.length || aiPanel.sending;
  button.textContent = 'Copy chat';
  $('ai-copy-fallback').hidden = true;
  $('ai-copy-markdown').value = '';
}

async function copyAIChat() {
  const messages = aiPanel.messages;
  if (!messages.length || aiPanel.sending) return;
  resetAIChatCopy();
  const markdown = aiChatMarkdown(messages);
  const count = messages.length;
  const current = () => messages === aiPanel.messages && count === messages.length && !aiPanel.sending;
  try {
    await navigator.clipboard.writeText(markdown);
    if (!current()) return;
    $('ai-copy-chat').textContent = 'Copied';
    aiCopyTimer = setTimeout(resetAIChatCopy, 2000);
  } catch {
    if (!current()) return;
    const field = $('ai-copy-markdown');
    field.value = markdown;
    $('ai-copy-fallback').hidden = false;
    field.focus();
    field.select();
  }
}

function aiRecentMessages(prompt) {
  const current = {role:'user', content:prompt};
  const history = aiPanel.messages.slice(-20).map(({role, content}) => ({
    role, content:role === 'assistant' ? content.slice(0, 12_000) : content,
  }));
  while (history.length && history.reduce((length, item) => length + item.content.length, prompt.length) > 18_000) {
    history.splice(0, 2);
  }
  return [...history, current];
}

function renderAISection() {
  const history = aiPanel.historyOpen;
  $('ai-history-panel').hidden = !history;
  $('ai-history-toggle').setAttribute('aria-expanded', String(history));
  $('ai-setup').hidden = history || !aiPanel.setup;
  $('ai-chat').hidden = history || aiPanel.setup;
}

function canContinueAIChat() {
  const chat = aiPanel.chat;
  const settings = aiPanel.settings;
  return !chat || (settings && chat.provider === settings.provider &&
    chat.connection === settings.providers[settings.provider].connection);
}

function showAIChat(chat) {
  if (aiPanel.recall !== null) setAIPrompt('');
  aiPanel.chat = chat;
  aiPanel.messages = chat?.messages || [];
  resetAIChatCopy();
  $('ai-messages').replaceChildren();
  $('ai-welcome').hidden = !!aiPanel.messages.length;
  $('ai-more-examples').open = false;
  $('ai-zulip-search').checked = false;
  showAIZulipNote();
  for (const {role, content, zulip_sources, lookups, review_links} of aiPanel.messages) {
    appendAIMessage(role, content, false, zulip_sources, lookups, review_links);
  }
  const transcript = $('ai-transcript');
  transcript.scrollTop = aiPanel.messages.length ? transcript.scrollHeight : 0;
  aiStatus('ai-chat-status', canContinueAIChat() ? '' : 'This chat uses another AI connection. Start a new chat to use the active connection.');
}

function resetAIComposer() {
  if (!phoneAI()) cancelAIVoice();
  setAIWorkItemMode(false);
  setAIPrompt('');
  selectAISources([]);
}

function startAIChat() {
  showAIChat(null);
  showAISetup(false);
  resetAIComposer();
}

async function toggleAIHistory() {
  if (aiPanel.sending || aiPanel.configuring) return;
  if (!phoneAI()) cancelAIVoice();
  aiPanel.historyOpen = !aiPanel.historyOpen;
  const load = ++aiPanel.historyLoad;
  renderAISection();
  if (!aiPanel.historyOpen) return;
  const list = $('ai-history-list');
  list.replaceChildren();
  const publicOnly = state.data?.settings?.hide_private_repositories;
  $('ai-history-privacy').hidden = !publicOnly;
  aiStatus('ai-history-status', 'Loading chats…');
  try {
    const {chats} = await request('/api/ai/chats');
    if (load !== aiPanel.historyLoad) return;
    aiStatus('ai-history-status', chats.length || publicOnly ? '' : 'Your saved chats will appear here.');
    for (const chat of chats) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'ai-history-item';
      if (chat.id === aiPanel.chat?.id) button.setAttribute('aria-current', 'true');
      const title = document.createElement('strong');
      title.textContent = chat.title;
      const date = document.createElement('span');
      date.textContent = `${aiProviders[chat.provider]} · ${formatTime(chat.updated_at)}`;
      button.append(title, date);
      button.onclick = () => openAIChat(chat.id);
      if (phoneAI()) {
        list.append(button);
        continue;
      }
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'ai-history-delete';
      remove.textContent = 'Delete';
      remove.setAttribute('aria-label', 'Delete chat: ' + chat.title);
      const row = document.createElement('div');
      row.className = 'ai-history-row';
      remove.onclick = () => deleteAIChat(chat, row);
      row.append(button, remove);
      list.append(row);
    }
  } catch (error) {
    if (load === aiPanel.historyLoad) aiStatus('ai-history-status', error.message, true);
  }
}

async function deleteAIChat(chat, row) {
  if (!window.confirm('Delete “' + chat.title + '” from this device?\n\nThis removes the entire saved conversation from Workdesk and cannot be undone.')) return;
  const list = $('ai-history-list');
  const buttons = [...list.querySelectorAll('button'), $('ai-history-new'), $('ai-history-toggle'), $('ai-connections')];
  buttons.forEach(button => {button.disabled = true;});
  aiStatus('ai-history-status', 'Deleting chat…');
  try {
    await aiPost('chats/delete', {chat_id:chat.id, updated_at:chat.updated_at});
    row.remove();
    if (aiPanel.recall) setAIPrompt('');
    if (aiPanel.chat?.id === chat.id) showAIChat(null);
    aiStatus('ai-history-status', list.childElementCount ? 'Chat deleted.' : 'No saved chats.');
  } catch (error) {
    aiStatus('ai-history-status', error.message, true);
  } finally {
    buttons.forEach(button => {button.disabled = false;});
  }
}

async function openAIChat(id) {
  const load = aiPanel.historyLoad;
  const list = $('ai-history-list');
  const buttons = list.querySelectorAll('button');
  buttons.forEach(button => {button.disabled = true;});
  try {
    const chat = await request('/api/ai/chats?' + new URLSearchParams({id}));
    if (load !== aiPanel.historyLoad) return;
    showAISetup(false);
    resetAIComposer();
    showAIChat(chat);
  } catch (error) {
    if (load === aiPanel.historyLoad) aiStatus('ai-history-status', error.message, true);
  } finally {
    buttons.forEach(button => {button.disabled = false;});
  }
}

function setAIWorkItemMode(active) {
  aiPanel.extractWorkItems = active;
  setAIZulipConnection(aiPanel.zulipConnection);
  const owner = $('ai-work-item-owner');
  if (active && !owner.value) owner.value = state.data.contributions?.username || '';
  $('ai-work-item-options').hidden = !active;
  $('ai-work-item-toggle').setAttribute('aria-pressed', String(active));
  $('ai-filters').hidden = active;
  $('ai-filters').disabled = active;
  $('ai-send').firstChild.textContent = active ? 'Extract ' : 'Send ';
}

function aiWorkItemRequest(owner) {
  return {role:'user', content:`Extract actionable Daily Work entries owned by @${owner} from the attached meeting notes.
Use the notes as source material. Include one item per distinct action the named person accepted, is doing, or completed.
Skip other people's actions, unassigned proposals, and observations with no action. Keep existing or conditional work explicit.
Give each entry a short, editable action title in the language of the notes (max 300 characters) and a status: todo, doing, or done.
Each entry needs a verbatim excerpt from the notes identifying @${owner} and the action, and the relevant GitHub issue or PR URL copied from the notes if present.
Return only a JSON array with up to 30 entries: [{"title":"…","status":"todo","evidence":"exact excerpt","url":"https://github.com/owner/repo/issues/1"}].
Use an empty string when there is no URL, or [] when there are no matching actions. Do not invent owners, dates, or GitHub links.`};
}

function parseAIWorkItems(reply, notes, owner) {
  let items;
  try {
    const json = reply.trim().replace(/^\x60\x60\x60(?:json)?\s*([\s\S]*?)\s*\x60\x60\x60$/i, '$1');
    items = JSON.parse(json);
    if (!Array.isArray(items) || items.length > 30) throw Error();
  } catch (_) {
    throw Error('The model did not return work items in the expected format. Try extracting again.');
  }
  const mentionsOwner = new RegExp(`(?:^|[^\\w@-])@?${owner}(?![\\w-])`, 'i');
  const sourceLinks = new Set(notes.match(/https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/(?:issues|pull)\/[1-9]\d{0,9}(?!\d)/gi) || []);
  const seen = new Set();
  const verified = [];
  for (const item of items) {
    const title = typeof item?.title === 'string' ? item.title.trim() : '';
    const evidence = typeof item?.evidence === 'string' ? item.evidence.trim() : '';
    if (!title || title.length > 300 || !evidence || evidence.length > 600 || !notes.includes(evidence) ||
        !mentionsOwner.test(evidence) || !Object.hasOwn(DAILY_STATES, item.status)) continue;
    const url = sourceLinks.has(item.url) ? dailyGitHubItem(item.url)?.key || '' : '';
    const key = title.toLowerCase() + '\n' + url;
    if (seen.has(key)) continue;
    seen.add(key);
    verified.push({title,evidence,url,status:item.status});
  }
  if (items.length && !verified.length) throw Error('The model did not quote a matching owner and action. Check the handle in the notes and try again.');
  return verified;
}

function appendAIWorkItems(items, owner) {
  if (!items.length) {
    appendAIMessage('assistant', `No actions owned by @${owner} were found in the notes.`);
    return;
  }
  const zone = workspaceTimeZone(state.data.settings);
  const report = state.view === 'daily-work' ? dailyView.report : null;
  const local = workspaceTimeParts(new Date(), zone);
  const defaultTime = report ? dailyEntryTime(report) : local.day + 'T' + dailySelectedRange(local.day, null).from;
  const form = document.createElement('form');
  form.className = 'ai-work-item-review';
  form.innerHTML = `<fieldset>
    <legend>Work items for @${esc(owner)}</legend>
    <label>Item date and time (${esc(workspaceTimeZoneLabel(zone, state.data.settings))})
      <input name="timestamp" type="datetime-local" required value="${defaultTime}">
    </label>
    ${items.map((item, index) => `<div class="ai-work-item-row">
      <label class="ai-work-item-select"><input type="checkbox" name="include" checked> Include item ${index + 1}</label>
      <label>Title <input name="title" type="text" maxlength="300" value="${esc(item.title)}"></label>
      <label>Status <select name="status">${Object.entries(DAILY_STATES).map(([key, [,label]]) =>
        `<option value="${key}"${key === item.status ? ' selected' : ''}>${label}</option>`).join('')}</select></label>
      <blockquote>${esc(item.evidence)}</blockquote>
      ${item.url ? `<a href="${esc(item.url)}" target="_blank" rel="noopener noreferrer">Open source on GitHub ↗</a>` : ''}
    </div>`).join('')}
    <button type="submit" class="button button-primary">Add selected to Daily Work</button>
  </fieldset><p class="ai-note" role="status"></p>`;
  form.onsubmit = async event => {
    event.preventDefault();
    const fieldset = form.querySelector('fieldset');
    if (fieldset.disabled) return;
    const status = form.querySelector('[role=status]');
    status.classList.remove('ai-error');
    try {
      const timestamp = dateTimeInWorkspace(form.elements.timestamp.value, zone);
      const entries = [...form.querySelectorAll('.ai-work-item-row')].flatMap((row, index) =>
        row.querySelector('[name=include]').checked ? [{
          title:row.querySelector('[name=title]').value, status:row.querySelector('[name=status]').value,
          url:items[index].url, timestamp,
        }] : []);
      if (!entries.length) throw Error('Select at least one work item.');
      fieldset.disabled = true;
      status.textContent = 'Saving selected work items…';
      const saved = await request('/api/daily-work/entries/batch', {method:'POST',body:JSON.stringify({entries})});
      status.textContent = `${saved.added} added to Daily Work` + (saved.existing ? ` · ${saved.existing} already saved for that date and time` : '');
      dailyView.key = '';
      renderDailyWork();
    } catch (error) {
      fieldset.disabled = false;
      status.classList.add('ai-error');
      status.textContent = error.message;
    }
  };
  $('ai-messages').append(form);
  $('ai-transcript').scrollTop = form.offsetTop - $('ai-transcript').offsetTop;
}

function offerAIZulipSearch() {
  aiStatus('ai-chat-status', 'Zulip search is off. Searching sends matching messages to your selected model.');
  const search = aiTextButton('Search Zulip and retry');
  search.onclick = () => {
    if (!aiPanel.zulipConnection || aiPanel.extractWorkItems) return;
    $('ai-zulip-search').checked = true;
    showAIZulipNote();
    $('ai-compose').requestSubmit($('ai-send'));
  };
  $('ai-chat-status').append(' ', search);
}

function pendingText(parts) {
  return parts.map(part => part.draft.trim()).join('\n\n');
}

function displayPending(turn) {
  turn.message?.remove();
  turn.message = appendAIMessage('user', pendingText(turn.parts));
}

function restorePending(turn) {
  turn.message?.remove();
  $('ai-welcome').hidden = !!$('ai-messages').childElementCount;
  const draft = $('ai-prompt').value;
  const original = turn.parts.map(part => part.draft).join('\n\n');
  setAIPrompt(draft ? original + '\n\n' + draft : original,
    aiPanel.dictatedDraft || turn.parts.some(part => part.dictated));
}

async function interruptAIAnalysis(turn, id) {
  try {
    let result = await aiPost('chat/interrupt', {turn_id:id});
    if (!result.interrupted && turn.id === id) {
      // The first chat request may still be reaching the server.
      await new Promise(resolve => setTimeout(resolve, 150));
      if (turn.id === id) result = await aiPost('chat/interrupt', {turn_id:id});
    }
    if (turn.id !== id || aiPanel.pending !== turn || (!phoneAI() && aiRecording)) return;
    aiStatus('ai-chat-status', result.interrupted ? 'Updating the analysis with your additions…'
      : 'Finishing the previous answer. Your addition will follow automatically.');
  } catch {
    // Only the original chat response can confirm that no answer was saved.
    if (aiPanel.pending === turn && turn.id === id) {
      aiStatus('ai-chat-status', 'Could not interrupt the reply. Your addition is queued.');
    }
  }
}

function addToAIAnalysis(turn, draft, dictated) {
  const part = {draft, dictated};
  if (pendingText([...turn.parts, part]).length > 18_000) {
    aiStatus('ai-chat-status', 'Combined message exceeds 18,000 characters. Shorten the addition or send it after the reply.', true);
    return;
  }
  turn.parts.push(part);
  displayPending(turn);
  setAIPrompt('');
  aiStatus('ai-chat-status', 'Adding details to the current request…');
  if (turn.id && !turn.interrupting) {
    turn.interrupting = true;
    void interruptAIAnalysis(turn, turn.id);
  }
}

async function runAIAnalysis(turn, settings) {
  const {provider, connection} = settings;
  const sources = aiSources();
  const contextOnly = sources.length && !settings.search_zulip && !$('ai-auto-lookup').checked;
  let snapshot;
  const range = aiRange();
  if (range.start > range.end) throw Error('Choose a start date on or before the end date.');
  const context = await buildAIContext(state.data, sources, range, data => {snapshot = data;});
  while (turn.parts.length) {
    const count = turn.parts.length;
    const text = pendingText(turn.parts);
    turn.id = crypto.randomUUID().replaceAll('-', '');
    turn.interrupting = false;
    const payload = {...settings, work_queries:true, messages:aiRecentMessages(text), context, turn_id:turn.id,
      chat_id:aiPanel.chat?.id ?? null, revision:aiPanel.messages.length};
    if (!sources.length && range.start && range.end) payload.work_range = {start:range.start, end:range.end};
    if (contextOnly) {
      payload.context_only = true;
      const starter = count === 1 && !turn.parts[0].dictated ? turn.starter : null;
      const records = snapshot?.groupsByView && aiWorkSnapshot(snapshot, starter, sources, range);
      if (records) {
        payload.work_snapshot = true;
        payload.context = records;
      }
    }
    if (contextOnly && sources.length === 1 && snapshot?.dailyReport) {
      const preset = ['daily','standup'].includes(turn.starter) && count === 1 && !turn.parts[0].dictated;
      const summary = {...aiDailySummary(snapshot.dailyReport), missing_roles:snapshot.missingRoles,
        partial:snapshot.partial, standup:preset && turn.starter === 'standup'};
      // Typed questions retain the full attachment for follow-ups and specific filters.
      payload.daily_summary = preset ? true : summary;
      if (preset) payload.context = JSON.stringify(summary);
    }
    if (turn.parts.some(part => part.dictated)) payload.dictated = true;
    if (count > 1) payload.refined = true;
    if (phoneAI() || !aiRecording) {
      aiStatus('ai-chat-status', count > 1 ? 'Analyzing your combined request…'
        : 'Analyzing… You can send more details to update this answer.');
    }
    if (state.data?.settings?.hide_private_repositories) payload.hide_private_repositories = true;
    const reply = await aiPost('chat', payload);
    turn.id = null;
    if (reply.interrupted && turn.parts.length > count) continue;
    if (reply.interrupted) throw Error('The analysis was interrupted. Send your message to retry.');
    if (reply.zulip_required) {
      const editing = !!$('ai-prompt').value || (!phoneAI() && aiRecording);
      restorePending(turn);
      if (editing) aiStatus('ai-chat-status', 'Review your draft and enable Zulip search before resending.');
      else offerAIZulipSearch();
      return;
    }
    // If the server had already saved this answer, send any late additions
    // against its new revision. Never repeat a completed work-item action.
    turn.parts.splice(0, count);
    turn.starter = null;
    if (turn.parts.length) {
      turn.message.remove();
      appendAIMessage('user', text);
    }
    aiPanel.chat = {id:reply.chat_id, provider, connection};
    aiPanel.messages.push({role:'user', content:text}, {role:'assistant', content:reply.reply,
      zulip_sources:reply.zulip_sources, lookups:reply.lookups, review_links:reply.review_links});
    const message = appendAIMessage('assistant', reply.reply, true, reply.zulip_sources, reply.lookups, reply.review_links);
    if (snapshot) message.querySelector('.ai-message-content').after(aiSnapshotDetails(snapshot));
    if (reply.review_fallback) appendSavedAIReviews(message, reply.review_fallback);
    if (reply.daily_work_saved) {
      dailyView.key = '';
      renderDailyWork();
    }
    turn.message = null;
    if (turn.parts.length) displayPending(turn);
  }
  if (phoneAI() || !aiRecording) aiStatus('ai-chat-status', '');
}

async function sendAIMessage(event) {
  event.preventDefault();
  const draft = $('ai-prompt').value;
  const prompt = draft.trim();
  if (!prompt || (!phoneAI() && aiRecording) || aiPanel.configuring) return;
  if (aiPanel.pending) return addToAIAnalysis(aiPanel.pending, draft, aiPanel.dictatedDraft);
  if (aiPanel.sending) return;
  if (prompt.length > $('ai-prompt').maxLength) {
    showAIDraftLimit();
    return;
  }
  if (!canContinueAIChat()) {
    aiStatus('ai-chat-status', 'Start a new chat to send a message using the active connection.', true);
    return;
  }
  const extracting = aiPanel.extractWorkItems;
  const dictated = aiPanel.dictatedDraft;
  const searchZulip = !extracting && aiPanel.zulipConnection && $('ai-zulip-search').checked;
  if (!aiReady()) {
    if (phoneAI()) {
      aiStatus('ai-chat-status', 'Check the model on your Mac, then reopen DeskMate.', true);
      return;
    }
    showAISetup(true);
    return;
  }
  const owner = extracting ? $('ai-work-item-owner').value.trim().replace(/^@/, '') : '';
  if (extracting && !/^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$/.test(owner)) {
    aiStatus('ai-chat-status', 'Enter the GitHub handle used for you in the notes.', true);
    $('ai-work-item-owner').focus();
    return;
  }
  const settings = aiPanel.settings;
  const provider = settings.provider;
  const connection = settings.providers[provider].connection;
  const turn = {parts:[{draft, dictated}], starter:aiPanel.starter};
  aiPanel.sending = true;
  aiPanel.pending = extracting ? null : turn;
  resetAIChatCopy();
  if (!phoneAI()) showAIVoice('');
  const restoreFocus = !phoneAI() && [$('ai-prompt'), $('ai-send')].includes(globalThis.document?.activeElement);
  const controls = ['ai-new','ai-history-toggle','ai-connections','ai-work-item-toggle','ai-work-item-owner','ai-zulip-search'];
  if (extracting) controls.push('ai-send', 'ai-prompt');
  else $('ai-send').firstChild.textContent = 'Add details ';
  for (const id of controls) $(id).disabled = true;
  showAISourceOptions(false);
  $('ai-filters').disabled = true;
  aiStatus('ai-chat-status', 'Preparing your message…');
  displayPending(turn);
  setAIPrompt('');
  try {
    if (extracting) {
      const reply = await aiPost('chat', {provider, connection, messages:[aiWorkItemRequest(owner)],
        ...(state.data?.settings?.hide_private_repositories ? {hide_private_repositories:true} : {}),
        context:prompt, ...(dictated ? {dictated:true} : {})});
      appendAIWorkItems(parseAIWorkItems(reply.reply, prompt, owner), owner);
      setAIWorkItemMode(false);
      aiStatus('ai-chat-status', '');
    } else {
      const options = {provider, connection};
      if (aiPanel.zulipConnection) options.zulip_connection = aiPanel.zulipConnection;
      if (searchZulip) options.search_zulip = true;
      await runAIAnalysis(turn, options);
    }
  } catch (error) {
    if (turn.parts.length) restorePending(turn);
    aiStatus('ai-chat-status', error.message, true);
  } finally {
    aiPanel.pending = null;
    aiPanel.sending = false;
    if (!extracting) $('ai-send').firstChild.textContent = 'Send ';
    resetAIChatCopy();
    for (const id of controls) $(id).disabled = false;
    $('ai-filters').disabled = aiPanel.extractWorkItems;
    if (!phoneAI()) showAIVoice(aiRecording?.phase || '');
    if (restoreFocus && document.activeElement === document.body && !$('ai-panel').hidden && !aiRecording) {
      $('ai-prompt').focus({preventScroll:true});
    }
  }
}

function applyAIStarter(key) {
  if (!Object.hasOwn(aiStarters, key) || aiPanel.sending || aiPanel.configuring) return;
  const starter = aiStarters[key];
  const prompt = $('ai-prompt');
  const untouched = Object.values(aiStarters).some(example => example.prompt === prompt.value);
  if (prompt.value.trim() && !untouched && !window.confirm('Replace your draft with this example?')) return;
  setAIWorkItemMode(false);
  if (!aiPanel.rangeEdited && starter.sources.includes('daily') && state.view === 'daily-work' && dailyView.report) {
    setAIRange(dailyView.report);
  }
  selectAISources(starter.sources);
  setAIPrompt(starter.prompt);
  aiPanel.starter = key;
  prompt.focus();
}

function bindAIMove(target, handle, key) {
  const position = (right, bottom) => {
    target.style.setProperty('--ai-right', Math.round(right) + 'px');
    target.style.setProperty('--ai-bottom', Math.round(bottom) + 'px');
  };
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    if (Number.isFinite(saved?.right) && Number.isFinite(saved?.bottom)) position(saved.right, saved.bottom);
  } catch (_) { /* Use the default corner when storage is unavailable. */ }

  function offsets() {
    const rect = target.getBoundingClientRect();
    return {right:document.documentElement.clientWidth - rect.right, bottom:window.innerHeight - rect.bottom};
  }
  let drag = null, moved = false;
  handle.onpointerdown = event => {
    if (!event.isPrimary || event.button !== 0 || (handle !== target && event.target.closest('button'))) return;
    moved = false;
    drag = {id:event.pointerId, x:event.clientX, y:event.clientY, ...offsets()};
    handle.setPointerCapture(event.pointerId);
  };
  handle.onpointermove = event => {
    if (drag?.id !== event.pointerId) return;
    const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
    if (!moved && Math.hypot(dx, dy) < 5) return;
    moved = true;
    position(drag.right - dx, drag.bottom - dy);
  };
  handle.onlostpointercapture = event => {
    if (drag?.id !== event.pointerId) return;
    drag = null;
    if (!moved) return;
    // Save the visible position, including any clamping at the viewport edges.
    const {right, bottom} = offsets();
    position(right, bottom);
    try { localStorage.setItem(key, JSON.stringify({right, bottom})); } catch (_) {}
  };
  if (target === handle) {
    // A drag can produce a click on release. Keyboard activation has no click count.
    handle.onclick = event => {
      if (!moved || !event.detail) toggleAI($('ai-panel').hidden);
    };
    return;
  }
  handle.ondblclick = event => {
    if (event.target.closest('button')) return;
    position(0, 0);
    try { localStorage.removeItem(key); } catch (_) {}
  };
}

function bindAIPanelResize() {
  const panel = $('ai-panel');
  const handle = $('ai-resize');
  const key = 'workdesk.ai.panelSize';
  const resize = (width, height) => {
    panel.style.setProperty('--ai-panel-width', Math.round(width) + 'px');
    panel.style.setProperty('--ai-panel-height', Math.round(height) + 'px');
  };
  const save = () => {
    const {width, height} = panel.getBoundingClientRect();
    try {
      localStorage.setItem(key, JSON.stringify({width, height}));
    } catch (_) { /* The current tab still keeps the adjusted size. */ }
  };
  try {
    const size = JSON.parse(localStorage.getItem(key));
    if (size && Number.isFinite(size.width) && Number.isFinite(size.height)) resize(size.width, size.height);
  } catch (_) { /* Use the default size if storage is unavailable. */ }

  let drag = null;
  handle.onpointerdown = event => {
    if (!event.isPrimary || event.button !== 0) return;
    const {width, height} = panel.getBoundingClientRect();
    drag = {id:event.pointerId, x:event.clientX, y:event.clientY, width, height};
    handle.setPointerCapture(event.pointerId);
    event.preventDefault();
  };
  handle.onpointermove = event => {
    if (drag?.id !== event.pointerId) return;
    resize(drag.width + drag.x - event.clientX, drag.height + drag.y - event.clientY);
  };
  handle.onlostpointercapture = event => {
    if (drag?.id !== event.pointerId) return;
    drag = null;
    save();
  };
  handle.onkeydown = event => {
    const delta = {ArrowLeft:[24,0], ArrowRight:[-24,0], ArrowUp:[0,24], ArrowDown:[0,-24]}[event.key];
    if (!delta) return;
    event.preventDefault();
    const {width, height} = panel.getBoundingClientRect();
    resize(width + delta[0], height + delta[1]);
    save();
  };
}

function canRecallAIPrompt(prompt, recall) {
  if (prompt.disabled || (aiPanel.sending && !aiPanel.pending) || aiPanel.configuring || (!phoneAI() && aiRecording)) return false;
  if (!prompt.value) return true;
  return recall?.page[recall.index]?.text === prompt.value &&
    prompt.selectionStart === prompt.value.length && prompt.selectionEnd === prompt.value.length;
}

async function recallAIPrompt(event) {
  if (!['ArrowUp', 'ArrowDown'].includes(event.key) || event.defaultPrevented || event.isComposing ||
      event.keyCode === 229 || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return;
  const prompt = $('ai-prompt');
  if (!canRecallAIPrompt(prompt, aiPanel.recall)) {
    aiPanel.recall = null;
    return;
  }
  if (event.repeat && !prompt.value) return;
  event.preventDefault();
  // Keep only one page in memory. Queue fast keystrokes while a page is loading.
  const recall = aiPanel.recall ??= {page:[], index:0, steps:[]};
  recall.steps.push(event.key === 'ArrowUp' ? -1 : 1);
  if (recall.steps.length > 1) return;
  try {
    while (recall.steps.length) {
      const step = recall.steps[0];
      let next = recall.index + step;
      if (!recall.page[next]) {
        const cursor = recall.page[recall.index]?.id || 0;
        const direction = step < 0 ? 'before' : 'after';
        const {prompts} = await request('/api/ai/prompts?' + direction + '=' + cursor);
        if (aiPanel.recall !== recall) return;
        if (!canRecallAIPrompt(prompt, recall)) {
          aiPanel.recall = null;
          return;
        }
        if (!prompts.length) {
          if (!cursor || step > 0) {
            setAIPrompt('');
            return;
          }
          // Already at the oldest saved prompt.
          recall.steps.shift();
          continue;
        }
        recall.page = step < 0 ? prompts.reverse() : prompts;
        next = step < 0 ? recall.page.length - 1 : 0;
      }
      recall.index = next;
      setAIPrompt(recall.page[next].text);
      aiPanel.recall = recall;
      prompt.setSelectionRange(prompt.value.length, prompt.value.length);
      recall.steps.shift();
    }
  } catch (error) {
    if (aiPanel.recall !== recall) return;
    aiPanel.recall = null;
    aiStatus('ai-chat-status', 'Could not load saved prompts. ' + error.message, true);
  }
}

function sendAIWithShortcut(event) {
  // Some input methods use key code 229 for Enter while composing text.
  if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || event.key !== 'Enter'
      || !event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
  event.preventDefault();
  const send = $('ai-send');
  if (!event.repeat && !send.disabled) send.form.requestSubmit(send);
}

function bindAIPreferences() {
  const preferences = $('ai-preferences');
  preferences.classList.remove('hidden');
  for (const button of preferences.querySelectorAll('[data-provider]')) {
    button.onclick = async () => {
      if (aiPanel.loading || aiPanel.configuring || aiPanel.sending) {
        aiStatus('ai-current-provider', 'Wait for the current request to finish.', true);
        return;
      }
      if ($('ai-panel').hidden) await toggleAI(true);
      if (!aiPanel.settings || $('ai-panel').hidden) return;
      fillAISetup(button.dataset.provider);
      aiStatus('ai-setup-status', '');
      showAISetup(true);
      if (button.dataset.provider === 'chatgpt' && aiPanel.settings.chatgpt.eligible && !aiPanel.models.length) {
        await loadAIModels();
      }
    };
  }
}

function bindAIAssistant() {
  if (!phoneAI()) {
    bindAIVoice();
    bindAIPreferences();
  }
  const panel = $('ai-panel'), launch = $('ai-launch');
  bindAIMove(panel, panel.querySelector('.ai-header'), 'workdesk.ai.panelPosition');
  bindAIMove(launch, launch, 'workdesk.ai.launchPosition');
  bindAIPanelResize();
  const prompt = $('ai-prompt');
  prompt.addEventListener('input', () => {
    aiPanel.starter = null;
    aiPanel.recall = null;
    if (!prompt.value.trim()) aiPanel.dictatedDraft = false;
    resizeAIPrompt();
  });
  for (const type of ['pointerdown', 'compositionstart']) {
    prompt.addEventListener(type, () => { aiPanel.recall = null; });
  }
  prompt.addEventListener('blur', () => {
    if (aiPanel.recall?.steps.length) aiPanel.recall = null;
  });
  prompt.addEventListener('keydown', recallAIPrompt);
  prompt.addEventListener('keydown', sendAIWithShortcut);
  let promptWidth;
  new ResizeObserver(([entry]) => {
    if (entry.contentRect.width === promptWidth) return;
    promptWidth = entry.contentRect.width;
    resizeAIPrompt();
  }).observe(prompt);
  $('ai-close').onclick = () => toggleAI(false);
  $('ai-history-toggle').onclick = toggleAIHistory;
  $('ai-history-new').onclick = startAIChat;
  $('ai-panel').addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.defaultPrevented) {
      event.stopPropagation();
      toggleAI(false);
    }
  });
  $('ai-connections').onclick = () => {
    if (aiPanel.settings) fillAISetup(aiPanel.settings.provider);
    showAISetup(!aiPanel.setup);
  };
  $('ai-back').onclick = () => showAISetup(false);
  $('ai-provider').onchange = event => {
    aiStatus('ai-setup-status', '');
    fillAISetup(event.target.value);
  };
  $('ai-oauth-start').onclick = startAIAuth;
  $('ai-models').onclick = loadAIModels;
  $('ai-disconnect').onclick = disconnectAI;
  $('ai-settings-form').onsubmit = saveAIConnection;
  $('ai-compose').onsubmit = sendAIMessage;
  $('ai-work-item-toggle').onclick = () => {
    setAIWorkItemMode(!aiPanel.extractWorkItems);
    (aiPanel.extractWorkItems ? $('ai-work-item-owner') : $('ai-prompt')).focus();
  };
  for (const id of ['ai-start-date','ai-end-date','ai-from-time','ai-to-time']) {
    $(id).oninput = () => { aiPanel.rangeEdited = true; };
  }
  $('ai-source-auto').onclick = () => selectAISources([]);
  $('ai-source-daily').onclick = () => selectAISources(['daily']);
  $('ai-context-summary').onclick = () => showAISourceOptions($('ai-context').hidden);
  $('ai-context-options').onchange = renderAISources;
  $('ai-auto-lookup').onchange = showAIZulipNote;
  $('ai-zulip-search').onchange = showAIZulipNote;
  $('ai-new').onclick = startAIChat;
  $('ai-copy-chat').onclick = copyAIChat;
  $('ai-chat').addEventListener('keydown', selectAIChatText);
  $('ai-more-examples').ontoggle = event => {
    if (event.target.open) event.target.scrollIntoView({block:'nearest'});
  };
  $('ai-panel').querySelectorAll('[data-ai-starter]').forEach(button => {
    button.onclick = () => applyAIStarter(button.dataset.aiStarter);
  });
}

function selectAIChatText(event) {
  if (event.defaultPrevented || event.isComposing || event.altKey || event.shiftKey
      || event.ctrlKey === event.metaKey || event.key.toLowerCase() !== 'a') return;
  const target = event.target;
  if (target === $('ai-prompt')) {
    event.preventDefault();
    target.select();
  } else if (!target.isContentEditable && !target.matches('input, textarea, select')) {
    event.preventDefault();
    window.getSelection()?.selectAllChildren($('ai-messages'));
  }
}
