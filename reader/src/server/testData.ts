// Shared fixtures for the server-module tests (not imported by app code).
import type { CodexManifest } from '../types/codex';

export const BOOK_ID = '11111111-1111-4111-8111-111111111111';
export const PUB_ID = '22222222-2222-4222-8222-222222222222';
export const SUPABASE_URL = 'https://proj.supabase.co';
export const ASSET_BASE = `published/${BOOK_ID}/${PUB_ID}/`;
export const PUBLIC_BASE = `${SUPABASE_URL}/storage/v1/object/public/${ASSET_BASE}`;

const bbox = { x0: 0, y0: 0, x1: 0, y1: 0 };

export function manifest(overrides: Partial<CodexManifest['meta']> = {}, blocks: unknown[] = []): CodexManifest {
  return {
    version: '0.1.0',
    meta: { title: 'A Calm Book', author: 'Ann Author', base_size: 11, chapters: [], ...overrides },
    blocks: [
      { id: 'p1', type: 'p', content: 'Hello', bbox },
      { id: 'i1', type: 'image', content: '', src: 'assets/a.webp', bbox },
      ...blocks,
    ],
  } as CodexManifest;
}

export function rpcRow(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    book_id: BOOK_ID,
    publication_id: PUB_ID,
    slug: 'a-calm-book',
    published_at: '2026-12-17T10:00:00+00:00',
    manifest: manifest(),
    has_cover: true,
    asset_base: ASSET_BASE,
    ...overrides,
  };
}
