'use strict';

const aiProviders = {
  chatgpt:'ChatGPT plan', openai:'OpenAI API', claude:'Claude API', compatible:'Compatible API',
};
const aiPanel = {
  settings:null, messages:[], models:[], sending:false, configuring:false,
  loading:false, setup:false, initializedRange:false, poll:null,
};
const aiStarters = {
  daily: {sources:['daily'], prompt:'Summarize my Daily Work in this date range. Group completed work, work in progress, and reviews, with links.'},
  prs: {sources:['prs'], prompt:'Give me an overview of my open pull requests and requested reviews. Highlight blockers and next steps.'},
  notifications: {sources:['notifications'], prompt:'Summarize my notifications in this date range. Tell me what I should look at first and why.'},
  annual: {sources:['contributions','completed'], prompt:'Draft my annual work report using this year’s records. Group related work, link evidence, and flag where I should add impact or results.'},
};

const aiPost = (path, payload = {}) => request('/api/ai/' + path, {method:'POST', body:JSON.stringify(payload)});
const aiSources = () => [...$('ai-context-options').querySelectorAll('input:checked')].map(input => input.value);

function aiStatus(id, text, error = false) {
  const status = $(id);
  status.hidden = !text;
  status.textContent = text;
  status.classList.toggle('ai-error', error);
}

function aiReady() {
  const settings = aiPanel.settings;
  if (!settings) return false;
  const connection = settings.providers[settings.provider];
  if (!connection.model) return false;
  if (settings.provider === 'chatgpt') return settings.chatgpt.eligible;
  return settings.provider === 'compatible' || connection.has_key;
}

