// Service worker for the installed app. It caches nothing: every page and
// price comes from the network, so the app never shows stale data or an old
// version after a deploy. It shows the price alerts the server pushes.
self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()))

self.addEventListener('push', (event) => {
  let alert
  try { alert = event.data ? event.data.json() : {} } catch { alert = { body: event.data?.text() } }
  event.waitUntil(self.registration.showNotification(alert.title || 'Stock Monitor', {
    body: alert.body || '',
    tag: alert.tag,
    renotify: Boolean(alert.tag),
    icon: '/icons/icon-192.png',
    badge: '/icons/icon-192.png',
    data: { url: alert.url || '/' },
  }))
})

// Tapping an alert opens that stock: in the app's open window if there is one.
self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const url = new URL(event.notification.data?.url || '/', self.location.origin).href
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
    const open = windows.find((client) => new URL(client.url).origin === self.location.origin)
    if (open) {
      await open.focus()
      // navigate() works only on pages this worker controls.
      try { return await open.navigate(url) } catch { /* open a new window instead */ }
    }
    return self.clients.openWindow(url)
  })())
})
