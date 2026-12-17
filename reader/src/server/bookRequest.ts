/**
 * Request-level glue shared by /b/[slug], its manifest.webmanifest and sw.js:
 * environment, lookup outcome and response headers (phase-3 CONTRACTS section 7).
 */
import {
  PublishedBookError,
  coverUrls,
  fetchPublishedBook,
  publicAssetBaseUrl,
} from './publishedBook';
import type { CoverUrls, PublishedBook } from './publishedBook';

export interface ReaderEnv {
  supabaseUrl: string;
  anonKey: string;
  noindex: boolean;
}

/** Public settings, inlined at build time like the rest of the reader's PUBLIC_* variables. */
export function readerEnv(): ReaderEnv {
  return {
    supabaseUrl: import.meta.env.PUBLIC_SUPABASE_URL ?? '',
    anonKey: import.meta.env.PUBLIC_SUPABASE_ANON_KEY ?? '',
    noindex: import.meta.env.PUBLIC_NOINDEX !== 'false',
  };
}

export type BookLookup =
  | { kind: 'ok'; book: PublishedBook; assetBaseUrl: string; cover: CoverUrls | null }
  | { kind: 'not-found' }
  | { kind: 'error' };

/** Unknown and unpublished slugs both give `not-found`; failures give `error` (logged, never shown). */
export async function lookupPublishedBook(
  slug: string | undefined,
  env: ReaderEnv = readerEnv(),
  fetchImpl?: typeof fetch,
): Promise<BookLookup> {
  try {
    const book = await fetchPublishedBook(slug ?? '', {
      supabaseUrl: env.supabaseUrl,
      anonKey: env.anonKey,
      fetch: fetchImpl,
    });
    if (!book) return { kind: 'not-found' };
    const assetBaseUrl = publicAssetBaseUrl(env.supabaseUrl, book.assetBase);
    return { kind: 'ok', book, assetBaseUrl, cover: coverUrls(assetBaseUrl, book.hasCover) };
  } catch (err) {
    console.error('[reader] get_published_book:', err instanceof PublishedBookError ? err.message : err);
    return { kind: 'error' };
  }
}

/** HTML, the web manifest and sw.js: always revalidated by browsers, 60 s at the edge. */
export const PUBLIC_CACHE_CONTROL = 'public, max-age=0, s-maxage=60';
/** Errors must not stick in any cache. */
export const ERROR_CACHE_CONTROL = 'no-store';

/** Headers every on-demand response gets (the static build gets them from `_headers`). */
export function baseSecurityHeaders(noindex: boolean): Record<string, string> {
  return {
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'strict-origin-when-cross-origin',
    'X-Frame-Options': 'DENY',
    ...(noindex ? { 'X-Robots-Tag': 'noindex, nofollow' } : {}),
  };
}

/** The response header that tells the offline worker which publication a page shows. */
export const PUBLICATION_HEADER = 'X-Codex-Publication';
