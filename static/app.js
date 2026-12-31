'use strict';

// Cache appearance for first paint; the database stores the saved preference.
const AVAILABLE_THEMES = new Set(Array.from(document.getElementById('theme-select').options, option => option.value));
let notificationData = null;
let notificationRequest = null;
let selectedTheme = 'system';
try { selectedTheme = localStorage.getItem('github-workdesk-theme') || 'system'; } catch (_) {}
if (!AVAILABLE_THEMES.has(selectedTheme)) selectedTheme = 'system';
function applyTheme(theme, persist = true) {
  if (!AVAILABLE_THEMES.has(theme)) return;
  selectedTheme = theme;
  const dark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  document.documentElement.dataset.theme = theme === 'system' ? (dark ? 'github-dark' : 'github-light') : theme;
  document.documentElement.dataset.themePreference = theme;
  if (persist) try { localStorage.setItem('github-workdesk-theme', theme); } catch (_) {}
  document.getElementById('theme-select').value = theme;
  document.getElementById('quick-theme-select').value = theme;
}
applyTheme(selectedTheme, false);
if (window.matchMedia) {
  const preference = window.matchMedia('(prefers-color-scheme: dark)');
  if (preference.addEventListener) preference.addEventListener('change', () => {
    if (selectedTheme === 'system') applyTheme('system', false);
  });
}
const state = {data:null, view:'overview', limit:30, filter:defaultTaskFilters('overview'), editing:null, poll:null};
const $ = id => document.getElementById(id);
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const short = (s,n=90) => String(s||'').length>n ? String(s).slice(0,n-1)+'…' : String(s||'');
const localDate = dt => {const d=new Date(dt);return isNaN(+d)?'':`${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`};
const dateToday = () => localDate(new Date());
const relativeDate = input => {if(!input)return '—';const time=new Date(input).getTime();if(!time)return '—';const days=Math.floor((Date.now()-time)/86400000);if(days<0)return 'Future';if(days===0)return 'Today';if(days===1)return 'Yesterday';if(days<14)return `${days}d ago`;return new Date(time).toLocaleDateString('en-AU',{day:'numeric',month:'short',year:days>365? 'numeric':undefined})};
const formatTime = d => new Date(d).toLocaleString('en-AU',{timeZone:workspaceTimeZone(state.data?.settings),day:'numeric',month:'short',year:'numeric',hour:'numeric',minute:'2-digit'});
const isFinished = t => t.source==='manual' ? t.local_status==='done' : ['merged','closed','closed_unknown'].includes(t.github_state) || (!t.role_author && !t.role_review && !t.role_assigned && (t.was_review_requested || t.local_status==='unassigned'));
const isSnoozed = t => !!t.snoozed_until && t.snoozed_until>=dateToday();
const priorityText = v => ({1:'High',2:'Medium',3:'Low'})[v] || 'Medium';
const inScope = t => t.source==='manual' || state.filter.repo==='all' || (state.filter.repo==='focus' ? (!(state.data.settings.focus_orgs||[]).length || (state.data.settings.focus_orgs||[]).some(o=>t.repo.split('/')[0].toLowerCase()===o.toLowerCase())) : t.repo===state.filter.repo);
const mainItems = () => state.data.tasks.filter(inScope);
function counts(){const ts=mainItems();return {reviews:ts.filter(t=>t.role_review&&!isFinished(t)).length,prs:ts.filter(t=>t.kind==='pr'&&t.role_author&&!isFinished(t)).length,issues:ts.filter(t=>t.kind==='issue'&&t.role_assigned&&!isFinished(t)).length,manual:ts.filter(t=>t.source==='manual'&&!isFinished(t)).length,completed:ts.filter(isFinished).length}}
const navNames = {'daily-work':'Daily Work',contributions:'My contributions',notifications:'Notifications',overview:'Overview',reviews:'My reviews',prs:'My pull requests',issues:'GitHub issues',tasks:'Personal tasks',completed:'Completed',history:'Activity history',settings:'Settings & backup',zulip:'Zulip'};

function updatePageTitle() {
  const unread = notificationData?.unread || 0;
  document.title = `${unread ? `(${unread}) ` : ''}${navNames[state.view]} · GitHub Workdesk`;
}

async function request(path,opts={}){const r=await fetch(path,{...opts,headers:{'Content-Type':'application/json',...(state.data?.csrf_token?{'X-Workdesk-CSRF':state.data.csrf_token}:{}),...(opts.headers||{})}});let v;try{v=await r.json()}catch{v={error:`HTTP ${r.status}`}}if(r.status===401&&v.login_url)window.location.replace(v.login_url);if(!r.ok)throw Error(v.error||`HTTP ${r.status}`);return v}
function toast(message,error=false){const node=document.createElement('div');node.className='toast'+(error?' error':'');node.textContent=message;$('toast-stack').appendChild(node);setTimeout(()=>node.remove(),4700)}
function banner(html,tone='warning'){$('banner').innerHTML=html;$('banner').className='banner banner-'+tone}
function clearBanner(){$('banner').classList.add('hidden')}
let localToolsReady = false;
let phoneChatBound = false;
function updatePhoneChat(phone) {
  if (!phone?.remote) return;
  if (!phone.chat) {
    if (phoneChatBound && !$('ai-dock').hidden) {
      $('ai-panel').hidden = true;
      $('ai-launch').setAttribute('aria-expanded', 'false');
      $('ai-history-list').replaceChildren();
      startAIChat();
    }
    $('ai-dock').hidden = true;
    return;
  }
  if (!phoneChatBound) {
    bindAIAssistant();
    phoneChatBound = true;
  }
  renderAIDock(state.data);
}

function setupLocalTools(data) {
  if (data.hosted || data.phone_access?.remote || localToolsReady) return;
  bindAIAssistant();
  bindZulip();
  localToolsReady = true;
}

function visibilityChanged(next) {
  return !$('hide-private-repositories').disabled && !!state.data && !!next !== !!state.data.settings?.hide_private_repositories;
}

function reloadWorkspace() {
  document.body.hidden = true;
  window.location.replace('/?view=' + encodeURIComponent(state.view));
}

async function changeRepositoryVisibility(event) {
  const input = event.target;
  input.disabled = true;
  const status = $('repo-visibility-status');
  status.textContent = input.checked ? 'Checking which repositories are public…' : 'Restoring saved items…';
  try {
    await request('/api/settings', {method:'POST', body:JSON.stringify({hide_private_repositories:input.checked})});
    reloadWorkspace();
  } catch (error) {
    input.disabled = false;
    input.checked = !!state.data.settings.hide_private_repositories;
    status.textContent = error.message;
  }
}

async function refresh(silent=false) {
  try {
    const dashboard = await request('/api/dashboard');
    if (visibilityChanged(dashboard.settings?.hide_private_repositories)) return reloadWorkspace();
    state.data = dashboard;
    await restoreAppearance(state.data);
    restoreViewFilters(state.data);
    indexWork(state.data);
    setupLocalTools(state.data);
    render();
    if (localToolsReady) renderAIDock(state.data);
    $('workspace-loading').classList.add('hidden');
    try { updatePhoneChat(state.data.phone_access); }
    catch (_) { banner('DeskMate could not load. <a href="">Reload the page</a> to try again.'); }
    if (!silent && !state.data.sync.running) toast('Workspace refreshed');
  } catch (e) {
    $('workspace-loading').classList.add('hidden');
    banner(`<strong>Cannot load your workspace.</strong> ${esc(e.message)} <a href="">Reload the page</a>`);
  }
}

