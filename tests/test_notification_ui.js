'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const app = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');

function checkHarness(request, fetchNotificationSnapshot = async () => {}) {
  const feedback = {textContent:'', dataset:{}};
  const healthStates = [];
  const sandbox = {
    $: () => feedback, request, fetchNotificationSnapshot,
    formatTime: () => '4:45 pm',
    renderNotificationHealth: () => healthStates.push(vm.runInContext('manualNotificationCheck', sandbox)),
  };
  vm.createContext(sandbox);
  const refresh = app.slice(app.indexOf('function refreshNotifications()'), app.indexOf('async function fetchNotificationSnapshot()'));
  const check = app.slice(app.indexOf('function showNotificationCheckFeedback('), app.indexOf('async function markNotificationsRead('));
  vm.runInContext('let notificationRequest = null; let manualNotificationCheck = false;\n' + refresh + check, sandbox);
  return {feedback, healthStates, check: sandbox.checkNotificationsNow, refresh: sandbox.refreshNotifications};
}

test('manual check leaves a visible result and refreshes past any older in-flight snapshot', async () => {
  let releaseSnapshot;
  const oldSnapshot = new Promise(resolve => { releaseSnapshot = resolve; });
  let releaseCheck;
  const reply = new Promise(resolve => { releaseCheck = resolve; });
  let fetches = 0;
  let checks = 0;
  const app = checkHarness(async (url, options) => {
    assert.equal(url, '/api/notifications/check');
    assert.equal(options.method, 'POST');
    checks++;
    return reply;
  }, async () => {
    if (++fetches === 1) await oldSnapshot;
  });
  const first = app.refresh();
  const checking = app.check();
  await app.check();
  assert.equal(checks, 1);
  assert.equal(app.feedback.textContent, 'Checking GitHub notifications…');
  releaseCheck({status:'success', new:0});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(app.feedback.textContent, 'GitHub check complete. No new alerts.');
  assert.equal(fetches, 1);

  releaseSnapshot();
  await Promise.all([first, checking]);
  assert.deepEqual(app.healthStates, [true, false]);
  assert.equal(fetches, 2);
  await app.refresh();
  assert.equal(app.feedback.textContent, 'GitHub check complete. No new alerts.');
});

test('manual check reports updates, deferred and busy checks, partial results and failures inline', async () => {
  const cases = [
    [{status:'success', new:1}, /1 new or updated notification\./, 'info'],
    [{status:'success', new:2, partial:true}, /2 new or updated notifications.*Some followed pull requests/, 'warning'],
    [{status:'waiting', next_check:'2026-12-10T05:45:00Z'}, /Try again after 4:45 pm/, 'warning'],
    [{status:'busy'}, /already running/, 'info'],
    [{status:'disabled'}, /Turn on automatic checks in Settings/, 'warning'],
    [{status:'error', error:'Sign in to GitHub.'}, /check failed.*Sign in to GitHub/, 'error'],
    [new Error('Could not connect.'), /check failed.*Could not connect/, 'error'],
  ];
  for (const [result, expected, tone] of cases) {
    const {check, feedback} = checkHarness(async () => {
      if (result instanceof Error) throw result;
      return result;
    });
    await check();
    assert.match(feedback.textContent, expected);
    assert.equal(feedback.dataset.tone, tone);
  }
});

test('saving other notification settings preserves opacity changed in the Mac popup', async () => {
  const save = app.slice(app.indexOf('async function saveNotificationSettings('),
    app.indexOf('async function allowBrowserNotifications('));
  const slider = {value: '92', defaultValue: '92'};
  const controls = {
    'notifications-enabled': {checked: true},
    'notifications-desktop': {checked: true},
    'notification-interval': {value: '120'},
    'notification-display-mode': {classList: {contains: () => false}},
    'desktop-alert-mode': {value: 'persistent'},
    'desktop-alert-opacity': slider,
  };
  const requests = [];
  const sandbox = {
    $: id => controls[id],
    request: async (_path, options) => requests.push(JSON.parse(options.body)),
    refresh: async () => {},
    refreshNotifications: async () => {},
    toast: () => {},
  };
  vm.runInNewContext(save, sandbox);
  const event = {preventDefault: () => {}};
  await sandbox.saveNotificationSettings(event);
  assert.equal(requests[0].notification_interval, 120);
  assert.equal(Object.hasOwn(requests[0], 'desktop_alert_opacity'), false);

  slider.value = '80';
  await sandbox.saveNotificationSettings(event);
  assert.equal(requests[1].desktop_alert_opacity, 80);
});


