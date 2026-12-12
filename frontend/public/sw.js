// Service worker for the installed app. It caches nothing: every page and
// price comes from the network, so the app never shows stale data or an old
// version after a deploy. It is here so the site can be installed, and to
// receive push alerts later.
self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()))
