import { describe, expect, it, vi } from 'vitest';
import {
  PublishedBookError,
  coverUrls,
  fetchPublishedBook,
  isValidSlug,
  parsePublishedBook,
  publicAssetBaseUrl,
  publicationImageResolver,
  publicationImageUrls,
} from './publishedBook';
import { lookupPublishedBook } from './bookRequest';
import { ASSET_BASE, BOOK_ID, PUBLIC_BASE, PUB_ID, SUPABASE_URL, manifest, rpcRow } from './testData';

const bbox = { x0: 0, y0: 0, x1: 0, y1: 0 };

function fakeFetch(body: string, status = 200) {
  return vi.fn(async (_url: string | URL | Request, _init?: RequestInit) => new Response(body, { status }));
}

const config = (fetch: typeof globalThis.fetch) => ({ supabaseUrl: SUPABASE_URL, anonKey: 'anon-key', fetch });

describe('isValidSlug', () => {
  it.each(['a', 'a-calm-book', 'book-2'])('accepts %s', (slug) => expect(isValidSlug(slug)).toBe(true));
  it.each(['', 'A', 'a--b', '-a', 'a-', 'a_b', '../x', 'a/b', 'a'.repeat(201), undefined])('rejects %s', (slug) =>
    expect(isValidSlug(slug)).toBe(false),
  );
});

describe('parsePublishedBook', () => {
  it('maps a valid row', () => {
    expect(parsePublishedBook(rpcRow())).toMatchObject({
      bookId: BOOK_ID,
      publicationId: PUB_ID,
      slug: 'a-calm-book',
      hasCover: true,
      assetBase: ASSET_BASE,
    });
  });

  it('returns null for a JSON null (unknown or unpublished)', () => {
    expect(parsePublishedBook(null)).toBeNull();
  });

  it.each([
    ['an array', []],
    ['a string', 'x'],
    ['a bad book_id', rpcRow({ book_id: 'nope' })],
    ['a bad publication_id', rpcRow({ publication_id: 42 })],
    ['a bad slug', rpcRow({ slug: 'Bad Slug' })],
    ['a bad published_at', rpcRow({ published_at: 'yesterday' })],
    ['a non-boolean has_cover', rpcRow({ has_cover: 'true' })],
    ['an asset_base outside the publication', rpcRow({ asset_base: `published/${BOOK_ID}/` })],
    ['an asset_base with ..', rpcRow({ asset_base: `published/${BOOK_ID}/${PUB_ID}/../` })],
    ['an asset_base in another bucket', rpcRow({ asset_base: `book_images/${BOOK_ID}/${PUB_ID}/` })],
    ['an invalid manifest', rpcRow({ manifest: { version: '1', meta: {}, blocks: [] } })],
  ])('rejects %s', (_label, data) => {
    expect(() => parsePublishedBook(data)).toThrow(PublishedBookError);
  });
});

describe('fetchPublishedBook', () => {
  it('POSTs the slug to the RPC with the anon key', async () => {
    const fetch = fakeFetch(JSON.stringify(rpcRow()));
    const book = await fetchPublishedBook('a-calm-book', config(fetch));
    expect(book?.publicationId).toBe(PUB_ID);
    expect(fetch).toHaveBeenCalledTimes(1);
    const [url, init] = fetch.mock.calls[0];
    expect(url).toBe(`${SUPABASE_URL}/rest/v1/rpc/get_published_book`);
    expect(init?.method).toBe('POST');
    expect(JSON.parse(String(init?.body))).toEqual({ p_slug: 'a-calm-book' });
    expect((init?.headers as Record<string, string>).apikey).toBe('anon-key');
    expect((init?.headers as Record<string, string>).Authorization).toBe('Bearer anon-key');
  });

  it('strips a path from the Supabase URL', async () => {
    const fetch = fakeFetch('null');
    await fetchPublishedBook('x', { supabaseUrl: `${SUPABASE_URL}/some/path/`, anonKey: 'k', fetch });
    expect(fetch.mock.calls[0][0]).toBe(`${SUPABASE_URL}/rest/v1/rpc/get_published_book`);
  });

  it.each(['null', '', '  '])('returns null for the body %j', async (body) => {
    expect(await fetchPublishedBook('a-calm-book', config(fakeFetch(body)))).toBeNull();
  });

  it('returns null without a request for impossible slugs', async () => {
    const fetch = fakeFetch('null');
    expect(await fetchPublishedBook('../../etc', config(fetch))).toBeNull();
    expect(fetch).not.toHaveBeenCalled();
  });

  it('throws on HTTP errors, invalid JSON and a row for another slug', async () => {
    await expect(fetchPublishedBook('a-calm-book', config(fakeFetch('{}', 500)))).rejects.toThrow(PublishedBookError);
    await expect(fetchPublishedBook('a-calm-book', config(fakeFetch('{nope')))).rejects.toThrow(PublishedBookError);
    await expect(fetchPublishedBook('other-book', config(fakeFetch(JSON.stringify(rpcRow()))))).rejects.toThrow(
      'slug mismatch',
    );
  });

  it('throws when not configured', async () => {
    await expect(fetchPublishedBook('a', { supabaseUrl: '', anonKey: '', fetch: fakeFetch('null') })).rejects.toThrow(
      PublishedBookError,
    );
    await expect(
      fetchPublishedBook('a', { supabaseUrl: 'ftp://x', anonKey: 'k', fetch: fakeFetch('null') }),
    ).rejects.toThrow(PublishedBookError);
  });
});