function renderAIDock(data) {
  $('ai-dock').hidden = !!(data.hosted || data.phone_access?.remote);
  $('ai-voice').hidden = data.platform !== 'darwin';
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

function renderAISources() {
  const sources = aiSources();
  const zone = workspaceTimeZone(state.data.settings);
  $('ai-context-summary').textContent = sources.length ? 'Workdesk context · ' + sources.map(key => AI_SOURCES[key]).join(', ')
    : 'Workdesk context · Off';
  $('ai-hours').hidden = !sources.includes('daily');
  const provider = aiPanel.settings?.provider;
  const destination = provider === 'compatible' ? new URL(aiPanel.settings.providers.compatible.endpoint).host
    : aiProviders[provider] || 'the connected model';
  const ranges = 'Dates use ' + workspaceTimeZoneLabel(zone) + '. Open PRs and issues show the current snapshot.';
  $('ai-context-note').textContent = sources.length
    ? `Selected titles, statuses, dates and links are sent to ${destination} with this message. ${ranges}`
    : 'Only this conversation is sent. Select sources to include current Workdesk records.';
}

function applyAISettings(settings) {
  const previous = aiPanel.settings;
  aiPanel.settings = settings;
  if (previous && (previous.provider !== settings.provider ||
      previous.providers[previous.provider].connection !== settings.providers[settings.provider].connection)) {
    $('ai-messages').replaceChildren();
    aiPanel.messages = [];
    $('ai-welcome').hidden = false;
  }
  const current = settings.providers[settings.provider];
  const label = aiReady() ? `${aiProviders[settings.provider]} · ${current.model}` : 'Connect a model to start';
  $('ai-connection-label').textContent = label;
  $('ai-connection-label').title = label;
  $('ai-plan-usage').hidden = !(settings.provider === 'chatgpt' && aiReady());
  renderAISources();
}

function fillAISetup(provider) {
  const settings = aiPanel.settings;
  const configuration = settings.providers[provider];
  const chatgpt = provider === 'chatgpt';
  const auth = settings.chatgpt;
  $('ai-provider').value = provider;
  $('ai-oauth-controls').hidden = !chatgpt;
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
  $('ai-key-field').hidden = chatgpt;
  $('ai-key').value = '';
  $('ai-key').placeholder = configuration.has_key ? 'Key saved · leave blank to keep it'
    : provider === 'compatible' ? 'Optional for local models' : 'Enter your API key';
  $('ai-model-field').hidden = chatgpt;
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

function setAIPrompt(value) {
  $('ai-prompt').value = value;
  resizeAIPrompt();
}

function showAISetup(show) {
  if (show) cancelAIVoice();
  aiPanel.setup = show;
  $('ai-setup').hidden = !show;
  $('ai-chat').hidden = show;
  $('ai-connections').setAttribute('aria-pressed', String(show));
  if ($('ai-panel').hidden) return;
  if (show) $('ai-provider').focus();
  else $('ai-prompt').focus();
}

async function loadAISettings() {
  applyAISettings(await request('/api/ai/settings'));
  fillAISetup(aiPanel.settings.provider);
  return aiPanel.settings;
}

async function toggleAI(open) {
  $('ai-panel').hidden = !open;
  $('ai-launch').setAttribute('aria-expanded', String(open));
  if (!open) {
    cancelAIVoice();
    $('ai-launch').focus();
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
    if (settings.chatgpt.pending) pollAIAuth();
    showAISetup(aiPanel.setup);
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
    const settings = await aiPost('settings', {provider, model, endpoint:$('ai-endpoint').value, key:$('ai-key').value});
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

function appendAIMessage(role, text) {
  const message = document.createElement('article');
  message.className = 'ai-message ai-' + role;
  const label = document.createElement('span');
  label.className = 'ai-message-label';
  label.textContent = role === 'user' ? 'You' : 'Assistant';
  const content = document.createElement('p');
  content.textContent = text;
  message.append(label, content);
  if (role === 'assistant') {
    const copy = document.createElement('button');
    copy.type = 'button';
    copy.textContent = 'Copy response';
    copy.className = 'ai-text-button';
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(text);
        copy.textContent = 'Copied';
      } catch (_) {
        aiStatus('ai-chat-status', 'Clipboard unavailable. You can select and copy the response.', true);
      }
    };
    message.append(copy);
  }
  $('ai-welcome').hidden = true;
  $('ai-messages').append(message);
  const transcript = $('ai-transcript');
  transcript.scrollTop = role === 'assistant' ? message.offsetTop - transcript.offsetTop : transcript.scrollHeight;
  return message;
}

function aiRecentMessages(prompt) {
  const current = {role:'user', content:prompt};
  const history = aiPanel.messages.slice(-20);
  while (history.length && history.reduce((length, item) => length + item.content.length, prompt.length) > 18_000) {
    history.splice(0, 2);
  }
  return [...history, current];
}

async function sendAIMessage(event) {
  event.preventDefault();
  const draft = $('ai-prompt').value;
  const prompt = draft.trim();
  if (!prompt || aiRecording || aiPanel.sending || aiPanel.configuring) return;
  if (!aiReady()) {
    showAISetup(true);
    return;
  }
  const settings = aiPanel.settings;
  const provider = settings.provider;
  const connection = settings.providers[provider].connection;
  const messages = aiRecentMessages(prompt);
  aiPanel.sending = true;
  showAIVoice('');
  for (const id of ['ai-send','ai-prompt','ai-new','ai-connections']) $(id).disabled = true;
  $('ai-context').open = false;
  aiStatus('ai-chat-status', 'Preparing your message…');
  const sent = appendAIMessage('user', prompt);
  setAIPrompt('');
  try {
    const context = await buildAIContext(state.data, aiSources(), aiRange());
    aiStatus('ai-chat-status', 'Waiting for ' + aiProviders[provider] + '…');
    const reply = await aiPost('chat', {provider, connection, messages, context});
    appendAIMessage('assistant', reply.reply);
    aiPanel.messages = [...messages, {role:'assistant', content:reply.reply.slice(0, 12_000)}];
    aiStatus('ai-chat-status', '');
  } catch (error) {
    sent.remove();
    $('ai-welcome').hidden = !!aiPanel.messages.length;
    if (!$('ai-prompt').value) setAIPrompt(draft);
    aiStatus('ai-chat-status', error.message, true);
  } finally {
    aiPanel.sending = false;
    for (const id of ['ai-send','ai-prompt','ai-new','ai-connections']) $(id).disabled = false;
    showAIVoice('');
  }
}

function applyAIStarter(key) {
  const starter = aiStarters[key];
  $('ai-context-options').querySelectorAll('input').forEach(input => {input.checked = starter.sources.includes(input.value);});
  if (key === 'annual') {
    const zone = workspaceTimeZone(state.data.settings);
    const today = workspaceTimeParts(new Date(), zone).day;
    setAIRange({...aiRange(), start:today.slice(0, 4) + '-01-01', end:today});
  } else if (key === 'daily' && state.view === 'daily-work' && dailyView.report) {
    setAIRange(dailyView.report);
  }
  renderAISources();
  $('ai-context').open = true;
  setAIPrompt(starter.prompt);
  $('ai-prompt').focus();
}

function bindAIAssistant() {
  bindAIVoice();
  const prompt = $('ai-prompt');
  prompt.addEventListener('input', resizeAIPrompt);
  let promptWidth;
  new ResizeObserver(([entry]) => {
    if (entry.contentRect.width === promptWidth) return;
    promptWidth = entry.contentRect.width;
    resizeAIPrompt();
  }).observe(prompt);
  $('ai-launch').onclick = () => toggleAI($('ai-panel').hidden);
  $('ai-close').onclick = () => toggleAI(false);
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
  $('ai-context-options').onchange = renderAISources;
  $('ai-new').onclick = () => {
    cancelAIVoice();
    aiPanel.messages = [];
    $('ai-messages').replaceChildren();
    $('ai-welcome').hidden = false;
    setAIPrompt('');
    $('ai-context-options').querySelectorAll('input').forEach(input => {input.checked = false;});
    renderAISources();
    aiStatus('ai-chat-status', '');
    $('ai-prompt').focus();
  };
  $('ai-panel').querySelectorAll('[data-ai-starter]').forEach(button => {
    button.onclick = () => applyAIStarter(button.dataset.aiStarter);
  });
}
