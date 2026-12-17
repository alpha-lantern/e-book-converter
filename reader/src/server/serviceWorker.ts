/**
 * Builds /b/<slug>/sw.js: a small hand-written service worker scoped to one
 * book (phase-3 CONTRACTS section 7). The script embeds the publication id
 * and image list, so republishing changes its bytes and the browser installs
 * the new worker, which caches the new copy and deletes the old one.
 */
import coreSource from '../sw/swCore.js?raw';
import runtimeSource from '../sw/swRuntime.js?raw';

export interface ServiceWorkerConfig {
  publicationId: string;
  /** Root-relative scope, "/b/<slug>/". */
  scope: string;
  /** Absolute URL of the publication's public folder, ending in "/". */
  imageBaseUrl: string;
  /** Absolute URLs of every image (and cover file) of the publication. */
  images: string[];
  /** Root-relative same-origin files to cache besides the page's own JS/CSS. */
  extra: string[];
}

/** JSON that is also safe to embed in a script (no line separators, no "</"). */
function scriptJson(value: unknown): string {
  return JSON.stringify(value)
    .replace(/</g, '\\u003c')
    .replace(/\u2028/g, '\\u2028')
    .replace(/\u2029/g, '\\u2029');
}

/** swCore.js as a classic script: the same functions without `export`. */
export function classicCore(source: string = coreSource): string {
  return source.replace(/^export\s+/gm, '');
}

export function renderServiceWorker(config: ServiceWorkerConfig): string {
  return [
    '/* Codex offline reader: one book, one publication. Generated per request. */',
    "'use strict';",
    `const CODEX_SW_CONFIG = ${scriptJson(config)};`,
    classicCore(),
    runtimeSource,
  ].join('\n');
}
