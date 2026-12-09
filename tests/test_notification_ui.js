'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('saving other notification settings preserves opacity changed in the Mac popup', async () => {
  const app = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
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


test('inbox filters combine and bulk read uses only visible unread threads', () => {
  const app = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
  const inbox = app.slice(app.indexOf('const notificationInboxFields ='),
    app.indexOf('function renderNotifications()'));
  const controls = Object.fromEntries(['read', 'reason', 'kind', 'repo']
    .map(field => ['notification-filter-' + field, {value: ''}]));
  controls['notifications-read-all'] = {};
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
