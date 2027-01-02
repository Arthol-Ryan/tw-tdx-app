const CACHE_NAME = 'tw-tdx-shell-20270102v32d';
const SHELL_URLS = [
  './',
  './index.html',
  './assets/app.min.css?v=20270102v32c',
  './assets/app-core.min.js?v=20270102d',
  './assets/v3-flagship.js?v=20270102v32c',
  './assets/home-boards.min.js?v=20270101d',
  './assets/txf-night.min.js?v=20270101d'
];

self.addEventListener('install', (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_URLS)).catch(() => {})
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);

  // Never cache cross-origin APIs (Cloudflare KV, Fugle, cnyes) or live JSON data files
  if (url.origin !== self.location.origin || url.pathname.includes('/data/')) {
    return;
  }

  // Cache-first for versioned static assets (JS/CSS)
  if (url.pathname.includes('/assets/')) {
    event.respondWith(
      caches.match(req).then((cached) => {
        if (cached) return cached;
        return fetch(req).then((resp) => {
          if (resp && resp.status === 200) {
            const clone = resp.clone();
            caches.open(CACHE_NAME).then((c) => c.put(req, clone));
          }
          return resp;
        });
      })
    );
    return;
  }

  // Network-first with cache fallback for index.html / navigation
  if (req.mode === 'navigate' || url.pathname.endsWith('/') || url.pathname.endsWith('.html')) {
    event.respondWith(
      fetch(req).then((resp) => {
        if (resp && resp.status === 200) {
          const clone = resp.clone();
          caches.open(CACHE_NAME).then((c) => c.put(req, clone));
        }
        return resp;
      }).catch(() => caches.match(req))
    );
  }
});
