const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.join(__dirname, '..');
const code = fs.readFileSync(path.join(root, 'static/mobile.js'), 'utf8');

function harness({installed = false, apple = false, permission = 'granted', withPush = true} = {}) {
  const calls = [], elements = new Map();
  const el = id => {
    if (!elements.has(id)) elements.set(id, {textContent: '', disabled: false, classList: {toggle(){}, add(){}}});
    return elements.get(id);
  };
  let subscription = null;
  const newSubscription = {endpoint: 'https://web.push.apple.com/test', unsubscribe: async () => { calls.push('unsubscribe'); subscription = null; }};
  const registration = withPush ? {pushManager: {
    getSubscription: async () => subscription,
    subscribe: async options => {calls.push(['subscribe', options]); subscription = newSubscription; return subscription;}
  }} : {};
  const window = {matchMedia: () => ({matches: installed}), location: {replace: url => calls.push(['navigate', url])}};
  if (withPush) {window.Notification = {}; window.PushManager = {};}
  const context = vm.createContext({window, navigator: {userAgent: apple ? 'iPhone' : 'Desktop', platform: '', maxTouchPoints: 0},
    Notification: {requestPermission: async () => {calls.push('permission'); return permission;}},
    atob: value => Buffer.from(value, 'base64').toString('binary'), Uint8Array,
    $: el, state: {data: {cloud: {push: {public_key: 'YWJjZA'}}}},
    request: async (url, opts) => {calls.push(['request', url, opts]); return {};},
    toast: (message, error) => calls.push(['toast', message, error])
  });
  vm.runInContext(code, context);
  context.registration = registration;
  vm.runInContext('workdeskRegistration = Promise.resolve(registration)', context);
  return {context, calls, elements, setSubscription: () => { subscription = newSubscription; }};
}

test('iPhone explains installation before requesting notification permission', async () => {
  const h = harness({apple: true});
  await h.context.enableDevicePush();
  assert.equal(h.calls.some(c => c === 'permission'), false);
  assert.match(h.calls[0][1], /Add to Home Screen/);
});

test('installed phone requests permission from the tap and saves the subscription', async () => {
  const h = harness({apple: true, installed: true});
  const pending = h.context.enableDevicePush();
  assert.equal(h.calls[0], 'permission');
  await pending;
  const send = h.calls.find(c => c[0] === 'request');
  assert.equal(send[1], '/api/push/subscribe');
  assert.equal(JSON.parse(send[2].body).endpoint, 'https://web.push.apple.com/test');
  assert.equal(h.elements.get('push-enable').disabled, true);
});

test('private phone checks membership without silently restoring a revoked subscription', async () => {
  const h = harness({apple:true, installed:true});
  h.context.state.data = {phone_access:{remote:true, push:{public_key:'YWJjZA'}}};
  h.context.document = {querySelector: () => ({}), addEventListener(){}};
  h.context.navigator.serviceWorker = {register: async () => h.context.registration, ready:Promise.resolve()};
  h.setSubscription();
  h.context.setupDevicePush(h.context.state.data.phone_access.push);
  await vm.runInContext('workdeskRegistration', h.context);
  assert.deepEqual(h.calls.map(c => c[1]), ['/api/push/status']);
  assert.equal(h.elements.get('push-enable').disabled, false);
  assert.equal(h.elements.get('push-test').disabled, true);
});

test('private iPhone and Android users can explicitly subscribe and test their own device', async () => {
  for (const apple of [true, false]) {
    const h = harness({apple, installed:apple});
    if (!apple) h.context.navigator.userAgent = 'Android Chrome';
    h.context.state.data = {phone_access:{remote:true, push:{public_key:'YWJjZA'}}};
    const requests = [];
    h.context.request = async (url, opts) => {
      requests.push([url, JSON.parse(opts.body).endpoint]);
      return {subscribed:true};
    };
    h.context.document = {addEventListener(){}};
    h.context.window.addEventListener = () => {};
    h.context.bindMobile();
    await h.elements.get('push-enable').onclick();
    assert.equal(h.calls[0], 'permission');
    assert.equal(h.elements.get('push-test').disabled, false);
    await h.elements.get('push-test').onclick();
    assert.deepEqual(requests.map(r => r[0]), ['/api/push/subscribe', '/api/push/status', '/api/push/test']);
    assert.equal(requests[0][1], requests[2][1]);
  }
});

test('denied permission never creates or stores a subscription', async () => {
  const h = harness({permission: 'denied'});
  await h.context.enableDevicePush();
  assert.equal(h.calls.some(c => c[0] === 'subscribe' || c[0] === 'request'), false);
  assert.equal(h.calls.at(-1)[2], true);
});

