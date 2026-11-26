/* Service worker: shell assets cached (stale-while-revalidate), pages
   network-first with an offline fallback, audio streams untouched. */
const VERSION = 'ytm-v1';
const SHELL = [
  '/static/tailwind.css',
  '/static/app.js',
  '/static/manifest.webmanifest',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/static/icons/maskable-512.png',
  '/offline.html',
];

self.addEventListener('install', (e) => {
  e.waitUntil(
    caches.open(VERSION).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;            // Google CDNs etc: passthrough
  if (url.pathname.startsWith('/api/')) {                // streams + JSON APIs: network
    if (url.pathname.startsWith('/api/stream')) e.respondWith(networkOnly(req));
    return;                                             // API JSON: default browser fetch
  }

  const isNav = req.mode === 'navigate' || req.headers.get('HX-Request');
  if (isNav) { e.respondWith(networkFirst(req)); return; }

  e.respondWith(staleWhileRevalidate(req));              // shell assets
});

async function networkOnly(req) {
  try { return await fetch(req); }
  catch (err) { return new Response('offline', { status: 503, headers: { 'Content-Type': 'text/plain' } }); }
}

async function networkFirst(req) {
  try {
    const res = await fetch(req);
    if (res.ok && req.mode === 'navigate') {
      const c = await caches.open(VERSION);
      c.put('/offline.html', res.clone());               // warm offline page with a real view
    }
    return res;
  } catch (err) {
    const cached = await caches.match(req);
    if (cached) return cached;
    const offline = await caches.match('/offline.html');
    return offline || new Response('You are offline.', { status: 503, headers: { 'Content-Type': 'text/html' } });
  }
}

async function staleWhileRevalidate(req) {
  const c = await caches.open(VERSION);
  const cached = await c.match(req);
  const fresh = fetch(req).then((res) => {
    if (res && res.ok) c.put(req, res.clone());
    return res;
  }).catch(() => null);
  return cached || (await fresh) || new Response('', { status: 504 });
}
