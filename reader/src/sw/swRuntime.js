// Event handlers of the per-book service worker (/b/<slug>/sw.js).
//
// Classic worker script, concatenated after swCore.js by
// src/server/serviceWorker.ts, which also defines CODEX_SW_CONFIG:
//   { publicationId, scope, imageBaseUrl, images: string[], extra: string[] }
// Not imported anywhere as a module.

/* global CODEX_SW_CONFIG, cacheNameFor, isCodexCache, completeMarkerUrl, staleCacheNames,
   isNewerPublication, requestKind, extractAssetUrls, absoluteUrl */

const CFG = CODEX_SW_CONFIG;
const ORIGIN = self.location.origin;
const SCOPE_URL = new URL(CFG.scope, ORIGIN).href;
const CACHE = cacheNameFor(CFG.publicationId);
const COMPLETE = completeMarkerUrl(SCOPE_URL);
const CTX = { origin: ORIGIN, scopeUrl: SCOPE_URL, imageBaseUrl: CFG.imageBaseUrl };

async function cacheUrl(cache, input) {
  // CFG.extra is root-relative: resolve it, or `new URL(url)` throws and the
  // offline copy is never marked complete.
  const url = absoluteUrl(input, SCOPE_URL);
  if (!url) throw new Error('not a URL: ' + input);
  const crossOrigin = new URL(url).origin !== ORIGIN;
  try {
    const res = await fetch(url, { mode: crossOrigin ? 'cors' : 'same-origin', credentials: 'omit' });
    if (res.ok) return cache.put(url, res);
    throw new Error('HTTP ' + res.status);
  } catch (err) {
    if (!crossOrigin) throw err;
    // Storage without CORS headers: keep an opaque copy, which <img> can still use.
    const opaque = await fetch(url, { mode: 'no-cors', credentials: 'omit' });
    if (opaque.type !== 'opaque' && !opaque.ok) throw err;
    return cache.put(url, opaque);
  }
}

async function cacheAll(cache, urls) {
  const results = await Promise.allSettled(urls.map((url) => cacheUrl(cache, url)));
  return results.every((r) => r.status === 'fulfilled');
}

async function ownCaches() {
  const names = (await caches.keys()).filter(isCodexCache);
  return Promise.all(
    names.map(async (name) => ({ name, ownsScope: Boolean(await (await caches.open(name)).match(SCOPE_URL)) })),
  );
}

async function forgetBook() {
  // The book was unpublished: drop its offline copy and stop serving it.
  const entries = await ownCaches();
  await Promise.all(entries.filter((e) => e.ownsScope).map((e) => caches.delete(e.name)));
  await self.registration.unregister();
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const page = await fetch(SCOPE_URL, { cache: 'no-store', credentials: 'same-origin' });
      if (!page.ok) throw new Error('book page answered ' + page.status);
      if (isNewerPublication(CFG.publicationId, page.headers.get('X-Codex-Publication'))) {
        throw new Error('a newer publication exists; the next update installs it');
      }
      const html = await page.clone().text();
      const cache = await caches.open(CACHE);
      await cache.put(SCOPE_URL, page);
      const complete = await cacheAll(cache, [...extractAssetUrls(html, SCOPE_URL), ...CFG.extra, ...CFG.images]);
      if (complete) await cache.put(COMPLETE, new Response('1'));
      await self.skipWaiting();
    })(),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const stale = staleCacheNames(await ownCaches(), CACHE);
      await Promise.all(stale.map((name) => caches.delete(name)));
      await self.clients.claim();
    })(),
  );
});

async function pageResponse(request) {
  try {
    const res = await fetch(request);
    if (res.status === 404) {
      await forgetBook();
    } else if (res.ok && isNewerPublication(CFG.publicationId, res.headers.get('X-Codex-Publication'))) {
      // Republished: fetch the new worker, which caches the new copy and deletes this one.
      self.registration.update().catch(() => {});
    }
    return res;
  } catch (err) {
    const cached = await caches.match(SCOPE_URL, { cacheName: CACHE });
    if (cached) return cached;
    throw err;
  }
}

async function cacheFirst(request) {
  const cached = await caches.match(request.url);
  if (cached) return cached;
  const res = await fetch(request);
  if (res.ok || res.type === 'opaque') {
    const copy = res.clone();
    caches.open(CACHE).then((cache) => cache.put(request.url, copy)).catch(() => {});
  }
  return res;
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const kind = requestKind(new URL(request.url), CTX);
  if (kind === 'page' && request.mode === 'navigate') event.respondWith(pageResponse(request));
  else if (kind === 'asset' || kind === 'image') event.respondWith(cacheFirst(request));
});

// The page sends the JS/CSS it loaded before this worker controlled it
// (chunks imported by the islands do not appear in the HTML).
self.addEventListener('message', (event) => {
  const data = event.data;
  if (!data || data.type !== 'codex-cache-urls' || !Array.isArray(data.urls)) return;
  const urls = data.urls
    .slice(0, 500)
    .filter((u) => typeof u === 'string')
    .filter((u) => {
      try {
        const kind = requestKind(new URL(u), CTX);
        return kind === 'asset' || kind === 'image';
      } catch {
        return false;
      }
    });
  event.waitUntil(
    (async () => {
      const cache = await caches.open(CACHE);
      const missing = [];
      for (const url of urls) if (!(await cache.match(url))) missing.push(url);
      await cacheAll(cache, missing);
      // Retry the publication's own files too, and mark the copy complete once all are in.
      const required = [...CFG.extra, ...CFG.images].map((u) => absoluteUrl(u, SCOPE_URL)).filter(Boolean);
      const absent = [];
      for (const url of required) if (!(await cache.match(url))) absent.push(url);
      if (absent.length === 0 || (await cacheAll(cache, absent))) {
        if (await cache.match(SCOPE_URL)) await cache.put(COMPLETE, new Response('1'));
      }
    })(),
  );
});