test('inbox and desktop alerts prefer a comment or pinned commit over the PR overview', () => {
  const sandbox = {};
  vm.runInNewContext(app.slice(app.indexOf('function notificationTarget('),
    app.indexOf('function renderNotificationInbox(')), sandbox);
  const url = 'https://github.com/example/demo/pull/42';
  const commit_url = url + '/commits/' + 'a'.repeat(40);
  const comment_url = url + '#issuecomment-11';
  assert.equal(sandbox.notificationTarget({url}), url);
  assert.equal(sandbox.notificationTarget({url, commit_url}), commit_url);
  assert.equal(sandbox.notificationTarget({url, commit_url, comment_url}), comment_url);
  const review = {url, comment_url:url + '#pullrequestreview-42'};
  assert.equal(sandbox.notificationTarget(review), review.comment_url);
  assert.equal(sandbox.notificationLinkLabel(review), 'Open review on GitHub');
  assert.equal(sandbox.notificationLinkLabel({url, comment_url}), 'Open comment on GitHub');
});

test('Zulip mentions use their own cursor and never replay on account changes', () => {
  const sandbox = {};
  vm.runInNewContext(app.slice(app.indexOf('function mergeZulipMentions('),
    app.indexOf('async function fetchNotificationSnapshot(')), sandbox);
  const next = {latest:999, unread:1, items:[{unread:1, updated_at:'2026-01-01'}]};
  const inbox = {connection:'current', enabled:true, latest:13, items:[
    {id:13, unread:1, updated_at:'2026-01-03'}, {id:11, unread:0, updated_at:'2026-01-02'}]};
  const fresh = sandbox.mergeZulipMentions(next, {zulipConnection:'current', zulipLatest:11}, inbox);
  assert.equal(next.latest, 999);
  assert.equal(next.zulipLatest, 13);
  assert.equal(next.unread, 2);
  assert.equal(next.items[0].thread_id, 'zulip:13');
  assert.equal(next.items[1].updated_at, '2026-01-01');
  assert.equal(fresh.length, 1);
  assert.equal(fresh[0].kind, 'Zulip');
  for (const previous of [null, next, {zulipConnection:'another', zulipLatest:2}]) {
    assert.equal(sandbox.mergeZulipMentions({items:[], unread:0}, previous, inbox).length, 0);
  }
});

test('Zulip DMs and mentions advance independently without replaying earlier messages', () => {
  const sandbox = {};
  vm.runInNewContext(app.slice(app.indexOf('const notificationInboxFields ='),
    app.indexOf('function renderNotifications()')) + app.slice(app.indexOf('function mergeZulipMentions('),
    app.indexOf('async function fetchNotificationSnapshot(')), sandbox);
  const inbox = {connection:'same', enabled:true, latest:103, dm_latest:21, items:[
    {id:103, reason:'zulip_direct', repo:'#science', updated_at:'2026-01-03'},
    {id:21, reason:'zulip_dm', repo:'1:1 DM', updated_at:'2026-01-02'},
  ]};
  const merge = previous => sandbox.mergeZulipMentions({items:[], unread:0}, previous, inbox);
  const previous = {zulipConnection:'same', zulipLatest:103, zulipDmLatest:20};
  const fresh = merge(previous);
  assert.equal(fresh.length, 1);
  assert.equal(sandbox.notificationHeading(fresh[0]), 'Zulip · Direct message · 1:1 DM');
  assert.equal(merge({...previous, zulipDmLatest:null}).length, 0);
  assert.equal(merge({...previous, zulipDmLatest:21}).length, 0);
  assert.equal(merge({...previous, zulipDmLatest:999, zulipLatest:102})[0].id, 103);
});

test('Zulip headings keep the mention target separate from the chat location', () => {
  const sandbox = {};
  vm.runInNewContext(app.slice(app.indexOf('const notificationInboxFields ='),
    app.indexOf('function renderNotifications()')) + app.slice(app.indexOf('function mergeZulipMentions('),
    app.indexOf('async function fetchNotificationSnapshot(')), sandbox);
  const next = {items:[], unread:0};
  const items = ['Direct message','1:1 DM','Group DM','#science'].map((repo, id) =>
    ({id, repo, reason:'zulip_direct', unread:1, updated_at:'2026-01-01'}));
  sandbox.mergeZulipMentions(next, null, {connection:'test', items});
  assert.deepEqual(Array.from(next.items, sandbox.notificationHeading),
    ['1:1 DM','1:1 DM','Group DM','Channel'].map(room => 'Zulip · Personal mention · ' + room));
  assert.equal(sandbox.visibleNotificationItems(next.items, {repo:'1:1 DM'}).length, 2);
});

