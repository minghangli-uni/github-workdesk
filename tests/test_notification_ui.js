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
