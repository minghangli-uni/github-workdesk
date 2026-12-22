const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.join(__dirname, '..');
const read = name => fs.readFileSync(path.join(root, 'static', name), 'utf8');

function task(id, extra = {}) {
  return {id, source:'github', kind:'pr', repo:'example/project', url:`https://github.com/example/project/pull/${id}`,
    title:'Example work', github_state:'open', role_author:true, role_review:false, role_assigned:false,
    was_review_requested:false, is_draft:false, local_status:'todo', priority:2, labels:[], notes:'', description:'', updated_at:'2026-11-01', ...extra};
}
function harness(tasks = [], items = [], settings = {}) {
  const elements = new Map(), timers = new Map(); let timerId = 0;
  const el = id => {
    if (!elements.has(id)) {
      const classes = new Set();
      elements.set(id, {value:'', textContent:'', innerHTML:'', checked:false, options:[{value:'system'}], firstChild:{textContent:''}, attributes:{},
        classList:{toggle:(key, on)=>on?classes.add(key):classes.delete(key),add:key=>classes.add(key),contains:key=>classes.has(key)},
        setAttribute(key, value){this.attributes[key]=value;},querySelectorAll:()=>[],contains:()=>false});
    }
    return elements.get(id);
  };
  const context = vm.createContext({document:{getElementById:el,documentElement:{dataset:{}},querySelectorAll:()=>[]},
    window:{matchMedia:()=>({matches:false,addEventListener(){}}),location:{origin:'http://127.0.0.1:8765'},scrollTo(){}}, URL,
    localStorage:{getItem:()=>null,setItem(){}}, setTimeout:fn=>{timers.set(++timerId,fn);return timerId;}, clearTimeout:id=>timers.delete(id),
    input:{tasks,contributions:{items,username:'owner'},settings:{focus_orgs:[],...settings},repositories:[...new Set(tasks.map(t=>t.repo))]}});
  for (const name of ['work-items.js','pr-readiness.js','view-filters.js','contributions.js','time-zone.js']) vm.runInContext(read(name), context);
  vm.runInContext(read('app.js').split('\nconst initialView=')[0], context);
  vm.runInContext('state.data=input; this.state=state; this.contributionView=contributionView; restoreViewFilters(input); indexWork(input);', context);
  context.render = () => {};
  context.renderContributions = () => {};
  context.request = async () => ({});
  return {context, el, timers};
}

test('phone dashboard and inbox load even when the local AI and Zulip scripts are missing', async () => {
  const {context, el} = harness([task('1')]);
  context.input.phone_access = {remote:true};
  const dashboard = context.input;
  const inbox = {username:'owner', enabled:true, items:[], unread:4};
  context.request = async path => path === '/api/dashboard' ? dashboard : inbox;
  context.restoreAppearance = async () => {};
  context.resetNotificationInboxFilters = () => {};
  let prs, unread;
  context.render = () => { prs = context.counts().prs; };
  context.renderNotifications = () => { unread = vm.runInContext('notificationData?.unread', context); };
  await Promise.all([context.refresh(true), context.refreshNotifications()]);
  assert.equal(prs, 1);
  assert.equal(unread, 4);
  assert.equal(el('banner').innerHTML, '');
  assert.ok(el('workspace-loading').classList.contains('hidden'));
});

test('local dashboard binds desktop tools only once across refreshes', async () => {
  const {context} = harness([task('1')]);
  context.request = async () => context.input;
  context.restoreAppearance = async () => {};
  const calls = [];
  context.bindAIAssistant = () => calls.push('ai');
  context.bindZulip = () => calls.push('zulip');
  context.renderAIDock = () => calls.push('dock');
  await context.refresh(true);
  await context.refresh(true);
  assert.deepEqual(calls, ['ai','zulip','dock','dock']);
});