function render(){if(!state.data)return;const data=state.data, c=counts();
  $('stat-reviews').textContent=c.reviews;$('stat-prs').textContent=c.prs;$('stat-issues').textContent=c.issues;$('stat-manual').textContent=c.manual;$('stat-completed').textContent=c.completed;
  for(const [k,v] of Object.entries({reviews:c.reviews,prs:c.prs,issues:c.issues,tasks:c.manual,completed:c.completed}))$('nav-'+k).textContent=v;
  $('today-label').textContent=new Date().toLocaleDateString('en-AU',{timeZone:workspaceTimeZone(data.settings),weekday:'short',day:'numeric',month:'short',year:'numeric'});
  document.querySelectorAll('.sidebar .nav-item').forEach(button => {
    const current = button.dataset.view === state.view;
    button.classList.toggle('active', current);
    if (current) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  const title = navNames[state.view];
  $('page-title').textContent = title;
  updatePageTitle();
  $('normal-panel').classList.toggle('hidden',['history','settings','notifications','contributions','daily-work','zulip'].includes(state.view));
  $('daily-work-panel').classList.toggle('hidden',state.view!=='daily-work');
  $('stats-grid').classList.toggle('hidden',state.view!=='overview');
  $('contributions-panel').classList.toggle('hidden',state.view!=='contributions');
  $('notifications-panel').classList.toggle('hidden',state.view!=='notifications');
  $('history-panel').classList.toggle('hidden',state.view!=='history');
  $('settings-panel').classList.toggle('hidden',state.view!=='settings');
  $('overview-panels').classList.toggle('hidden',state.view!=='overview');
  const last=data.runs.find(r=>r.status!=='running'), retryAt=data.sync.retry_at;
  const cooling=syncCoolingDown(retryAt), syncView=syncPresentation(last,retryAt);
  $('signal-dot').className='signal '+syncView.signal;
  $('connection-text').textContent=syncView.connection;
  $('sync-small').textContent=last?'Synced '+relativeDate(last.finished_at):'Not synced yet';
  $('last-updated').textContent=last?`Last sync: ${formatTime(last.finished_at||last.started_at)}`:'No GitHub sync recorded';
  $('last-updated').classList.toggle('hidden',state.view==='zulip');
  const syncing=!!data.sync.running;$('sync-btn').disabled=syncing||cooling;$('sync-button-label').textContent=syncing?'Syncing…':cooling?'Sync paused':'Sync GitHub';$('sync-icon').textContent=syncing?'◌':'↻';
  if(cooling)renderSyncNotice(last,retryAt);
  else if(!last&&data.hosted)banner('<strong>Welcome to your shared Workdesk.</strong> Import your saved work in Settings, or select “Sync GitHub” to get started.','info');
  else if(!last)banner('<strong>Welcome to your local workdesk.</strong> Sign in with <code>gh auth login</code> on your computer, then select “Sync GitHub” to import your PRs, review requests, and issues. You can add personal tasks immediately.');
  else if(!renderSyncNotice(last))clearBanner();
  $('banner').querySelectorAll('[data-go]').forEach(b=>b.onclick=()=>switchView(b.dataset.go));
  renderRepositories();renderTable();renderAttention();renderChart();renderHistory();renderSettings();renderNotifications();renderContributions();renderDailyWork();
  if (localToolsReady) renderZulip(data);
}

function renderRepositories(){const sel=$('repo-select'),current=state.filter.repo;const fixed=[['all','All repositories'],['focus','Focus organizations']];sel.innerHTML=fixed.map(([v,t])=>`<option value="${esc(v)}">${esc(t)}</option>`).join('')+state.data.repositories.map(v=>`<option value="${esc(v)}">${esc(v)}</option>`).join('');sel.value=current;if(sel.value!==current){state.filter.repo='all';sel.value='all'}}
function afterDays(days){const d=new Date();d.setHours(0,0,0,0);d.setDate(d.getDate()-Number(days)+1);return d.getTime()}
function filteredTasks(){const f=state.filter;return mainItems().filter(t=>{
  const finished=isFinished(t);
  if(state.view==='reviews' && !(t.role_review&&!finished))return false;
  if(state.view==='prs' && !(t.kind==='pr'&&t.role_author))return false;
  if(state.view==='issues' && !(t.kind==='issue'&&(t.role_assigned||t.role_author)))return false;
  if(state.view==='tasks' && t.source!=='manual')return false;
  if(state.view==='completed' && !finished)return false;
  if(PR_VIEWS.includes(state.view) && f.nextAction!=='all' && prNextAction(t,prSnapshot(t),prDependencies(t)).kind!==f.nextAction)return false;
  if(!matchesWorkStatus(t,f.status,finished,isSnoozed(t)))return false;
  if(f.role!=='all'&&!taskRoles(t).includes(f.role))return false;
  if(f.query&&!`${t.title} ${t.repo} ${t.notes} ${t.description} ${t.labels.join(' ')}`.toLowerCase().includes(f.query.toLowerCase()))return false;
  const dt=t[f.dateField];
  if(f.period!=='all'){
    if(!dt)return false;
    const ms=new Date(dt).getTime();
    if(f.period==='custom'){
      const d=localDate(dt);if(f.from&&d<f.from)return false;if(f.to&&d>f.to)return false;
    }else if(ms<afterDays(f.period))return false;
  }
  return true;
}).sort((a,b)=>{
  if(state.view==='completed')return new Date(b.closed_at||b.updated_at)-new Date(a.closed_at||a.updated_at);
  const rank=t=>{if(isSnoozed(t))return 7;if(t.role_review)return 0;if(t.due_date&&t.due_date<dateToday())return 1;if(t.local_status==='blocked')return 2;if(t.priority===1)return 3;if(t.role_author)return 4;return 5};
  return rank(a)-rank(b)||(a.due_date||'9999').localeCompare(b.due_date||'9999')||new Date(b.updated_at)-new Date(a.updated_at);
});}
function taskBadge(t){return taskStatusBadges(t)}
function taskRole(t){return `<div class="role-badges">${roleBadges(taskRoles(t))}</div>`}
function taskNumber(t){const m=t.url.match(/\/(?:pull|issues)\/(\d+)$/);return m?'#'+m[1]:''}
function getTask(id){return state.data.tasks.find(t=>t.id===id)}
const savingPriorities = new Map();

function taskPriority(task) {
  const pending = savingPriorities.get(task.id);
  const priority = pending ?? task.priority;
  const options = [1, 2, 3].map(value =>
    `<option value="${value}"${value === priority ? ' selected' : ''}>${priorityText(value)}</option>`
  );
  return `<label class="priority" data-priority="${priority}">
    <span class="priority-dot" aria-hidden="true"></span>
    <select class="task-priority-select" data-task-priority="${esc(task.id)}" aria-label="Priority for ${esc(task.title)}"${pending === undefined ? '' : ' disabled aria-busy="true"'}>${options.join('')}</select>
  </label>`;
}

async function saveTaskPriority(select) {
  const id = select.dataset.taskPriority;
  const task = getTask(id);
  const priority = Number(select.value);
  if (!task || priority === task.priority || ![1, 2, 3].includes(priority) || savingPriorities.has(id)) return;
  const focused = document.activeElement === select;
  const view = state.view;
  savingPriorities.set(id, priority);
  select.disabled = true;
  select.setAttribute('aria-busy', 'true');
  select.parentElement.dataset.priority = String(priority);
  try {
    const saved = await request('/api/tasks/' + encodeURIComponent(id), {
      method: 'PATCH', body: JSON.stringify({priority}),
    });
    const current = getTask(id);
    if (current) {
      current.priority = saved.priority;
      if (saved.updated_at > current.updated_at) current.updated_at = saved.updated_at;
    }
    toast(`Priority set to ${priorityText(saved.priority)}`);
  } catch (error) {
    toast(`Couldn’t save priority. ${error.message}`, true);
  } finally {
    savingPriorities.delete(id);
    const restoreFocus = focused && view === state.view && document.activeElement === document.body;
    renderTable();
    renderAttention();
    if (restoreFocus) {
      const controls = $('tasks-body').querySelectorAll('[data-task-priority]');
      Array.from(controls).find(control => control.dataset.taskPriority === id)?.focus({preventScroll:true});
    }
  }
}

function taskRow(t){const main=esc(short(t.title,135));const url=t.url&&/^https?:\/\//.test(t.url)?esc(t.url):'';const title=url?`<a class="task-title task-link" href="${url}" target="_blank" rel="noopener noreferrer" title="Open GitHub">${main}</a>`:`<span class="task-title">${main}</span>`;
  const due=t.due_date?`<div class="due-inline ${t.due_date<dateToday()&&!isFinished(t)?'overdue':''}">${t.due_date<dateToday()&&!isFinished(t)?'Overdue':'Due'} ${esc(t.due_date)}</div>`:'';
  const reference = taskNumber(t);
  const note=t.notes?' <span title="Has private notes">✎</span>':'';
  return `<tr data-id="${esc(t.id)}"><td>${title}<div class="task-repo"><span class="repo-box">${t.source==='manual'?'TASK':t.kind==='pr'?'PR':'ISSUE'}</span><span>${esc(t.repo||'Personal workspace')}</span>${reference ? `<span class="task-ref">${esc(reference)}</span>` : ''}${note}</div>${due}</td><td>${taskRole(t)}</td><td><div class="status-badges">${taskBadge(t)}${isSnoozed(t)?attentionBadge('Snoozed'):''}</div></td><td>${taskPriority(t)}</td><td title="${esc(formatTime(t.updated_at))}">${relativeDate(t.updated_at)}</td>${prNextCell(t)}<td><div class="row-actions"><button class="row-action" data-edit="${esc(t.id)}">Details</button>${t.source==='manual'&&!isFinished(t)?`<button class="row-action" data-complete="${esc(t.id)}">Done ✓</button>`:''}${t.role_review&&!isFinished(t)?`<button class="row-action" data-snooze="${esc(t.id)}">${isSnoozed(t)?'Unsnooze':'Snooze'}</button>`:''}</div></td></tr>${prDetailRow(t)}`}
function renderTable(){if(['history','settings','notifications','contributions','daily-work','zulip'].includes(state.view))return;renderTableFilters();const t=filteredTasks(),count=t.length;
  $('table-heading').firstChild.textContent = (state.view === 'overview' && state.filter.status === 'outstanding' ? 'Outstanding work' : 'Work queue') + ' ';
  $('result-count').textContent=count;
  $('tasks-body').innerHTML=t.slice(0,state.limit).map(taskRow).join('');$('empty-state').classList.toggle('hidden',count!==0);$('table-footer').textContent=`Showing ${Math.min(count,state.limit)} of ${count} matching items`;
  $('show-more-btn').classList.toggle('hidden',count<=state.limit);
  $('empty-title').textContent=state.data.tasks.length?'No tasks match your filters':'Nothing here yet';$('empty-message').textContent=state.data.tasks.length?'Try another role, status, repository or date, or reset these filters.':'Sync GitHub or create a personal task to get started.';
  document.querySelectorAll('[data-edit]').forEach(b=>b.onclick=()=>openTask(getTask(b.dataset.edit)));
  document.querySelectorAll('[data-complete]').forEach(b=>b.onclick=()=>patchTask(b.dataset.complete,{local_status:'done'},'Task completed'));
  document.querySelectorAll('[data-snooze]').forEach(b=>b.onclick=()=>{const t=getTask(b.dataset.snooze);const tomorrow=new Date();tomorrow.setDate(tomorrow.getDate()+1);patchTask(t.id,{snoozed_until:isSnoozed(t)?null:localDate(tomorrow)},isSnoozed(t)?'Review unsnoozed':'Review snoozed until tomorrow')});
}
function renderAttention(){const tasks=mainItems().filter(t=>!isFinished(t)&&!isSnoozed(t)).sort((a,b)=> (b.role_review-a.role_review)||((a.due_date||'9999').localeCompare(b.due_date||'9999'))||(a.priority-b.priority));
  const list = tasks.slice(0, 3);
  $('attention-list').innerHTML = list.length ? list.map(t => {
    const reason = t.role_review ? 'Review requested' : t.due_date ? 'Due ' + t.due_date : priorityText(t.priority) + ' priority';
    return `<button class="attention-item" type="button" data-attention="${esc(t.id)}">
      <span class="attention-main">
        <span class="attention-meta">${esc(t.repo || 'Personal task')}</span>
        <span class="attention-name">${esc(short(t.title, 90))}</span>
        <span class="attention-reason">${esc(reason)}</span>
      </span>
      <span class="attention-time">${relativeDate(t.updated_at)}</span>
    </button>`;
  }).join('') : '<p class="no-attention">No outstanding work in this view.</p>';
  document.querySelectorAll('[data-attention]').forEach(el=>el.onclick=()=>openTask(getTask(el.dataset.attention)));
}
function renderChart(){const snapshots=state.data.snapshots.slice(-26);const totals=snapshots.map(x=>x.open_prs+x.reviews+x.issues+x.manual_open);const latest=totals.length?totals[totals.length-1]:0;$('trend-latest').textContent=totals.length?latest:'—';const max=Math.max(...totals,1);$('trends-chart').innerHTML=snapshots.length?snapshots.map((row,i)=>`<div class="bar-slot" style="height:${Math.max(4,totals[i]/max*98)}%" data-title="${esc(row.created_at.slice(0,10))}: ${totals[i]} active" role="img" aria-label="${totals[i]} active at ${row.created_at.slice(0,10)}"></div>`).join(''):'<div class="no-attention" style="align-self:center;width:100%">A progress chart appears after your first GitHub sync.</div>'}
function renderHistory(){const ev=state.data.events;if(!ev.length){$('events-list').innerHTML='<div class="no-attention">No activity recorded yet.</div>';return}const lookup=new Map(state.data.tasks.map(t=>[t.id,t]));$('events-list').innerHTML=ev.map(e=>{const t=lookup.get(e.task_id);return `<div class="event-list-item"><div class="event-dot">${e.type.includes('review')?'◎':e.type.includes('status')?'↗':e.type.includes('manual')?'☑':'◌'}</div><div class="event-body">${esc(e.message)}${t?.url?` <a href="${esc(t.url)}" target="_blank" rel="noopener noreferrer">↗ Open</a>`:''}<div class="event-meta">${esc(e.type.replaceAll('_',' '))} · ${formatTime(e.created_at)}</div></div></div>`}).join('')}
function renderSettings(){const data=state.data;
  const privacy = $('hide-private-repositories');
  if (!privacy.disabled) {
    privacy.checked = !!data.settings.hide_private_repositories;
    $('repo-visibility-status').textContent = privacy.checked
      ? 'Private, internal and unverified repositories are hidden. Sync GitHub to recheck visibility.' : '';
  }
  $('settings-contribution-repos').disabled = privacy.checked;
  if (!$('contribution-settings-form').contains(document.activeElement)) {
    $('settings-contribution-repos').value=(data.settings.contribution_repos||[]).join(', ');
    $('settings-contribution-emails').value=(data.settings.contribution_emails||[]).join(', ');
  }
  if (!$('notification-settings-form').contains(document.activeElement)) {
    $('notifications-enabled').checked=data.settings.notifications_enabled;
    $('notifications-desktop').checked=data.settings.desktop_notifications;
    $('notification-interval').value=String(data.settings.notification_interval);
    $('desktop-alert-mode').value=data.settings.desktop_alert_mode || 'persistent';
    const opacity = $('desktop-alert-opacity');
    opacity.value = String(data.settings.desktop_alert_opacity ?? 92);
    opacity.defaultValue = opacity.value;
    updateAlertOpacityLabel();
  }
  const mac=data.platform==='darwin';
  const localMac=mac && !data.hosted && !data.phone_access?.remote;
  $('notification-display-mode').classList.toggle('hidden',!localMac);
  $('notification-opacity-setting').classList.toggle('hidden',!localMac);
  $('notification-window-error').classList.toggle('hidden',!localMac || !data.desktop_alert_error);
  $('notification-window-error').textContent=localMac ? data.desktop_alert_error || '' : '';
  $('notification-background-install').disabled=!mac||data.notification_watcher;
  $('notification-background-remove').disabled=!mac||!data.notification_watcher;
  $('notification-browser-permission').classList.toggle('hidden',mac);
  $('notification-delivery-note').textContent=mac ? (data.notification_watcher?'Background checks enabled: alerts continue when Workdesk is closed, while you are logged in and awake.':'Desktop alerts work while the Workdesk server runs. Enable background checks to continue after closing it.') : 'Browser alerts require this page to stay open and browser permission. Automatic inbox checks run while the Workdesk server is running.';
$('settings-username').value=data.settings.github_username;$('settings-orgs').value=(data.settings.focus_orgs||[]).join(', ');$('settings-lookback').value=data.settings.lookback_days;
  $('reminder-time').value=data.reminder.time;$('reminder-status').textContent=data.reminder.installed?'Enabled: every day at '+data.reminder.time+' (local time)':'Not enabled. The webpage still supports manual sync.';
  $('reminder-install').disabled=data.platform!=='darwin';$('reminder-remove').disabled=data.platform!=='darwin'||!data.reminder.installed;
  $('database-path').textContent=data.data_dir+'/workdesk.sqlite3';$('auth-hint').textContent='GitHub account: '+(data.settings.github_username || (data.settings.last_synced_user ? data.settings.last_synced_user+' (auto-detected)' : 'auto-detect on sync'))+' · If authentication fails, run “gh auth login” in Terminal.';
  renderTimeZoneSettings(data);
  renderLocalData(data);renderMobile();renderPhoneAccess();
}
function switchView(view){selectViewFilters(view);state.view=view;state.limit=30;render();window.scrollTo({top:0,behavior:'smooth'})}

function openTask(task=null){state.editing=task;const isGh=!!task&&task.source==='github';$('task-id').value=task?.id||'';$('modal-title').textContent=!task?'Create a new task':isGh?'Edit tracking details':'Edit personal task';$('modal-eyebrow').textContent=isGh?'GITHUB ITEM · PRIVATE ANNOTATIONS':'PERSONAL TASK';
  $('task-title').value=task?.title||'';$('task-description').value=task?.description||'';$('task-status').value=task?.local_status||'todo';$('task-priority').value=task?.priority||2;$('task-due').value=task?.due_date||'';$('task-repo').value=task?.repo||'';$('task-url').value=task?.url||'';$('task-notes').value=task?.notes||'';
  for(const id of ['title-wrapper','description-wrapper','status-wrapper','repo-wrapper','url-wrapper'])$(id).classList.toggle('hidden',isGh);
  $('task-title').required=!isGh;$('task-delete').classList.toggle('hidden',!task||isGh);
  $('task-submit').textContent='Save details';$('modal-backdrop').classList.remove('hidden');
  (!isGh?$('task-title'):$('task-notes')).focus();
}
function closeTask(){$('modal-backdrop').classList.add('hidden');state.editing=null}
async function patchTask(id,payload,message){try{await request('/api/tasks/'+encodeURIComponent(id),{method:'PATCH',body:JSON.stringify(payload)});await refresh(true);toast(message)}catch(e){toast(e.message,true)}}
async function submitTask(e){e.preventDefault();const task=state.editing;const payload={priority:Number($('task-priority').value),due_date:$('task-due').value||null,notes:$('task-notes').value};if(!task||task.source==='manual')Object.assign(payload,{title:$('task-title').value.trim(),description:$('task-description').value,local_status:$('task-status').value,repo:$('task-repo').value.trim(),url:$('task-url').value.trim()});
  try{if(task)await request('/api/tasks/'+encodeURIComponent(task.id),{method:'PATCH',body:JSON.stringify(payload)});else await request('/api/tasks',{method:'POST',body:JSON.stringify(payload)});closeTask();await refresh(true);toast(task?'Task updated':'Task created and saved')}catch(err){toast(err.message,true)}}
async function startSync() {
  try {
    const result = await request('/api/sync', {method:'POST',body:'{}'});
    if (result.retry_at) {
      await refresh(true);
      return;
    }
    state.data.sync.running = true;
    render();
    toast('Sync started. GitHub history is saved in your workspace.');
    if (state.poll) clearInterval(state.poll);
    state.poll = setInterval(async () => {
      await refresh(true);
      const sync = state.data.sync;
      if (sync.running) return;
      clearInterval(state.poll);
      state.poll = null;
      if (syncCoolingDown(sync.retry_at)) toast('Sync paused until ' + formatTime(sync.retry_at) + '.');
      else if (sync.error) toast(sync.error, true);
      else toast(sync.warnings?.length ? 'GitHub synced · ' + diagnosticSummary([], sync.warnings) : 'GitHub sync complete');
    }, 2500);
  } catch (error) {
    toast(error.message, true);
  }
}
async function saveSettings(e){e.preventDefault();const payload={github_username:$('settings-username').value.trim(),focus_orgs:$('settings-orgs').value.split(',').map(x=>x.trim()).filter(Boolean),lookback_days:Number($('settings-lookback').value)};try{await request('/api/settings',{method:'POST',body:JSON.stringify(payload)});await refresh(true);toast('Settings saved. Sync again to apply GitHub history settings.')}catch(err){toast(err.message,true)}}
async function reminder(action){try{await request('/api/reminder',{method:'POST',body:JSON.stringify({action,time:$('reminder-time').value})});await refresh(true);toast(action==='install'?'Daily GitHub sync and notification enabled':'Daily reminder disabled')}catch(e){toast(e.message,true)}}
const notificationReasons = {contribution:'Update on a PR you follow',mention:'You were mentioned',team_mention:'Your team was mentioned',assign:'Assigned to you',review_requested:'Review requested',author:'Update on your work',comment:'Reply in a conversation',manual:'Subscribed conversation',subscribed:'Watching repository',state_change:'Status changed'};
let manualNotificationCheck = false;
let notificationFocusSaving = false;
let notificationFocusVersion = 0;
let notificationFetchError = '';
const notificationViewOpenedAt = Date.now();

function notificationHealth(data, fetchError, desktopError, at = Date.now()) {
  const describe = (title, message) => ({title, message});
  if (fetchError) return describe('Notification status unavailable', fetchError);
  if (!data) return null;
  if (!data.enabled) return describe('GitHub notification checks paused', 'Turn on automatic checks in Settings to receive new alerts.');
  if (Date.parse(data.github_retry_at || '') > at) {
    return describe('GitHub notification checks rate-limited', 'Checks resume after ' + formatTime(data.github_retry_at) + '.');
  }
  const {status} = data;
  if (status.error) {
    const titles = {login:'GitHub sign-in needed', partial:'Some GitHub notifications could not be checked'};
    const title = titles[status.error_code] || 'GitHub notification check failed';
    const retry = status.next_check ? ' Next automatic attempt: ' + formatTime(status.next_check) + '.' : '';
    return describe(title, status.error + retry);
  }
  const due = Date.parse(status.next_check || '');
  const checked = Date.parse(status.checked_at || '');
  const staleAfter = Number.isFinite(due) ? due + 120000
    : Number.isFinite(checked) ? checked + data.interval * 1000 + 120000 : notificationViewOpenedAt + 120000;
  if (at > staleAfter) return describe('GitHub notification checks are overdue', 'Use Check GitHub notifications in the inbox to retry.');
  if (desktopError && data.desktop) return describe('Mac notification window needs attention', desktopError);
  return null;
}

function supportsMacFocus() {
  const data = state.data;
  return data?.platform === 'darwin' && !data.hosted && !data.phone_access?.remote;
}

function renderNotificationFocus() {
  const focus = notificationData?.focus;
  const button = $('notification-focus-toggle');
  const enabled = focus?.enabled === true;
  const queued = focus?.queued || 0;
  button.classList.toggle('hidden', !supportsMacFocus());
  button.disabled = !focus;
  button.setAttribute('aria-busy', String(notificationFocusSaving));
  button.setAttribute('aria-pressed', String(enabled));
  $('notification-focus-state').textContent = enabled ? 'On' : 'Off';
  const count = `${queued} alert${queued === 1 ? '' : 's'}`;
  button.title = enabled
    ? (queued ? `Turn Focus Mode off · ${count} queued` : 'Turn Focus Mode off')
    : queued
      ? (notificationData.desktop ? `${count} waiting to appear` : `${count} queued · Desktop alerts are off`)
      : 'Turn Focus Mode on to pause desktop alerts';
}

async function toggleNotificationFocus() {
  if (!supportsMacFocus() || !notificationData?.focus || notificationFocusSaving) return;
  notificationFocusSaving = true;
  renderNotificationFocus();
  try {
    const result = await request('/api/notification-focus', {
      method: 'POST', body: JSON.stringify({enabled: !notificationData.focus.enabled}),
    });
    notificationData.focus = result.focus;
    notificationFocusVersion++;
  } catch (error) {
    toast(error.message, true);
  } finally {
    notificationFocusSaving = false;
    renderNotificationFocus();
  }
}

function renderNotificationHealth() {
  renderNotificationFocus();
  const local = state.data && !state.data.hosted && !state.data.phone_access?.remote;
  const warning = notificationHealth(notificationData, notificationFetchError, local && state.data.desktop_alert_error);
  $('notification-health-banner').classList.toggle('hidden', !warning);
  for (const [id, value] of [['notification-health-title', warning?.title || ''],
                            ['notification-health-message', warning?.message || '']]) {
    if ($(id).textContent !== value) $(id).textContent = value;
  }
  const bell = $('notification-bell');
  bell.classList.toggle('notification-error', !!warning);
  bell.setAttribute('aria-label', `${notificationData?.unread || 0} unread notifications${warning ? ', ' + warning.title : ''}`);
  const button = $('check-github-notifications');
  button.classList.toggle('hidden', !local);
  button.disabled = manualNotificationCheck || !notificationData?.enabled || syncCoolingDown(notificationData.github_retry_at);
  button.setAttribute('aria-busy', String(manualNotificationCheck));
  button.textContent = manualNotificationCheck ? 'Checking GitHub notifications…' : 'Check GitHub notifications';
  return warning;
}

let markingResolved = false;
const notificationInboxFields = ['read', 'reason', 'kind', 'repo'];
const notificationKindLabels = {
  PullRequest: 'Pull request',
  CheckSuite: 'Check suite',
  RepositoryVulnerabilityAlert: 'Security alert',
};

function notificationReasonLabel(reason) {
  const mentions = {
    zulip_dm:'Direct message', zulip_direct:'Personal mention', zulip_team:'Team mention', zulip_both:'You and your team',
    zulip_channel:'Channel mention', zulip_topic:'Topic mention', zulip_mention:'Mention',
  };
  if (Object.hasOwn(mentions, reason)) return 'Zulip · ' + mentions[reason];
  return Object.hasOwn(notificationReasons, reason) ? notificationReasons[reason] : reason.replaceAll('_', ' ');
}

function notificationKindLabel(kind) {
  return Object.hasOwn(notificationKindLabels, kind) ? notificationKindLabels[kind] : kind;
}

function notificationHeading(item) {
  const context = item.kind === 'Zulip'
    ? (item.repo.startsWith('#') ? 'Channel' : item.repo)
    : notificationKindLabel(item.kind);
  return notificationReasonLabel(item.reason) + ' · ' + context;
}

function notificationInboxFilters() {
  return Object.fromEntries(notificationInboxFields.map(field => [field, $('notification-filter-' + field).value]));
}

function visibleNotificationItems(items, filters = notificationInboxFilters()) {
  return items.filter(item =>
    (!filters.read || Boolean(item.unread) === (filters.read === 'unread'))
    && (!filters.reason || item.reason === filters.reason)
    && (!filters.kind || item.kind === filters.kind)
    && (!filters.repo || item.repo === filters.repo));
}

function resetNotificationInboxFilters() {
  $('notification-read-feedback').textContent = '';
  for (const field of notificationInboxFields) $('notification-filter-' + field).value = '';
}

function updateNotificationFilterOptions(field, items, label) {
  const select = $('notification-filter-' + field);
  const selected = select.value;
  const values = [...new Set([...items.map(item => item[field]), selected].filter(Boolean))]
    .sort((a, b) => label(a).localeCompare(label(b)));
  if (select.options.length === values.length + 1
      && values.every((value, index) => select.options[index + 1].value === value)) return;
  select.replaceChildren(select.options[0], ...values.map(value => new Option(label(value), value)));
  select.value = selected;
}

function notificationTarget(item) {
  return item.comment_url || item.commit_url || item.url;
}

function notificationLinkLabel(item) {
  if (item.kind === 'Zulip') return 'Open in Zulip';
  if (item.comment_url?.includes('#pullrequestreview-')) return 'Open review on GitHub';
  if (item.comment_url) return 'Open comment on GitHub';
  return item.commit_url ? 'Open commit on GitHub' : 'Open on GitHub';
}

function canCheckResolution(item) {
  return item.unread && (item.kind === 'PullRequest' || item.kind === 'Issue');
}

function updateResolvedButton(visible) {
  const button = $('notifications-read-resolved');
  button.disabled = markingResolved || !visible.some(canCheckResolution);
  button.setAttribute('aria-busy', String(markingResolved));
  button.textContent = markingResolved ? 'Checking GitHub status…' : 'Mark merged PRs & closed issues as read';
}

async function markResolvedNotificationsRead() {
  if (markingResolved || !notificationData) return;
  const items = visibleNotificationItems(notificationData.items).filter(canCheckResolution);
  if (!items.length) return;
  const feedback = $('notification-read-feedback');
  const username = notificationData.username;
  markingResolved = true;
  updateResolvedButton(items);
  feedback.dataset.tone = 'info';
  feedback.textContent = 'Checking displayed unread pull requests and issues on GitHub…';
  try {
    const result = await request('/api/notifications/read-resolved', {method:'POST', body:JSON.stringify({
      username, items:items.map(({thread_id, revision}) => ({thread_id, revision})),
    })});
    await notificationRequest;
    await refreshNotifications();
    if (notificationData.username !== username) return;
    const message = result.marked
      ? `Marked ${result.marked} notification${result.marked === 1 ? '' : 's'} as read in Workdesk.`
      : 'No matching notifications were marked as read.';
    feedback.dataset.tone = result.unverified ? 'warning' : 'info';
    feedback.textContent = message + (result.unverified
      ? ` Could not verify ${result.unverified} on GitHub. Left those unread.` : '');
  } catch (error) {
    feedback.dataset.tone = 'error';
    feedback.textContent = 'Could not mark merged PRs and closed issues as read. ' + error.message;
  } finally {
    markingResolved = false;
    updateResolvedButton(visibleNotificationItems(notificationData?.items || []));
  }
}

function renderNotificationInbox() {
  if (!notificationData) return;
  const {items} = notificationData;
  updateNotificationFilterOptions('reason', items, notificationReasonLabel);
  updateNotificationFilterOptions('kind', items, notificationKindLabel);
  const hasZulip = !!notificationData.zulipConnection;
  $('notification-sources').textContent = hasZulip ? 'GITHUB & ZULIP' : 'GITHUB UPDATES';
  $('notification-location-label').textContent = hasZulip ? 'Repository or chat' : 'Repository';
  $('notification-filter-repo').options[0].textContent = hasZulip ? 'All locations' : 'All repositories';
  updateNotificationFilterOptions('repo', items, value => value);

  const filters = notificationInboxFilters();
  const filtered = Object.values(filters).some(Boolean);
  const visible = visibleNotificationItems(items, filters);
  updateResolvedButton(visible);
  $('notifications-read-all').disabled = !visible.some(item => item.unread);
  $('notification-filter-summary').classList.toggle('hidden', !filtered);
  const count = $('notification-filter-count');
  const countText = filtered ? `${visible.length} of ${items.length} threads shown` : '';
  if (count.textContent !== countText) count.textContent = countText;

  const list = $('notifications-list');
  if (!visible.length) {
    const message = filtered ? 'No notifications match these filters.'
      : 'No notifications yet. New activity involving you will appear here.';
    list.innerHTML = `<div class="no-attention">${message}</div>`;
    return;
  }
  list.innerHTML = visible.map(item => `
    <article class="notification-item ${item.unread ? 'unread' : ''} ${item.kind === 'Zulip' ? 'zulip-mention' : ''}">
      <div class="notification-content">
        <div class="notification-reason">${esc(notificationHeading(item))}</div>
        <a href="${esc(notificationTarget(item))}" target="_blank" rel="noopener noreferrer"
          title="${notificationLinkLabel(item)}">${esc(item.title)}</a>
        ${item.activity ? `<div class="event-meta">${esc(item.activity).replaceAll('\n', '<br>')}</div>` : ''}
        <div class="event-meta">${item.kind === 'Zulip' && !item.repo.startsWith('#') ? '' : esc(item.repo) + ' · '}${esc(formatTime(item.updated_at))}</div>
      </div>
      ${item.unread ? `<button class="button button-quiet" data-notification-read="${esc(item.thread_id)}">Mark read</button>`
        : '<span class="muted-small">Read</span>'}
    </article>`).join('');
  list.querySelectorAll('[data-notification-read]').forEach(button => {
    button.onclick = () => markNotificationsRead(visible.filter(item => item.thread_id === button.dataset.notificationRead));
  });
}

function bindNotificationInbox() {
  for (const field of notificationInboxFields) $('notification-filter-' + field).onchange = renderNotificationInbox;
  $('notification-filter-clear').onclick = () => {
    resetNotificationInboxFilters();
    renderNotificationInbox();
    $('notification-filter-read').focus();
  };
  $('notifications-read-resolved').onclick = markResolvedNotificationsRead;
  $('notifications-read-all').onclick = () => {
    const unread = visibleNotificationItems(notificationData?.items || []).filter(item => item.unread);
    if (unread.length) markNotificationsRead(unread);
  };
}

function renderNotifications(){
  const warning=renderNotificationHealth();
  if(!notificationData)return;
  const data=notificationData;
  $('nav-notifications').textContent=data.unread;
  $('notification-count').textContent=data.unread;
  updatePageTitle();
  const last = data.status.checked_at ? 'Last successful GitHub check: ' + formatTime(data.status.checked_at) + '.'
    : 'No successful GitHub check yet.';
  const count = data.status.last_new_count;
  const result = count == null ? '' : count === 0 ? ' No new alerts in that check.'
    : ` That check found ${count} new or updated notification${count === 1 ? '' : 's'}.`;
  const summary = last + result;
  const inboxStatus = warning ? `${warning.title}. ${warning.message} ${summary}` : summary;
  const settingsStatus = warning ? `${warning.title}. ${summary}` : summary;
  if ($('notification-status').textContent !== inboxStatus) $('notification-status').textContent = inboxStatus;
  if ($('notification-settings-status').textContent !== settingsStatus) $('notification-settings-status').textContent = settingsStatus;
  renderNotificationInbox();
}
function refreshNotifications() {
  if (!notificationRequest) {
    notificationRequest = fetchNotificationSnapshot().finally(() => { notificationRequest = null; });
  }
  return notificationRequest;
}
function mergeZulipMentions(next, previous, inbox) {
  if (!inbox?.connection) return [];
  next.zulipConnection = inbox.connection;
  next.zulipLatest = inbox.latest;
  next.zulipDmLatest = inbox.dm_latest;
  const items = inbox.items.map(row => {
    const item = {...row, kind:'Zulip', thread_id:'zulip:' + row.id};
    // Older direct alerts repeat the sender on the activity line.
    if (item.repo === 'Direct message') {
      item.repo = '1:1 DM';
      item.activity = '';
    }
    return item;
  });
  next.unread += items.filter(item => item.unread).length;
  next.items = [...next.items, ...items].sort((a,b) => b.unread - a.unread || b.updated_at.localeCompare(a.updated_at));
  if (!inbox.enabled || previous?.zulipConnection !== inbox.connection) return [];
  return items.filter(item => {
    const cursor = item.reason === 'zulip_dm' ? previous.zulipDmLatest : previous.zulipLatest;
    return cursor != null && item.id > cursor;
  });
}

async function fetchNotificationSnapshot(){
  const focusVersion=notificationFocusVersion;
  try{
    const [next, mentions] = await Promise.all([request('/api/notifications'), localToolsReady ? loadZulipMentions() : null]);
    if (visibilityChanged(next.hide_private_repositories)) return reloadWorkspace();
    if(focusVersion!==notificationFocusVersion)next.focus=notificationData.focus;
    const fresh=next.enabled&&notificationData&&next.username===notificationData.username?next.items.filter(n=>n.alert_seq>notificationData.latest):[];
    if (mentions && mentions.connection === zulipView.connection?.id) fresh.push(...mergeZulipMentions(next, notificationData, mentions));
    if (notificationData?.username !== next.username || notificationData?.zulipConnection !== next.zulipConnection) resetNotificationInboxFilters();
    notificationFetchError='';notificationData=next;renderNotifications();
    if(fresh.length&&!(supportsMacFocus()&&next.focus?.enabled)){
      const [first]=fresh;
      const description = (first.kind === 'Zulip' ? ['Zulip',first.repo,first.title,first.activity] :
        [first.activity, short(first.title,100)]).filter(Boolean).join(' · ');
      toast(fresh.length===1 ? description : `${fresh.length} new updates · ${description}`);
      if(!state.data?.hosted&&!state.data?.phone_access?.remote&&next.desktop&&state.data?.platform!=='darwin'&&'Notification' in window&&Notification.permission==='granted'){
        try {
          const alert=new Notification('GitHub Workdesk',{body:fresh.length===1?description:`${fresh.length} new updates in your notification inbox.`,tag:'workdesk-'+next.latest+'-'+(next.zulipLatest || 0)+'-'+(next.zulipDmLatest || 0)});
          alert.onclick=()=>{
            if(fresh.length===1) window.open(notificationTarget(first),'_blank','noopener,noreferrer');
            else {window.focus();switchView('notifications')}
            alert.close();
          };
        } catch (_) { /* Some browsers require a service worker; the inbox and toast still work. */ }
      }
    }
  }catch(e){notificationFetchError=e.message;renderNotifications()}
}

function showNotificationCheckFeedback(message, tone = 'info') {
  const feedback = $('notification-check-feedback');
  feedback.dataset.tone = tone;
  feedback.textContent = message;
}

async function checkNotificationsNow() {
  if (manualNotificationCheck) return;
  manualNotificationCheck = true;
  renderNotificationHealth();
  showNotificationCheckFeedback('Checking GitHub notifications…');
  try {
    const result = await request('/api/notifications/check', {method:'POST', body:'{}'});
    switch (result.status) {
      case 'success': {
        const count = result.new;
        const summary = count ? `${count} new or updated notification${count === 1 ? '' : 's'}.` : 'No new alerts.';
        const detail = result.partial ? ' Some followed pull requests could not be checked.' : '';
        showNotificationCheckFeedback(`GitHub check complete. ${summary}${detail}`, result.partial ? 'warning' : 'info');
        break;
      }
      case 'waiting':
        showNotificationCheckFeedback(`GitHub check deferred. Try again after ${formatTime(result.next_check)}.`, 'warning');
        break;
      case 'busy':
        showNotificationCheckFeedback('A GitHub notification check is already running. The inbox will refresh automatically.');
        break;
      case 'disabled':
        showNotificationCheckFeedback('GitHub checks are paused. Turn on automatic checks in Settings to check again.', 'warning');
        break;
      case 'error':
        showNotificationCheckFeedback(`GitHub notification check failed. ${result.error}`, 'error');
        break;
      default:
        showNotificationCheckFeedback('Workdesk could not confirm the result of the GitHub check. Try again.', 'error');
    }
    // A snapshot started before the check completed may still show the old inbox.
    await notificationRequest;
    await refreshNotifications();
  } catch (error) {
    showNotificationCheckFeedback(`GitHub notification check failed. ${error.message}`, 'error');
  } finally {
    manualNotificationCheck = false;
    renderNotificationHealth();
  }
}
async function markNotificationsRead(items){
  const mentions = items.filter(n=>n.kind === 'Zulip');
  const github = items.filter(n=>n.kind !== 'Zulip');
  try {
    if (mentions.length) await zulipPost('mentions/read', {connection:notificationData.zulipConnection, ids:mentions.map(n=>n.id)});
    if (github.length) await request('/api/notifications/read',{method:'POST',body:JSON.stringify({username:notificationData.username,items:github.map(n=>({thread_id:n.thread_id,revision:n.revision}))})});
    await refreshNotifications();
  }
  catch(e){toast(e.message,true)}
}
function updateAlertOpacityLabel() {
  const slider = $('desktop-alert-opacity');
  const percent = slider.value + '%';
  $('desktop-alert-opacity-value').textContent = percent;
  slider.setAttribute('aria-valuetext', percent);
}

async function saveNotificationSettings(event){
  event.preventDefault();
  const payload = {
    notifications_enabled: $('notifications-enabled').checked,
    desktop_notifications: $('notifications-desktop').checked,
    notification_interval: Number($('notification-interval').value),
  };
  if (!$('notification-display-mode').classList.contains('hidden')) {
    payload.desktop_alert_mode = $('desktop-alert-mode').value;
    const opacity = $('desktop-alert-opacity');
    if (opacity.value !== opacity.defaultValue) payload.desktop_alert_opacity = Number(opacity.value);
  }
  try{await request('/api/settings',{method:'POST',body:JSON.stringify(payload)});await refresh(true);await refreshNotifications();toast('Notification settings saved')}
  catch(e){toast(e.message,true)}
}
async function allowBrowserNotifications(){
  if(!('Notification' in window)){toast('This browser does not support desktop notifications. Your inbox still works.',true);return}
  try{const permission=await Notification.requestPermission();toast(permission==='granted'?'Browser alerts enabled. Keep this page open.':'Allow notifications for this site in your browser settings to receive desktop alerts.',permission!=='granted')}
  catch(e){toast(e.message,true)}
}
async function notificationWatcher(action){
  try{await request('/api/notification-watcher',{method:'POST',body:JSON.stringify({action})});await refresh(true);await refreshNotifications();toast(action==='install'?'Background notification checks enabled':'Background checks removed; checks continue while Workdesk runs')}
  catch(e){toast(e.message,true)}
}

function openBrowserTab(address) {
  const tab = window.open('about:blank', '_blank');
  if (!tab) return false;
  tab.opener = null;
  tab.location.replace(address);
  return true;
}

const openingWebLinks = new Set();
async function openWebLink(event) {
  const workspace = state.data;
  if (workspace?.platform !== 'darwin' || workspace.hosted || workspace.phone_access?.remote) return;
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const link = event.target.closest?.('a[href]');
  if (!link || link.hasAttribute('download') || link.hasAttribute('data-direct-browser-link')) return;
  let url;
  try { url = new URL(link.href); } catch (_) { return; }
  if (!['http:', 'https:'].includes(url.protocol) || url.origin === window.location.origin || url.username || url.password) return;
  const address = url.href;
  event.preventDefault();
  if (openingWebLinks.has(address)) return;
  openingWebLinks.add(address);
  try {
    await request('/api/open-web-link', {method: 'POST', body: JSON.stringify({url: address})});
  } catch (_) {
    // Keep Workdesk open even when the browser blocks the automatic tab.
    if (!openBrowserTab(address)) {
      banner(`<strong>Browser automation is unavailable.</strong> <a href="${esc(address)}" target="_blank" rel="noopener noreferrer" data-direct-browser-link>Open in a new tab ↗</a>`);
    }
  } finally {
    openingWebLinks.delete(address);
  }
}

function bind(){bindViewFilters();bindPhoneAccess();bindLocalData();bindMobile();bindContributions();bindDailyWork();document.querySelectorAll('.nav-item[data-view]').forEach(e=>e.onclick=()=>switchView(e.dataset.view));document.querySelectorAll('[data-jump]').forEach(e=>e.onclick=()=>switchView(e.dataset.jump));$('sync-btn').onclick=startSync;$('refresh-btn').onclick=()=>refresh();$('new-task-btn').onclick=()=>openTask();$('empty-new').onclick=()=>openTask();$('show-reviews').onclick=()=>switchView('reviews');$('show-more-btn').onclick=()=>{state.limit+=30;renderTable()};$('export-csv').onclick=()=>{window.location.href='/api/export.csv'};
  bindTimeZoneSettings();
  bindPRReadiness();
  document.addEventListener('click', openWebLink);
  $('modal-close').onclick=closeTask;$('task-cancel').onclick=closeTask;$('modal-backdrop').onclick=e=>{if(e.target===$('modal-backdrop'))closeTask()};document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!$('modal-backdrop').classList.contains('hidden'))closeTask()});$('task-form').onsubmit=submitTask;
  $('task-delete').onclick=async()=>{const task=state.editing;if(!task||task.source!=='manual')return;if(!confirm('Delete this manual task? This cannot be undone.'))return;try{await request('/api/tasks/'+encodeURIComponent(task.id),{method:'DELETE',body:'{}'});closeTask();await refresh(true);toast('Task deleted')}catch(err){toast(err.message,true)}};
  $('tasks-body').onchange = event => {
    if (event.target.dataset.taskPriority !== undefined) saveTaskPriority(event.target);
  };
  $('search-input').oninput=e=>{state.filter.query=e.target.value;state.limit=30;queueFilterSave();renderTable()};
  $('period-select').onchange=e=>{state.filter.period=e.target.value;queueFilterSave();$('custom-dates').classList.toggle('hidden',e.target.value!=='custom');state.limit=30;renderTable()};
  $('date-field').onchange=e=>{state.filter.dateField=e.target.value;queueFilterSave();renderTable()};
  $('repo-select').onchange=e=>{state.filter.repo=e.target.value;queueFilterSave();state.limit=30;render()};
  $('role-select').onchange=e=>{state.filter.role=e.target.value;state.limit=30;queueFilterSave();renderTable()};
  $('status-select').onchange=e=>{state.filter.status=e.target.value;queueFilterSave();state.limit=30;renderTable()};
  $('date-from').onchange=e=>{state.filter.from=e.target.value;queueFilterSave();renderTable()};
  $('date-to').onchange=e=>{state.filter.to=e.target.value;queueFilterSave();renderTable()};
  $('notification-bell').onclick=()=>switchView('notifications');
  $('notification-health-details').onclick=()=>switchView('notifications');
  $('notification-focus-toggle').onclick=toggleNotificationFocus;
  $('check-github-notifications').onclick=checkNotificationsNow;
  bindNotificationInbox();
  $('notification-settings-form').onsubmit=saveNotificationSettings;
  $('desktop-alert-opacity').oninput=updateAlertOpacityLabel;
  $('notification-browser-permission').onclick=allowBrowserNotifications;
  $('notification-background-install').onclick=()=>notificationWatcher('install');
  $('notification-background-remove').onclick=()=>notificationWatcher('remove');
  $('hide-private-repositories').onchange = changeRepositoryVisibility;
  bindAppearance();$('settings-form').onsubmit=saveSettings;$('reminder-install').onclick=()=>reminder('install');$('reminder-remove').onclick=()=>reminder('remove');
}