test('inbox filters combine and bulk read uses only visible unread threads', () => {
  const inbox = app.slice(app.indexOf('const notificationInboxFields ='),
    app.indexOf('function renderNotifications()'));
  const controls = Object.fromEntries(['read', 'reason', 'kind', 'repo']
    .map(field => ['notification-filter-' + field, {value: ''}]));
  controls['notifications-read-all'] = {};
  controls['notifications-read-resolved'] = {};
  controls['notification-read-feedback'] = {};
  controls['notification-filter-clear'] = {};
  const items = [
    {thread_id: 'target', unread: 1, reason: 'review_requested', kind: 'PullRequest', repo: 'example/one'},
    {thread_id: 'read', unread: 0, reason: 'review_requested', kind: 'PullRequest', repo: 'example/one'},
    {thread_id: 'other-reason', unread: 1, reason: 'mention', kind: 'PullRequest', repo: 'example/one'},
    {thread_id: 'other-type', unread: 1, reason: 'review_requested', kind: 'Issue', repo: 'example/one'},
    {thread_id: 'other-repo', unread: 1, reason: 'review_requested', kind: 'PullRequest', repo: 'example/two'},
  ];
  const marks = [];
  const sandbox = {
    $: id => controls[id],
    notificationData: {items},
    markNotificationsRead: selected => marks.push(selected.map(item => item.thread_id)),
  };
  vm.runInNewContext(inbox + '\nbindNotificationInbox();', sandbox);

  controls['notification-filter-read'].value = 'unread';
  controls['notification-filter-reason'].value = 'review_requested';
  controls['notification-filter-kind'].value = 'PullRequest';
  controls['notification-filter-repo'].value = 'example/one';
  controls['notifications-read-all'].onclick();
  assert.deepEqual(marks.map(value => Array.from(value)), [['target']]);

  controls['notification-filter-read'].value = 'read';
  assert.deepEqual(Array.from(sandbox.visibleNotificationItems(items), item => item.thread_id), ['read']);
  controls['notifications-read-all'].onclick();
  assert.equal(marks.length, 1);

  sandbox.resetNotificationInboxFilters();
  assert.equal(sandbox.visibleNotificationItems(items).length, items.length);
});

test('resolved action checks only displayed unread GitHub issues and PRs and reports the verified count', async () => {
  const button = {setAttribute() {}};
  const feedback = {dataset:{}};
  const controls = {
    'notifications-read-resolved':button, 'notification-read-feedback':feedback,
    'notification-filter-repo':{value:'example/demo'},
  };
  const items = ['Issue','PullRequest','Zulip','Discussion','Issue','PullRequest'].map((kind, i) =>
    ({kind, unread:i !== 4, thread_id:String(i), revision:'rev', repo:i === 5 ? 'example/other' : 'example/demo'}));
  const requests = [];
  let refreshes = 0;
  const sandbox = {
    $: id => controls[id] || {value:''}, notificationData:{items, username:'viewer'},
    notificationRequest:null, refreshNotifications:async () => {refreshes++;},
    request:async (path, options) => {
      requests.push([path, options.method, JSON.parse(options.body)]);
      return {marked:1, unverified:1};
    },
  };
  vm.runInNewContext(app.slice(app.indexOf('let markingResolved ='), app.indexOf('function renderNotifications()')), sandbox);
  const pending = sandbox.markResolvedNotificationsRead();
  assert.equal(button.disabled, true);
  await sandbox.markResolvedNotificationsRead();
  await pending;
  assert.deepEqual(requests, [['/api/notifications/read-resolved', 'POST', {
    username:'viewer', items:[{thread_id:'0',revision:'rev'},{thread_id:'1',revision:'rev'}],
  }]]);
  assert.equal(refreshes, 1);
  assert.equal(feedback.dataset.tone, 'warning');
  assert.match(feedback.textContent, /Marked 1 notification.*Could not verify 1/);
  assert.equal(button.disabled, false);
  sandbox.request = async () => { throw Error('Offline'); };
  await sandbox.markResolvedNotificationsRead();
  assert.equal(feedback.dataset.tone, 'error');
  assert.match(feedback.textContent, /Offline/);
  assert.equal(button.disabled, false);
  sandbox.updateResolvedButton(items.slice(2, 5));
  assert.equal(button.disabled, true);
});
