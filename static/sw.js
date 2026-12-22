'use strict';
// Cache only the generic offline message. No API responses, credentials, or work records.
const OFFLINE_CACHE = 'workdesk-offline-v3';
self.addEventListener('install', event => {
  event.waitUntil(caches.open(OFFLINE_CACHE).then(cache => Promise.all([
    cache.add('/static/offline.html'), cache.add('/static/offline.js')
  ])).then(() => self.skipWaiting()));
});
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key => key.startsWith('workdesk-offline-') && key !== OFFLINE_CACHE).map(key => caches.delete(key)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', event => {
  if (event.request.url === self.location.origin + '/static/offline.js') {
    event.respondWith(caches.match('/static/offline.js').then(script => script || fetch(event.request)));
    return;
  }
  if (event.request.mode === 'navigate' && new URL(event.request.url).origin === self.location.origin) {
    event.respondWith(fetch(event.request).then(response => response.status >= 500
      ? caches.match('/static/offline.html').then(page => page || response) : response)
      .catch(() => caches.match('/static/offline.html')));
  }
});
self.addEventListener('push', event => {
  let message = {};
  try { message = event.data?.json() || {}; } catch (_) {}
  event.waitUntil(self.registration.showNotification('GitHub Workdesk', {
    body: message.body || 'New GitHub activity. Open your inbox.',
    icon: '/static/icon-192.png', badge: '/static/icon-192.png',
    tag: message.tag || 'workdesk', data: {url: '/?view=notifications'}
  }));
});
self.addEventListener('notificationclick', event => {
  event.notification.close();
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    for (const client of windows) {
      if (new URL(client.url).origin === self.location.origin) {
        if (client.url.includes('/static/offline.html')) continue;
        client.postMessage({type: 'OPEN_NOTIFICATIONS'});
        return client.focus();
      }
    }
    return self.clients.openWindow('/?view=notifications');
  })());
});
