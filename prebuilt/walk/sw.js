/*
 * Hand-rolled Service Worker (no workbox, per plan constraints).
 *
 * Caching strategies:
 * - navigation requests        -> network-first, fall back to the cached shell
 * - scenic.json manifests      -> network-first, fall back to the cached copy
 *                               (the manifest drives markers, bubbles and
 *                               covers — a stale one breaks the map UI, so
 *                               fresh wins whenever the network is up)
 * - content assets (mp3/jpg/png/webp) -> cache-first (offline packs live in
 *   `scenic-<id>` caches written by OfflineManager; runtime copies land in
 *   `content-runtime-v2` — bumped from v1 to purge stale beihai covers whose
 *   URLs kept the same path but the bytes changed)
 * - everything else (hashed bundles, fonts) -> cache-first via runtime cache
 *
 * Activate prunes stale shell versions; scenic-* caches are version-managed
 * by OfflineManager.remove() and survive SW upgrades.
 */

const SHELL_CACHE = 'shell-v2';
const RUNTIME_CACHE = 'content-runtime-v2';

// This SW registers with scope /walk/ (the app lives under the BeijingEcho
// host's /walk/ prefix); the shell is that prefix's index + its icons.
const SHELL_URLS = [
  '/walk/',
  '/walk/manifest.json',
  '/walk/icons/icon-32.png',
  '/walk/icons/icon-192.png',
  '/walk/icons/icon-512.png',
];

const CONTENT_EXT = /\.(mp3|m4a|jpg|jpeg|png|webp|svg)$/i;
const MANIFEST_RE = /scenic\.json$/;

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(SHELL_CACHE)
      .then((cache) => cache.addAll(SHELL_URLS))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((k) => k.startsWith('shell-') && k !== SHELL_CACHE)
            .concat(keys.filter((k) => k.startsWith('content-runtime-') && k !== RUNTIME_CACHE))
            .map((k) => caches.delete(k)),
        ),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return; // tiles/fonts CDN pass through

  if (req.mode === 'navigate') {
    event.respondWith(networkFirstNavigation(req));
    return;
  }
  if (MANIFEST_RE.test(url.pathname)) {
    event.respondWith(networkFirstJson(req));
    return;
  }
  if (CONTENT_EXT.test(url.pathname)) {
    event.respondWith(cacheFirst(req));
    return;
  }
  // hashed app bundles: cache-first against the shell + runtime caches
  event.respondWith(cacheFirst(req));
});

async function networkFirstNavigation(req) {
  try {
    const fresh = await fetch(req);
    const cache = await caches.open(SHELL_CACHE);
    cache.put('/walk/', fresh.clone());
    return fresh;
  } catch {
    const cached = (await caches.match(req)) || (await caches.match('/walk/'));
    return cached || Response.error();
  }
}

async function networkFirstJson(req) {
  const cache = await caches.open(RUNTIME_CACHE);
  try {
    const fresh = await fetch(req);
    cache.put(req, fresh.clone());
    return fresh;
  } catch {
    return (await cache.match(req)) || Response.error();
  }
}

async function cacheFirst(req) {
  const cached = (await caches.match(req)) || (await caches.match(req, { cacheName: RUNTIME_CACHE }));
  if (cached) return cached;
  try {
    const fresh = await fetch(req);
    const cache = await caches.open(RUNTIME_CACHE);
    cache.put(req, fresh.clone());
    return fresh;
  } catch {
    return Response.error();
  }
}