test('turning off push removes server delivery before unsubscribing the device', async () => {
  const h = harness(); h.setSubscription();
  await h.context.disableDevicePush();
  assert.equal(h.calls[0][1], '/api/push/unsubscribe');
  assert.equal(h.calls[1], 'unsubscribe');
  assert.equal(h.elements.get('push-disable').disabled, true);
});

test('sign out still works when the browser has no PushManager', async () => {
  const h = harness({withPush: false});
  await h.context.signOutWorkdesk();
  assert.equal(h.calls[0][1], '/auth/logout');
  assert.deepEqual(h.calls.at(-1), ['navigate', '/login']);
});

test('all mobile DOM bindings exist and scripts load in dependency order', () => {
  const html = fs.readFileSync(path.join(root, 'static/index.html'), 'utf8');
  const ids = [...code.matchAll(/\$\('([^']+)'\)/g)].map(m => m[1]);
  for (const id of ids) assert.ok(html.includes(`id="${id}"`), id);
  assert.ok(html.indexOf('/static/mobile.js') < html.indexOf('/static/app.js'));
  const manifest = JSON.parse(fs.readFileSync(path.join(root, 'static/manifest.webmanifest'), 'utf8'));
  assert.equal(manifest.start_url, '/');
  for (const icon of manifest.icons) assert.ok(fs.existsSync(path.join(root, icon.src)));
});

test('service worker notification clicks open the inbox without trusting payload URLs', async () => {
  const listeners = {}, calls = [];
  const self = {location: {origin: 'https://workdesk.example'}, addEventListener: (type, fn) => listeners[type] = fn,
    clients: {matchAll: async () => [], openWindow: async url => calls.push(url)}};
  vm.runInNewContext(fs.readFileSync(path.join(root, 'static/sw.js'), 'utf8'), {self, URL});
  let pending;
  listeners.notificationclick({notification: {data: {url: 'https://evil.example'}, close(){}}, waitUntil: p => pending = p});
  await pending;
  assert.deepEqual(calls, ['/?view=notifications']);
});

test('phone saves preview choices per subscription and reports failed registration', async () => {
  const h = harness({apple:true, installed:true});
  h.context.state.data = {phone_access:{remote:true, push:{public_key:'YWJjZA'}}};
  h.context.document = {addEventListener(){}};
  h.context.window.addEventListener = () => {};
  h.context.bindMobile();
  const saved = [];
  h.context.request = async (url, opts) => {
    if (url.endsWith('/subscribe')) saved.push(JSON.parse(opts.body).previews);
    return {subscribed:true, previews:saved.at(-1)};
  };
  const setting = h.elements.get('push-previews');
  setting.checked = true;
  await h.context.enableDevicePush();
  assert.equal(h.elements.get('push-enable').disabled, true);
  setting.checked = false;
  setting.onchange();
  assert.equal(h.elements.get('push-enable').disabled, false);
  await h.context.enableDevicePush();
  assert.deepEqual(saved, [true, false]);
  assert.equal(setting.checked, false);
  h.context.request = async () => ({subscribed:false});
  await h.context.enableDevicePush();
  assert.equal(h.calls.at(-1)[2], true);
  assert.equal(h.elements.get('push-test').disabled, true);
});

test('lock screen shows sender and message and follows only trusted Zulip links', async () => {
  const listeners = {}, calls = [], shown = [];
  const self = {location: {origin: 'https://workdesk.example'}, addEventListener: (type, fn) => listeners[type] = fn,
    registration: {showNotification: async (title, options) => shown.push({title, ...options})},
    clients: {matchAll: async () => [], openWindow: async url => calls.push(url)}};
  vm.runInNewContext(fs.readFileSync(path.join(root, 'static/sw.js'), 'utf8'), {self, URL});
  const url = 'https://sample.zulipchat.com/#narrow/channel/5/near/6';
  let pending;
  listeners.push({data:{json:() => ({title:'Zulip · Robin', body:'#team · Proposal', zulip_url:url})},
    waitUntil: p => pending = p});
  await pending;
  assert.equal(shown[0].title, 'Zulip · Robin');
  assert.equal(shown[0].body, '#team · Proposal');
  for (const data of [shown[0].data, {zulip:'https://team.zulipchat.com.evil.example/#narrow/channel/5'}]) {
    listeners.notificationclick({notification: {data, close(){}}, waitUntil: p => pending = p});
    await pending;
  }
  assert.deepEqual(calls, [url, '/?view=notifications']);
});