test('next action distinguishes user work, reviewers, CI and GitHub merge state', () => {
  const {context} = harness();
  const task = {kind:'pr', github_state:'open', role_author:true};
  const checks = {items:[{result:'failed', required:false}], missing:[], status:'failed'};
  const data = {state:'OPEN', merge_state:'CLEAN', checks, threads:[{}]};
  const action = (change = {}, item = task) => context.prNextAction(item, {data:{...data, ...change}}).kind;
  assert.equal(action(), 'ready');
  assert.equal(action({requires_resolution:true}), 'mine');
  assert.equal(action({review:'REVIEW_REQUIRED', merge_state:'BLOCKED'}), 'others');
  assert.equal(action({pending_reviews:1}), 'others');
  assert.equal(action({checks:{...checks, missing:['Tests']}}), 'ci');
  assert.equal(action({merge_state:'BLOCKED'}), 'blocked');
  assert.equal(action({merge_state:'DIRTY'}, {...task, role_author:false, role_review:true}), 'mine');
  assert.equal(context.prNextAction(task, {data, unavailable:true}).kind, 'unknown');
  assert.equal(context.prNextAction(task, {data:null, unavailable:true}).label, 'Status unavailable');
  const paused = {data, unavailable:true, missing_since:'2026-12-09T00:00:00Z'};
  assert.equal(context.prNextAction(task, paused, [{state:'OPEN'}]).label, 'PR unavailable');
});

test('an upstream PR must merge before the downstream is shown as ready', () => {
  const {context} = harness();
  const item = task('gh:example/downstream#12');
  const snapshot = {data:{state:'OPEN', merge_state:'CLEAN', checks:{items:[], missing:[], status:'passed'}}};
  const dep = {label:'example/upstream#18'};
  const action = (state, unavailable = false) => context.prNextAction(item, snapshot, [{...dep, state, unavailable}]);
  assert.equal(action(null).label, 'Check dependencies');
  assert.equal(action('OPEN').label, 'Waiting for example/upstream#18');
  assert.equal(action('CLOSED').kind, 'blocked');
  assert.match(action('CLOSED').reasons[0], /closed without merging/);
  assert.equal(action('OPEN', true).kind, 'unknown');
  assert.equal(action('MERGED').kind, 'ready');
  const review = context.prNextAction({...item, role_author:false, role_review:true}, snapshot, [{...dep, state:'OPEN'}]);
  assert.equal(review.label, 'Review requested');
  assert.equal(review.dependencyLabel, 'Waiting for example/upstream#18');
});

test('a row priority change saves only priority and rolls back when the request fails', async () => {
  const id = 'gh:example/project#42';
  const item = task(id, {priority:2, notes:'Keep this note'});
  const {context} = harness([item]);
  const select = {
    value:'1', dataset:{taskPriority:id}, parentElement:{dataset:{}},
    setAttribute() {},
  };
  const messages = [];
  context.toast = (...message) => messages.push(message);
  context.renderTable = () => {};
  context.renderAttention = () => {};
  let finish;
  context.request = (path, options) => {
    assert.equal(path, '/api/tasks/gh%3Aexample%2Fproject%2342');
    assert.equal(options.method, 'PATCH');
    assert.deepEqual(JSON.parse(options.body), {priority:1});
    return new Promise(resolve => { finish = resolve; });
  };

  assert.match(context.taskRow(item), /<option value="2" selected>Medium<\/option>/);
  const saving = context.saveTaskPriority(select);
  assert.equal(select.disabled, true);
  assert.match(context.taskRow(item), /disabled aria-busy="true"><option value="1" selected>High/);
  finish({...item, priority:1});
  await saving;
  assert.equal(item.priority, 1);
  assert.equal(item.notes, 'Keep this note');

  select.value = '3';
  context.request = async () => { throw Error('Service unavailable'); };
  await context.saveTaskPriority(select);
  assert.match(context.taskRow(item), /<option value="1" selected>High<\/option>/);
  assert.doesNotMatch(context.taskRow(item), /aria-busy/);
  assert.deepEqual(messages, [['Priority set to High'], ['Couldn’t save priority. Service unavailable', true]]);
});

