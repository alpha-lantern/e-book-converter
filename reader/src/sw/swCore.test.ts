import { describe, expect, it } from 'vitest';
import {
  absoluteUrl,
  cacheNameFor,
  completeMarkerUrl,
  extractAssetUrls,
  isCodexCache,
  isNewerPublication,
  requestKind,
  staleCacheNames,
} from './swCore.js';

const PUB = '22222222-2222-4222-8222-222222222222';
const OLD = '33333333-3333-4333-8333-333333333333';
const ctx = {
  origin: 'https://read.example',
  scopeUrl: 'https://read.example/b/calm/',
  imageBaseUrl: 'https://proj.supabase.co/storage/v1/object/public/published/b1/p1/',
};

describe('cache names', () => {
  it('names caches codex-<publication_id>', () => {
    expect(cacheNameFor(PUB)).toBe(`codex-${PUB}`);
    expect(isCodexCache(`codex-${PUB}`)).toBe(true);
    expect(isCodexCache('workbox-precache-v2')).toBe(false);
    expect(completeMarkerUrl(ctx.scopeUrl)).toBe('https://read.example/b/calm/__codex-offline-complete');
  });

  it('deletes only older caches of the same book', () => {
    const entries = [
      { name: cacheNameFor(PUB), ownsScope: true }, // current
      { name: cacheNameFor(OLD), ownsScope: true }, // older publication of this book
      { name: 'codex-44444444-4444-4444-8444-444444444444', ownsScope: false }, // another book
      { name: 'workbox-precache-v2', ownsScope: true }, // not ours
    ];
    expect(staleCacheNames(entries, cacheNameFor(PUB))).toEqual([cacheNameFor(OLD)]);
    expect(staleCacheNames([], cacheNameFor(PUB))).toEqual([]);
  });

  it('sees a newer publication only when the id differs', () => {
    expect(isNewerPublication(PUB, OLD)).toBe(true);
    expect(isNewerPublication(PUB, PUB)).toBe(false);
    expect(isNewerPublication(PUB, null)).toBe(false);
    expect(isNewerPublication(PUB, '')).toBe(false);
  });
});

describe('requestKind', () => {
  const kind = (url: string) => requestKind(new URL(url), ctx);

  it('classifies the page, assets and publication images', () => {
    expect(kind('https://read.example/b/calm/')).toBe('page');
    expect(kind('https://read.example/b/calm')).toBe('page');
    expect(kind('https://read.example/b/calm/?x=1')).toBe('page');
    expect(kind('https://read.example/_astro/client.abc.js')).toBe('asset');
    expect(kind('https://read.example/icons/icon-192.png')).toBe('asset');
    expect(kind('https://read.example/favicon.svg')).toBe('asset');
    expect(kind(`${ctx.imageBaseUrl}assets/a.webp`)).toBe('image');
  });

  it('leaves everything else alone', () => {
    expect(kind('https://read.example/b/other/')).toBe('other');
    expect(kind('https://read.example/b/calm/sw.js')).toBe('other');
    expect(kind('https://read.example/')).toBe('other');
    expect(kind('https://proj.supabase.co/storage/v1/object/public/published/b1/p2/assets/a.webp')).toBe('other');
    expect(kind(`${ctx.imageBaseUrl}../p2/a.webp`)).toBe('other');
    expect(kind('https://evil.example/_astro/x.js')).toBe('other');
    expect(kind('https://i.ytimg.com/vi/x/hqdefault.jpg')).toBe('other');
  });
});

describe('extractAssetUrls', () => {
  it('finds same-origin scripts, styles and island modules', () => {
    const html = `
      <link rel="stylesheet" href="/_astro/Layout.a1.css">
      <script type="module" src="/_astro/page.b2.js"></script>
      <astro-island component-url="/_astro/DynamicReader.c3.js" renderer-url="/_astro/client.d4.js"
        before-hydration-url="/_astro/astro.e5.js?x=1&amp;y=2"></astro-island>
      <link rel="icon" href="/favicon.svg">
      <img src="https://proj.supabase.co/x.webp">
      <script src="https://evil.example/_astro/x.js"></script>
      <a href="/b/other/">x</a>
      <link href="/_astro/Layout.a1.css">`;
    expect(extractAssetUrls(html, 'https://read.example/b/calm/')).toEqual([
      'https://read.example/_astro/Layout.a1.css',
      'https://read.example/_astro/page.b2.js',
      'https://read.example/_astro/DynamicReader.c3.js',
      'https://read.example/_astro/client.d4.js',
      'https://read.example/_astro/astro.e5.js?x=1&y=2',
      'https://read.example/favicon.svg',
    ]);
  });
});

describe('absoluteUrl', () => {
  it('resolves the root-relative files of the worker config against the scope', () => {
    expect(absoluteUrl('/b/calm/manifest.webmanifest', ctx.scopeUrl)).toBe('https://read.example/b/calm/manifest.webmanifest');
    expect(absoluteUrl('/favicon.svg', ctx.scopeUrl)).toBe('https://read.example/favicon.svg');
  });
  it('keeps absolute URLs, including other origins', () => {
    const img = `${ctx.imageBaseUrl}assets/x.webp`;
    expect(absoluteUrl(img, ctx.scopeUrl)).toBe(img);
  });
  it('returns null for values that are not URLs', () => {
    expect(absoluteUrl('http://[bad', ctx.scopeUrl)).toBeNull();
  });
});