describe('lookupPublishedBook', () => {
  const env = { supabaseUrl: SUPABASE_URL, anonKey: 'k', noindex: true };

  it('gives the same not-found for unknown slugs and impossible ones', async () => {
    expect(await lookupPublishedBook('unknown', env, fakeFetch('null'))).toEqual({ kind: 'not-found' });
    expect(await lookupPublishedBook('Not A Slug', env, fakeFetch('null'))).toEqual({ kind: 'not-found' });
    expect(await lookupPublishedBook(undefined, env, fakeFetch('null'))).toEqual({ kind: 'not-found' });
  });

  it('turns failures into error without leaking details', async () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {});
    expect(await lookupPublishedBook('a-calm-book', env, fakeFetch('', 503))).toEqual({ kind: 'error' });
    expect(spy).toHaveBeenCalled();
    spy.mockRestore();
  });

  it('builds the public asset base and cover URLs', async () => {
    const result = await lookupPublishedBook('a-calm-book', env, fakeFetch(JSON.stringify(rpcRow())));
    expect(result.kind).toBe('ok');
    if (result.kind !== 'ok') return;
    expect(result.assetBaseUrl).toBe(PUBLIC_BASE);
    expect(result.cover?.webp).toBe(`${PUBLIC_BASE}cover.webp`);
  });
});

describe('asset URLs', () => {
  it('builds the public folder URL from asset_base', () => {
    expect(publicAssetBaseUrl(`${SUPABASE_URL}/`, ASSET_BASE)).toBe(PUBLIC_BASE);
  });

  it('gives cover URLs only when the publication has a cover', () => {
    expect(coverUrls(PUBLIC_BASE, false)).toBeNull();
    expect(coverUrls(PUBLIC_BASE, true)).toEqual({
      webp: `${PUBLIC_BASE}cover.webp`,
      png192: `${PUBLIC_BASE}cover-192.png`,
      png512: `${PUBLIC_BASE}cover-512.png`,
    });
  });

  it('resolves relative srcs under the publication and nothing else', () => {
    const resolve = publicationImageResolver(PUBLIC_BASE);
    expect(resolve('assets/a.webp')).toBe(`${PUBLIC_BASE}assets/a.webp`);
    for (const src of [
      '../x/assets/a.webp',
      'assets/../../../other/a.webp',
      'assets/%2E%2E/a.webp',
      '/storage/v1/object/public/other/a.webp',
      'https://evil.example/a.webp',
      `${PUBLIC_BASE}assets/a.webp`,
      '//evil.example/a.webp',
      'javascript:alert(1)',
    ]) {
      expect(resolve(src), src).toBeNull();
    }
  });

  it('lists every image of the publication once, cover first, skipping unsafe and hidden ones', () => {
    const book = parsePublishedBook(
      rpcRow({
        manifest: manifest({}, [
          { id: 'i2', type: 'image', content: '', src: 'assets/a.webp', bbox },
          { id: 'i3', type: 'image', content: '', src: 'assets/b.png', bbox },
          { id: 'i4', type: 'image', content: '', src: 'https://evil.example/x.png', bbox },
          { id: 'i5', type: 'image', content: '', src: '../escape.png', bbox },
          { id: 'i6', type: 'image', content: '', src: 'assets/hidden.webp', bbox, properties: { hidden: true } },
        ]),
      }),
    )!;
    expect(publicationImageUrls(book, PUBLIC_BASE)).toEqual([
      `${PUBLIC_BASE}cover.webp`,
      `${PUBLIC_BASE}cover-192.png`,
      `${PUBLIC_BASE}cover-512.png`,
      `${PUBLIC_BASE}assets/a.webp`,
      `${PUBLIC_BASE}assets/b.png`,
    ]);
  });
});