function webLinkClick(href, extra = {}, attrs = []) {
  const event = {button:0, target:{closest:() => ({href,hasAttribute:name => attrs.includes(name)})}, ...extra};
  event.preventDefault = () => { event.defaultPrevented = true; };
  return event;
}

test('local Mac external links use the same opener and keep their exact destinations', async () => {
  const {context} = harness();
  const addresses = [
    'https://github.com/example/project/pull/42#issuecomment-9',
    'https://github.com/example/project/pull/17',
    'https://github.com/example/project/issues/5',
    'https://github.com/example/project/commit/abcd1234',
    'https://github.com/minghangli-uni/github-workdesk',
    'https://example.net/work?q=review#section',
  ];
  const sent = [];
  context.state.data.platform = 'darwin';
  context.request = async (path, options) => sent.push([path, JSON.parse(options.body).url]);
  for (const href of addresses) {
    const event = webLinkClick(href);
    await context.openWebLink(event);
    assert.equal(event.defaultPrevented, true);
  }
  await context.openWebLink(webLinkClick(addresses[0], {metaKey:true}));
  await context.openWebLink(webLinkClick('http://127.0.0.1:8765/?view=notifications'));
  await context.openWebLink(webLinkClick('mailto:hello@example.net'));
  await context.openWebLink(webLinkClick('https://user@example.net'));
  await context.openWebLink(webLinkClick(addresses[0], {}, ['download']));
  context.state.data.phone_access = {remote:true};
  await context.openWebLink(webLinkClick(addresses[0]));
  assert.deepEqual(sent, addresses.map(url => ['/api/open-web-link',url]));
});

test('a failed native dispatch preserves Workdesk and requests a new tab', async () => {
  const {context, el} = harness();
  context.state.data.platform = 'darwin';
  const url = 'https://github.com/example/project/issues/5#issuecomment-1';
  context.request = async () => { throw Error('Browser automation unavailable'); };
  const opened = [];
  const tab = {opener:context.window, location:{replace:address => opened.push(address)}};
  context.window.open = (address, target, features) => {
    assert.equal(address, 'about:blank');
    assert.equal(target, '_blank');
    assert.equal(features, undefined);
    return tab;
  };
  await context.openWebLink(webLinkClick(url));
  assert.deepEqual(opened, [url]);
  assert.equal(tab.opener, null);

  context.window.open = () => null;
  await context.openWebLink(webLinkClick(url));
  assert.match(el('banner').innerHTML, /target="_blank" rel="noopener noreferrer" data-direct-browser-link/);
  assert.ok(el('banner').innerHTML.includes(url));
  const direct = webLinkClick(url, {}, ['data-direct-browser-link']);
  await context.openWebLink(direct);
  assert.notEqual(direct.defaultPrevented, true);
});

test('the shared header switches Focus Mode on and off with an accessible pressed state', async () => {
  const {context, el} = harness();
  context.state.data.platform = 'darwin';
  vm.runInContext('notificationData = {desktop: true, focus: {enabled: false, queued: 0}}', context);
  const calls = [];
  context.request = async (path, options) => {
    const {enabled} = JSON.parse(options.body);
    calls.push([path, enabled]);
    return {focus: {enabled, queued: 2}};
  };
  const toggle = el('notification-focus-toggle');
  const stateLabel = el('notification-focus-state');
  context.renderNotificationFocus();
  assert.equal(toggle.classList.contains('hidden'), false);
  assert.equal(toggle.attributes['aria-pressed'], 'false');
  assert.equal(stateLabel.textContent, 'Off');
  await context.toggleNotificationFocus();
  assert.equal(toggle.attributes['aria-pressed'], 'true');
  assert.equal(stateLabel.textContent, 'On');
  assert.match(toggle.title, /2 alerts queued/);
  await context.toggleNotificationFocus();
  assert.equal(toggle.attributes['aria-pressed'], 'false');
  assert.equal(stateLabel.textContent, 'Off');
  assert.equal(toggle.title, '2 alerts waiting to appear');
  context.state.data.phone_access = {remote:true};
  context.renderNotificationFocus();
  assert.equal(toggle.classList.contains('hidden'), true);
  await context.toggleNotificationFocus();
  assert.deepEqual(calls, [['/api/notification-focus', true], ['/api/notification-focus', false]]);

  const html = read('index.html');
  const header = html.match(/<header class="topbar">([\s\S]*?)<\/header>/)[1];
  assert.match(header, /id="today-label"[\s\S]*id="notification-focus-toggle"[\s\S]*id="notification-bell"/);
  assert.doesNotMatch(header, /check-github-notifications/);
  assert.match(html, /id="check-github-notifications" type="button" aria-controls="notification-check-feedback">Check GitHub notifications<\/button>/);
  assert.doesNotMatch(html, /notifications-check-now|notification-focus-inbox|notification-focus-settings/);
});

