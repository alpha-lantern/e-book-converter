/**
 * The hosted reader's only data source: `get_published_book(p_slug)` over
 * Supabase REST (phase-3 CONTRACTS section 3). Everything that depends on the
 * RPC's return shape lives here, so integration can adjust it in one place.
 *
 * Shape (supabase/migrations/20261219000000_publishing_and_covers.sql; null for
 * unknown and unpublished slugs alike):
 *   { book_id, publication_id, slug, published_at, manifest, has_cover,
 *     asset_base: "published/<book_id>/<publication_id>/" }
 */
import { relativeAssetResolver } from '@codex/ui';
import type { ResolveImageSrc } from '@codex/ui';
import type { CodexManifest } from '../types/codex';
import { validateManifest } from '../utils/manifestLoader';

export interface PublishedBook {
  bookId: string;
  publicationId: string;
  slug: string;
  publishedAt: string;
  manifest: CodexManifest;
  hasCover: boolean;
  /** Storage path prefix inside `/storage/v1/object/public/`, e.g. "published/<book>/<pub>/". */
  assetBase: string;
}

export interface PublishedBookConfig {
  supabaseUrl: string;
  anonKey: string;
  fetch?: typeof fetch;
}

/** The RPC answered with something that does not match the contract. */
export class PublishedBookError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'PublishedBookError';
  }
}

/** Same format the database enforces on `books.slug` (at most 200 chars). */
const SLUG_RE = /^[a-z0-9]+(-[a-z0-9]+)*$/;
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function isValidSlug(slug: unknown): slug is string {
  return typeof slug === 'string' && slug.length <= 200 && SLUG_RE.test(slug);
}

/** Origin-only Supabase URL ("https://x.supabase.co"), or null when it is not http(s). */
export function normalizeSupabaseUrl(value: string | undefined): string | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:' && url.protocol !== 'http:') return null;
    return url.origin;
  } catch {
    return null;
  }
}

/**
 * Validates the RPC result. Returns null for a JSON null (unknown or
 * unpublished); throws PublishedBookError for anything that breaks the shape.
 */
export function parsePublishedBook(data: unknown): PublishedBook | null {
  if (data === null) return null;
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw new PublishedBookError('get_published_book returned a non-object');
  }
  const row = data as Record<string, unknown>;
  const { book_id, publication_id, slug, published_at, manifest, has_cover, asset_base } = row;

  if (typeof book_id !== 'string' || !UUID_RE.test(book_id)) throw new PublishedBookError('invalid book_id');
  if (typeof publication_id !== 'string' || !UUID_RE.test(publication_id)) {
    throw new PublishedBookError('invalid publication_id');
  }
  if (!isValidSlug(slug)) throw new PublishedBookError('invalid slug');
  if (typeof published_at !== 'string' || Number.isNaN(Date.parse(published_at))) {
    throw new PublishedBookError('invalid published_at');
  }
  if (typeof has_cover !== 'boolean') throw new PublishedBookError('invalid has_cover');
  // The prefix must be exactly this publication's folder in the public bucket.
  if (asset_base !== `published/${book_id}/${publication_id}/`) {
    throw new PublishedBookError('invalid asset_base');
  }
  try {
    validateManifest(manifest);
  } catch (err) {
    throw new PublishedBookError(`invalid manifest: ${(err as Error).message}`);
  }

  return {
    bookId: book_id,
    publicationId: publication_id,
    slug,
    publishedAt: published_at,
    manifest: manifest as CodexManifest,
    hasCover: has_cover,
    assetBase: asset_base,
  };
}

/**
 * Fetches a published book by slug. Resolves to null for slugs that cannot
 * exist (no request is made) and for unknown or unpublished ones; rejects on
 * network errors, non-2xx answers and malformed results.
 */
export async function fetchPublishedBook(slug: string, config: PublishedBookConfig): Promise<PublishedBook | null> {
  if (!isValidSlug(slug)) return null;
  const base = normalizeSupabaseUrl(config.supabaseUrl);
  if (!base || !config.anonKey) throw new PublishedBookError('Supabase URL or anon key is not configured');

  const doFetch = config.fetch ?? fetch;
  // GET: the function is STABLE, so PostgREST accepts it as a read (docs/phase-3/BACKEND.md).
  const url = `${base}/rest/v1/rpc/get_published_book?p_slug=${encodeURIComponent(slug)}`;
  const res = await doFetch(url, {
    method: 'GET',
    headers: {
      apikey: config.anonKey,
      Authorization: `Bearer ${config.anonKey}`,
      Accept: 'application/json',
    },
  });
  if (!res.ok) throw new PublishedBookError(`get_published_book failed with HTTP ${res.status}`);

  const text = await res.text();
  let data: unknown;
  try {
    // PostgREST answers an empty body or `null` for a NULL jsonb result.
    data = text.trim() === '' ? null : JSON.parse(text);
  } catch {
    throw new PublishedBookError('get_published_book returned invalid JSON');
  }
  const book = parsePublishedBook(data);
  // Never serve a row for another slug, whatever the RPC returned.
  if (book && book.slug !== slug) throw new PublishedBookError('slug mismatch');
  return book;
}

/** Absolute public URL of the publication folder, ending in "/". */
export function publicAssetBaseUrl(supabaseUrl: string, assetBase: string): string {
  const origin = normalizeSupabaseUrl(supabaseUrl);
  if (!origin) throw new PublishedBookError('invalid Supabase URL');
  return `${origin}/storage/v1/object/public/${assetBase}`;
}

export interface CoverUrls {
  webp: string;
  png192: string;
  png512: string;
}

export function coverUrls(baseUrl: string, hasCover: boolean): CoverUrls | null {
  if (!hasCover) return null;
  return { webp: `${baseUrl}cover.webp`, png192: `${baseUrl}cover-192.png`, png512: `${baseUrl}cover-512.png` };
}

/** Image resolver for a publication: relative srcs only, always under `baseUrl`. */
export function publicationImageResolver(baseUrl: string): ResolveImageSrc {
  return relativeAssetResolver(baseUrl);
}

/** Every image URL a publication shows (for the offline cache), deduplicated, cover first. */
export function publicationImageUrls(book: PublishedBook, baseUrl: string): string[] {
  const resolve = publicationImageResolver(baseUrl);
  const urls = new Set<string>();
  const cover = coverUrls(baseUrl, book.hasCover);
  if (cover) {
    urls.add(cover.webp);
    urls.add(cover.png192);
    urls.add(cover.png512);
  }
  for (const block of book.manifest.blocks ?? []) {
    if (block.type !== 'image' || block.properties?.hidden === true) continue;
    const url = typeof block.src === 'string' ? resolve(block.src) : null;
    if (url) urls.add(url);
  }
  return [...urls];
}
