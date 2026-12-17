/**
 * Rules shared by both backends and the UI for publishing, slugs and covers
 * (docs/phase-3/CONTRACTS.md sections 3, 4 and 6; docs/phase-3/BACKEND.md).
 */
import { BackendError, type CoverFiles } from './backend';

/** Same rule as books_guard_update(): lowercase letters, digits, single hyphens. */
export const SLUG_RE = /^[a-z0-9]+(-[a-z0-9]+)*$/;
export const SLUG_MAX = 200;
export const SLUG_RULE_TEXT = 'Use lowercase letters, digits and single hyphens (at most 200 characters).';

/** A readable problem with a slug, or null when it is valid. */
export function slugProblem(slug: string): string | null {
  if (!slug) return 'Enter an address.';
  if (slug.length > SLUG_MAX || !SLUG_RE.test(slug)) return SLUG_RULE_TEXT;
  return null;
}

/** Thrown by updateBook({ slug }) before anything is sent; the server's invalid_slug maps to the same. */
export function invalidSlugError(detail = SLUG_RULE_TEXT): BackendError {
  return new BackendError('unknown', 'invalid_slug', detail);
}

export function isInvalidSlugError(err: unknown): err is BackendError {
  return err instanceof BackendError && err.message === 'invalid_slug';
}

/** Server-side limit for each stored cover file (set_custom_cover, storage policy). */
export const COVER_FILE_MAX_BYTES = 5 * 1024 * 1024;

/** Checks the three prepared files before they are stored. */
export function coverFilesProblem(files: CoverFiles): string | null {
  const parts: Array<[Blob | undefined, string]> = [
    [files?.image, 'image/webp'],
    [files?.icon192, 'image/png'],
    [files?.icon512, 'image/png'],
  ];
  for (const [blob, type] of parts) {
    if (!(blob instanceof Blob) || blob.size === 0) return 'The cover files are missing.';
    if (blob.type !== type) return 'The cover files have the wrong type.';
    if (blob.size > COVER_FILE_MAX_BYTES) return 'The prepared cover is larger than 5 MB.';
  }
  return null;
}

/** Publish and unpublish calls per user per hour (take_publish_slot). */
export const PUBLISH_RATE_LIMIT = 20;
export const PUBLISH_RATE_WINDOW_MS = 60 * 60_000;

/**
 * Microseconds since the epoch of a Postgres/ISO timestamp. Date.parse keeps
 * milliseconds only; books.updated_at and publications.published_at are
 * written in the same transaction, so they must compare exactly.
 */
export function timestampMicros(iso: string): number {
  const frac = /\.(\d+)/.exec(iso)?.[1] ?? '';
  const base = Date.parse(iso.replace(/\.\d+/, ''));
  if (Number.isNaN(base)) return Number.NaN;
  return base * 1000 + Number(frac.padEnd(6, '0').slice(0, 6));
}

/**
 * CONTRACTS section 6: the published copy is behind when the current version
 * is not the frozen one, or the book row (settings, cover) changed after
 * publishing. set_custom_cover and every settings change bump updated_at.
 */
export function isPublicationBehind(
  publication: { version: number; publishedAt: string },
  book: { currentVersion: number | null; updatedAt: string },
): boolean {
  if (publication.version !== book.currentVersion) return true;
  const updated = timestampMicros(book.updatedAt);
  const published = timestampMicros(publication.publishedAt);
  if (Number.isNaN(updated) || Number.isNaN(published)) return false;
  return updated > published;
}