test('notification banner distinguishes empty, stale, login and unreachable checks', () => {
  const {context} = harness();
  const at = Date.parse('2026-12-01T05:34:00Z');
  const data = {enabled:true,desktop:true,interval:60,
    status:{checked_at:'2026-12-01T05:33:00Z',next_check:'2026-12-01T05:34:00Z',last_new_count:0}};
  const health = (value, error = '', desktopError = '', time = at) =>
    context.notificationHealth(value, error, desktopError, time)?.title;
  assert.equal(health(data), undefined);
  assert.equal(health(data, '', '', at + 121000), 'GitHub notification checks are overdue');
  assert.equal(health({...data,status:{...data.status,error:'Run gh auth login',error_code:'login'}}), 'GitHub sign-in needed');
  assert.equal(health(null, 'Connection refused'), 'Notification status unavailable');
  assert.equal(health({...data,enabled:false}), 'GitHub notification checks paused');
  assert.equal(health(data, '', 'Panel could not start'), 'Mac notification window needs attention');
});

test('roles join verified contributions by repository and PR without inferring a submitted review', () => {
  const a = task('1', {role_author:false,role_assigned:true,was_review_requested:true});
  const b = task('2', {role_author:false,was_review_requested:true});
  const h = harness([a,b], [{kind:'pr',repo:'EXAMPLE/PROJECT',number:1,roles:['coauthor','code','reviewer']}]);
  assert.equal(h.context.taskRoles(a).join(','), 'assigned,reviewer,coauthor,code');
  assert.equal(h.context.taskRoles(b).join(','), 'review_previous');
  assert.doesNotMatch(h.context.taskRole(b), />Reviewed</);
  assert.equal(h.context.taskRoles({...a,repo:'different/project'}).join(','), 'assigned,review_previous');
  const mismatch = harness([a], [{kind:'pr',repo:a.repo,number:1,roles:['reviewer']}], {last_synced_user:'another-user'});
  assert.equal(mismatch.context.taskRoles(a).join(','), 'assigned,review_previous');
});

test('a requested review and a previously submitted review can both be shown', () => {
  const h = harness();
  const roles = h.context.workRoles(task('1',{role_review:true}), ['reviewer']);
  assert.equal(roles.join(','), 'author,review_requested,reviewer');
  const html = h.context.roleBadges(roles);
  assert.match(html, />Review requested</); assert.match(html, />Reviewed</);
  assert.equal(h.context.workRoles(task('1',{source:'manual'}), ['coauthor']).join(','), 'personal');
});

test('PR outcomes, issues and unverifiable closure remain distinct, even with stale draft flags', () => {
  const h = harness();
  const html = state => h.context.taskBadge(task('1',{github_state:state,is_draft:true}));
  assert.match(html('merged'), /status-merged/);
  assert.match(html('closed'), /status-closed/);
  assert.match(html('closed'), /Closed without merge/);
  assert.match(html('closed_unknown'), /Closed · unverified/);
  assert.doesNotMatch(html('closed_unknown'), /status-merged|status-closed/);
  const issue = h.context.taskBadge(task('1',{kind:'issue',github_state:'closed'}));
  assert.match(issue, />Closed</); assert.doesNotMatch(issue, /without merge/);
  const draft = h.context.taskBadge(task('1',{is_draft:true,role_review:true}));
  assert.match(draft, /Draft/); assert.match(draft, /Review needed/);
});

