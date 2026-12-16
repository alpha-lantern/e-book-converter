/**
 * Client copy of the manifest rules in docs/phase-2/CONTRACTS.md section 2.
 * The server (save_manifest) is authoritative; the mock backend uses this to
 * behave like it, and the editor can use it to catch problems before saving.
 */
import type { CodexBlock, CodexManifest } from '@codex/ui/types';

export const MAX_BLOCKS = 20_000;
export const MAX_BLOCK_CONTENT = 20_000;
export const MAX_MANIFEST_BYTES = 5 * 1024 * 1024;
export const MAX_ALT = 500;
export const MAX_WIDGET_TITLE = 200;

export const BLOCK_ID_RE = /^[A-Za-z0-9_-]{1,64}$/;
export const IMAGE_SRC_RE = /^assets\/([A-Za-z0-9_-]{1,64})\.(webp|png|jpg|jpeg)$/;
export const ASSET_PREFIX_RE = /^[A-Za-z0-9_-]{1,64}$/;
const LINK_RE = /\[([^[\]]+)\]\(([^()\s]+)\)/g;
const LINK_SCHEME_RE = /^(https?:\/\/|mailto:)/i;
const LINK_FORBIDDEN_RE = /[\s\u0000-\u001f\u007f<>"]/;
export const MAX_LINK_URL = 2000;

/** Same rule as @codex/ui's isSafeLinkUrl (CONTRACTS section 2). */
export function isAllowedLinkUrl(url: string): boolean {
  return url.length > 0 && url.length <= MAX_LINK_URL && LINK_SCHEME_RE.test(url) && !LINK_FORBIDDEN_RE.test(url);
}
const YOUTUBE_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const BLOCK_TYPES = new Set(['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'image', 'widget', 'li', 'caption']);

const ID_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';

/** `b-<random 10 chars>` as required for blocks the editor creates. */
export function newBlockId(): string {
  const bytes = new Uint8Array(10);
  crypto.getRandomValues(bytes);
  let out = 'b-';
  for (const b of bytes) out += ID_ALPHABET[b % ID_ALPHABET.length];
  return out;
}

/**
 * Gives every block a stable, unique id (keeps valid existing ones). Returns a
 * new manifest; the input is not modified.
 */
export function ensureBlockIds(manifest: CodexManifest): CodexManifest {
  const seen = new Set<string>();
  const blocks = (manifest.blocks ?? []).map((block) => {
    let id = block.id;
    if (!id || !BLOCK_ID_RE.test(id) || seen.has(id)) {
      do id = newBlockId();
      while (seen.has(id));
    }
    seen.add(id);
    return id === block.id ? block : { ...block, id };
  });
  return { ...manifest, blocks };
}

/** Returns a human-readable problem, or null when the manifest is acceptable. */
export function findManifestProblem(manifest: unknown): string | null {
  if (typeof manifest !== 'object' || manifest === null || Array.isArray(manifest)) {
    return 'The manifest must be an object.';
  }
  const m = manifest as CodexManifest;
  if (typeof m.meta !== 'object' || m.meta === null) return 'The manifest has no meta section.';
  if (typeof m.meta.title !== 'string' || typeof m.meta.author !== 'string') {
    return 'The book title and author must be text.';
  }
  const blocks = m.blocks ?? [];
  if (!Array.isArray(blocks)) return 'Blocks must be a list.';
  if (blocks.length > MAX_BLOCKS) return `A book can have at most ${MAX_BLOCKS} blocks.`;

  const ids = new Set<string>();
  for (let i = 0; i < blocks.length; i++) {
    const problem = blockProblem(blocks[i], ids);
    if (problem) return `Block ${i + 1}${blocks[i]?.id ? ` (${blocks[i].id})` : ''}: ${problem}`;
  }
  if (new TextEncoder().encode(JSON.stringify(manifest)).length > MAX_MANIFEST_BYTES) {
    return 'The book is larger than 5 MB.';
  }
  return null;
}

function blockProblem(block: CodexBlock, ids: Set<string>): string | null {
  if (typeof block !== 'object' || block === null) return 'not an object.';
  if (typeof block.id !== 'string' || !BLOCK_ID_RE.test(block.id)) return 'missing or invalid id.';
  if (ids.has(block.id)) return 'duplicate id.';
  ids.add(block.id);
  if (!BLOCK_TYPES.has(block.type)) return 'unknown block type.';
  if (typeof block.content !== 'string') return 'content must be text.';
  if (block.content.length > MAX_BLOCK_CONTENT) return `content is longer than ${MAX_BLOCK_CONTENT} characters.`;
  for (const m of block.content.matchAll(LINK_RE)) {
    if (!isAllowedLinkUrl(m[2])) return 'links must start with https://, http:// or mailto:.';
  }
  const b = block.bbox;
  if (!b || [b.x0, b.y0, b.x1, b.y1].some((n) => typeof n !== 'number' || !Number.isFinite(n))) {
    return 'missing bbox.';
  }
  if (block.type === 'image') {
    if (typeof block.src !== 'string' || !IMAGE_SRC_RE.test(block.src)) return 'image source must be assets/<id>.<webp|png|jpg|jpeg>.';
    if (block.alt != null && (typeof block.alt !== 'string' || block.alt.length > MAX_ALT)) {
      return `alt text must be at most ${MAX_ALT} characters.`;
    }
  }
  if (block.type === 'widget') {
    const p = block.properties ?? {};
    if (block.content !== '') return 'widgets have no text content.';
    if (p.kind !== 'youtube') return 'only YouTube widgets are supported.';
    if (typeof p.video_id !== 'string' || !YOUTUBE_ID_RE.test(p.video_id)) return 'invalid YouTube video id.';
    if (p.title !== undefined && (typeof p.title !== 'string' || p.title.length > MAX_WIDGET_TITLE)) {
      return `video title must be at most ${MAX_WIDGET_TITLE} characters.`;
    }
    const allowed = new Set(['kind', 'video_id', 'title', 'hidden']);
    if (Object.keys(p).some((k) => !allowed.has(k))) return 'unsupported widget property.';
  }
  if (block.properties?.hidden !== undefined && typeof block.properties.hidden !== 'boolean') {
    return 'hidden must be true or false.';
  }
  return null;
}
