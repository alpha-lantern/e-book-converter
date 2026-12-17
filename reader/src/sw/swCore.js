// Pure helpers of the per-book service worker (/b/<slug>/sw.js).
//
// This file is both an ES module (imported by the unit tests) and, with the
// `export` keywords stripped by src/server/serviceWorker.ts, part of the
// classic service worker script. Keep it dependency-free plain JavaScript and
// keep every `export` at the start of a line.

/** Every offline cache of a published book is named codex-<publication_id>. */
export const CACHE_PREFIX = 'codex-';

/** @param {string} publicationId */
export function cacheNameFor(publicationId) {
  return CACHE_PREFIX + publicationId;
}

/** @param {string} name */
export function isCodexCache(name) {
  return typeof name === 'string' && name.startsWith(CACHE_PREFIX);
}

/**
 * Key stored in a cache once every file of the publication is in it; the
 * page's "Available offline" indicator looks for it.
 * @param {string} scopeUrl absolute scope URL, ending in "/"
 */
export function completeMarkerUrl(scopeUrl) {
  return scopeUrl + '__codex-offline-complete';
}

/**
 * Caches to delete when a publication's worker activates: the other codex-*
 * caches of the same book. A cache belongs to a book when it holds the book's
 * page (its scope URL); caches of other books on this origin are kept.
 * @param {Array<{ name: string, ownsScope: boolean }>} entries
 * @param {string} currentName
 * @returns {string[]}
 */
export function staleCacheNames(entries, currentName) {
  return entries
    .filter((e) => e.name !== currentName && isCodexCache(e.name) && e.ownsScope)
    .map((e) => e.name);
}

/**
 * True when a page answer names a publication other than the one this
 * worker caches, i.e. the book was republished.
 * @param {string} currentId
 * @param {string | null | undefined} seenId
 */
export function isNewerPublication(currentId, seenId) {
  return typeof seenId === 'string' && seenId !== '' && seenId !== currentId;
}

/**
 * Absolute URL of a cache entry. The worker's config lists same-origin files
 * root-relative ("/favicon.svg", "/b/<slug>/manifest.webmanifest"); they must
 * be resolved before `new URL(...).origin` and before they become cache keys.
 * @param {string} url
 * @param {string} base absolute URL to resolve against (the scope URL)
 * @returns {string | null} null for a value that is not a URL
 */
export function absoluteUrl(url, base) {
  try {
    return new URL(url, base).href;
  } catch {
    return null;
  }
}

const SAME_ORIGIN_ASSET_RE = /^\/(?:_astro\/|icons\/|favicon\.(?:svg|ico)$)/;

/**
 * What the worker does with a GET request:
 * - "page": the book page (network first, cached copy offline);
 * - "asset": the reader's own JS, CSS and icons (cache first);
 * - "image": a file of this publication (cache first);
 * - "other": not handled.
 * @param {URL} url
 * @param {{ origin: string, scopeUrl: string, imageBaseUrl: string }} ctx
 */
export function requestKind(url, ctx) {
  if (url.origin === ctx.origin) {
    const scopePath = new URL(ctx.scopeUrl).pathname;
    if (url.pathname === scopePath || url.pathname + '/' === scopePath) return 'page';
    if (SAME_ORIGIN_ASSET_RE.test(url.pathname)) return 'asset';
    return 'other';
  }
  if (ctx.imageBaseUrl && url.href.startsWith(ctx.imageBaseUrl)) return 'image';
  return 'other';
}

/**
 * Same-origin JS/CSS/icon URLs referenced by the page HTML (script src, link
 * href and Astro island attributes), absolute and deduplicated.
 * @param {string} html
 * @param {string} pageUrl
 * @returns {string[]}
 */
export function extractAssetUrls(html, pageUrl) {
  const origin = new URL(pageUrl).origin;
  const found = new Set();
  const re = /\b(?:src|href|component-url|renderer-url|before-hydration-url)\s*=\s*["']([^"'<>\s]+)["']/gi;
  let match;
  while ((match = re.exec(html)) !== null) {
    let url;
    try {
      url = new URL(match[1].replace(/&amp;/g, '&'), pageUrl);
    } catch {
      continue;
    }
    if (url.origin === origin && SAME_ORIGIN_ASSET_RE.test(url.pathname)) {
      url.hash = '';
      found.add(url.href);
    }
  }
  return [...found];
}