test('table and contributions use the same lifecycle badge while preserving review context', () => {
  const h = harness();
  for (const status of ['merged','closed','closed_unknown']) {
    assert.equal(h.context.taskBadge(task('1',{github_state:status})), h.context.contributionStatusBadges({kind:'pr',state:status}));
  }
  const html = h.context.contributionStatusBadges({kind:'pr',state:'open',status:'Changes requested'});
  assert.match(html, />Open</); assert.match(html, /Changes requested/);
  assert.match(h.context.contributionStatusBadges({kind:'commit',state:'committed'}), /Committed/);
});

test('status and role filters match independent facts and can show historical PRs from Overview', () => {
  const tasks = [task('1',{github_state:'merged'}), task('2',{github_state:'closed'}), task('3',{kind:'issue',github_state:'closed'}), task('4',{is_draft:true}), task('5'), task('6',{github_state:'closed_unknown'})];
  const h = harness(tasks, [{kind:'pr',repo:'example/project',number:1,roles:['coauthor']}]);
  for (const [status, expected] of [['merged','1'],['closed_unmerged','2'],['closed_issue','3'],['draft','4'],['open','5'],['closed_unknown','6']]) {
    h.context.state.filter.status = status;
    assert.equal(h.context.filteredTasks().map(t=>t.id).join(','), expected);
  }
  h.context.state.filter.status='any'; h.context.state.filter.role='coauthor';
  assert.equal(h.context.filteredTasks().map(t=>t.id).join(','), '1');
});

test('saved filters restore separately by view and survive refresh without overwriting typing', () => {
  const saved = {tables:{prs:{status:'merged',role:'coauthor'},overview:{status:'outstanding'}},contributions:{tab:'history',status:'closed_unmerged',role:'code'}};
  const h = harness([],[],{view_filters:saved});
  h.context.switchView('prs');
  assert.equal(h.context.state.filter.status, 'merged');
  assert.equal(h.context.state.filter.role, 'coauthor');
  h.context.state.filter.query = 'Unfinished search';
  h.context.restoreViewFilters({settings:{view_filters:{}}});
  assert.equal(h.context.state.filter.query, 'Unfinished search');
  h.context.switchView('overview');
  assert.equal(h.context.state.filter.status, 'outstanding');
  h.context.switchView('prs');
  assert.equal(h.context.state.filter.query, 'Unfinished search');
  assert.equal(h.context.contributionView.status, 'closed_unmerged');
});

test('rapid changes during a filter save are queued and the newest selection persists', async () => {
  const h = harness(); const requests=[]; let finish;
  h.context.request = (url, options) => {requests.push(JSON.parse(options.body));return new Promise(resolve=>finish=resolve);};
  h.context.state.filter.status='merged';h.context.queueFilterSave();
  const first = h.context.flushFilterSave();
  h.context.state.filter.status='closed_unmerged';h.context.queueFilterSave();
  finish({});await first;
  const next = h.context.flushFilterSave();finish({});await next;
  assert.equal(requests.length, 2);
  assert.equal(requests[0].view_filters.tables.overview.status, 'merged');
  assert.equal(requests[1].view_filters.tables.overview.status, 'closed_unmerged');
  assert.equal(h.context.state.data.settings.view_filters.tables.overview.status, 'closed_unmerged');
});

test('failed saving reports failure without losing filters and retry succeeds', async () => {
  const h = harness();h.context.state.filter.role='reviewer';
  h.context.request = async()=>{throw Error('Offline');};
  h.context.queueFilterSave();await h.context.flushFilterSave();
  assert.equal(h.context.state.filter.role, 'reviewer');
  assert.match(h.el('filters-save-status').textContent, /could not be saved/);
  assert.equal(h.el('filters-save-retry').classList.contains('hidden'), false);
  h.context.request = async()=>({});h.context.queueFilterSave();await h.context.flushFilterSave();
  assert.equal(h.context.state.data.settings.view_filters.tables.overview.role, 'reviewer');
});