function bindSidebar() {
  const shell = document.querySelector('.app-shell');
  const sidebar = $('sidebar');
  const handle = $('sidebar-resize');
  const key = 'workdesk.sidebar';
  const minimum = 160;
  let width = 203, collapsed = false;
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    if (Number.isFinite(saved?.width)) width = saved.width;
    collapsed = saved?.collapsed === true;
  } catch (_) { /* Keep the defaults when storage is unavailable. */ }

  const maximum = () => Math.min(420, Math.floor(window.innerWidth / 3));
  const visibleWidth = () => collapsed ? 0 : Math.max(minimum, Math.min(width, maximum()));
  function renderSidebar() {
    const size = visibleWidth();
    shell.classList.toggle('sidebar-collapsed', collapsed);
    shell.style.setProperty('--sidebar-width', size + 'px');
    handle.setAttribute('aria-valuemax', maximum());
    handle.setAttribute('aria-valuenow', size);
  }
  function save() {
    try { localStorage.setItem(key, JSON.stringify({width, collapsed})); } catch (_) {}
  }
  function toggle() {
    collapsed = !collapsed;
    renderSidebar();
    $(collapsed ? 'sidebar-show' : 'sidebar-hide').focus({preventScroll:true});
    save();
  }
  $('sidebar-hide').onclick = $('sidebar-show').onclick = toggle;

  // Keep ordinary clicks on the menu buttons until a vertical drag starts.
  let pan = null;
  sidebar.onpointerdown = event => {
    if (event.pointerType !== 'mouse' || event.button !== 0 ||
        sidebar.scrollHeight <= sidebar.clientHeight || event.clientX >= sidebar.clientWidth ||
        event.target.closest('.sidebar-heading, .sidebar-bottom')) return;
    pan = {id:event.pointerId, y:event.clientY, top:sidebar.scrollTop};
    event.target.setPointerCapture(event.pointerId);
  };
  sidebar.onpointermove = event => {
    if (pan?.id !== event.pointerId) return;
    const distance = pan.y - event.clientY;
    if (!sidebar.hasPointerCapture(pan.id)) {
      if (Math.abs(distance) < 5) return;
      sidebar.setPointerCapture(pan.id);
    }
    sidebar.scrollTop = pan.top + distance;
  };
  sidebar.onpointerup = sidebar.onpointercancel = () => { pan = null; };

  let drag = null;
  handle.onpointerdown = event => {
    if (!event.isPrimary || event.button !== 0) return;
    drag = {id:event.pointerId, offset:event.clientX - visibleWidth(), width, collapsed};
    handle.setPointerCapture(event.pointerId);
    event.preventDefault();
  };
  handle.onpointermove = event => {
    if (drag?.id !== event.pointerId) return;
    const size = Math.round(event.clientX - drag.offset);
    collapsed = size < 110;
    width = collapsed ? drag.width : Math.max(minimum, Math.min(size, maximum()));
    renderSidebar();
  };
  handle.onpointercancel = event => {
    if (drag?.id !== event.pointerId) return;
    width = drag.width;
    collapsed = drag.collapsed;
    renderSidebar();
  };
  handle.onlostpointercapture = event => {
    if (drag?.id !== event.pointerId) return;
    drag = null;
    save();
  };
  handle.onkeydown = event => {
    const size = visibleWidth();
    switch (event.key) {
      case 'ArrowLeft': case 'Home':
        collapsed = event.key === 'Home' || size <= minimum;
        if (!collapsed) width = Math.max(minimum, size - 16);
        break;
      case 'ArrowRight': case 'End':
        collapsed = false;
        width = event.key === 'End' ? maximum() : Math.min(maximum(), Math.max(minimum, size + 16));
        break;
      default: return;
    }
    event.preventDefault();
    renderSidebar();
    save();
  };
  window.addEventListener('resize', renderSidebar);
  renderSidebar();
}

const initialView=new URLSearchParams(window.location.search).get('view');
if(Object.hasOwn(navNames,initialView))state.view=initialView;
bindSidebar();
bind();refresh(true);refreshNotifications();
setInterval(refreshNotifications,5000);
// Refresh background sync progress too, including a sync that was already running on page load.
setInterval(()=>{if($('modal-backdrop').classList.contains('hidden')&&!state.poll)refresh(true)},60000);