test('choosing contribution status switches to the matching tab and resets do not clear notes', () => {
  const h = harness();h.context.bindContributions();h.context.bindViewFilters();
  h.context.contributionView.drafts.set('pr:1','Private unsaved note');
  h.el('contribution-status').onchange({target:{value:'merged'}});
  assert.equal(h.context.contributionView.tab,'history');
  h.el('contribution-active').onclick();
  assert.equal(h.context.contributionView.status,'any');
  h.el('contribution-history').onclick();
  h.context.contributionView.repo='example/shared';
  h.el('contribution-filters-reset').onclick();
  assert.equal(h.context.contributionView.tab,'history');
  assert.equal(h.context.contributionView.repo,'all');
  assert.equal(h.context.contributionView.drafts.get('pr:1'),'Private unsaved note');
});

function colourContrast(first, second) {
  function luminance(hex) {
    const rgb=[1,3,5].map(i=>parseInt(hex.slice(i,i+2),16)/255).map(v=>v<=0.04045?v/12.92:((v+0.055)/1.055)**2.4);
    return rgb[0]*.2126+rgb[1]*.7152+rgb[2]*.0722;
  }
  const a = luminance(first), b = luminance(second);
  return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
}

test('all status colour pairs meet 4.5:1 text contrast in light and dark modes', () => {
  const css = read('styles.css');
  const matches = [...css.matchAll(/--status-(\w+)-(bg|fg):(#\w{6})/g)];
  assert.equal(matches.length,24);
  for (let i=0;i<matches.length;i+=2) {
    const ratio = colourContrast(matches[i][3], matches[i+1][3]);
    assert.ok(ratio>=4.5, `${matches[i][1]} has ${ratio.toFixed(2)}:1 contrast`);
  }
});

test('new appearance palettes keep text, links and controls readable', () => {
  const css = read('styles.css');
  const html = read('index.html');
  const palettes = {
    Light: ['vscode-light-plus', 'quiet-light', 'solarized-light', 'rose-pine-dawn'],
    Dark: ['vscode-dark-plus', 'monokai', 'solarized-dark', 'one-dark', 'tokyo-night', 'gruvbox-dark'],
  };
  const pairs = [
    ['text', 'bg'], ['text', 'surface2'], ['sub', 'surface3'], ['muted', 'table-header'],
    ['nav-text', 'side'], ['nav-active-text', 'nav-active-bg'], ['accent', 'surface'],
    ['accent-ink', 'accent'], ['accent2', 'surface2'], ['red', 'surface2'],
    ['amber', 'surface2'], ['green', 'surface2'],
  ];
  for (const [scheme, themes] of Object.entries(palettes)) {
    const group = html.split(`<optgroup label="${scheme} themes">`)[1]?.split('</optgroup>')[0];
    assert.ok(group, `Missing ${scheme} theme group`);
    for (const theme of themes) {
      assert.ok(group.includes(`value="${theme}"`), `${theme} missing from ${scheme} options`);
      const block = css.split(`html[data-theme="${theme}"] {`)[1]?.split('}')[0];
      assert.ok(block?.includes(`color-scheme:${scheme.toLowerCase()};`), `Missing ${theme} palette`);
      const colours = Object.fromEntries([...block.matchAll(/--([\w-]+):(#[\da-f]{6})/g)]
        .map(([, token, hex]) => [token, hex]));
      for (const [fg, bg] of pairs) {
        const ratio = colourContrast(colours[fg], colours[bg]);
        assert.ok(ratio >= 4.5, `${theme} ${fg}/${bg} has ${ratio.toFixed(2)}:1 contrast`);
      }
    }
  }
});

test('new controls exist and shared presentation loads before its callers', () => {
  const html=read('index.html');
  for (const name of ['view-filters.js','work-items.js']) {
    for (const match of read(name).matchAll(/\$\('([^']+)'\)/g)) assert.ok(html.includes(`id="${match[1]}"`));
    assert.ok(html.indexOf(`/static/${name}`)<html.indexOf('/static/contributions.js'));
  }
});
