import type { CodexBlock } from '../types/codex';

/**
 * Turns the flat block list of a manifest into render units:
 *  - consecutive `li` blocks with the same list id become one (nested) list;
 *  - an image and an adjacent caption become one figure;
 *  - everything else renders on its own.
 *
 * Also validates image URLs (see `safeImageSrc`). Manifest content is untrusted.
 */

export interface ListItemNode {
  block: CodexBlock;
  /** Lists nested under this item (deeper `depth`). */
  children: ListNode[];
}

export interface ListNode {
  ordered: boolean;
  items: ListItemNode[];
}

export type RenderUnit =
  | { kind: 'block'; key: string; block: CodexBlock }
  | { kind: 'list'; key: string; list: ListNode }
  | {
      kind: 'figure';
      key: string;
      image: CodexBlock;
      caption?: CodexBlock;
      /** True when the caption came before the image in reading order. */
      captionFirst: boolean;
    };

const MAX_DEPTH = 8;

function listKey(block: CodexBlock): number | null {
  if (block.type !== 'li') return null;
  const id = block.list?.list_id;
  // `li` without list info: all such consecutive items form one unordered list.
  return typeof id === 'number' ? id : -1;
}

function depthOf(block: CodexBlock): number {
  const d = block.list?.depth;
  return typeof d === 'number' && Number.isFinite(d) ? Math.min(MAX_DEPTH, Math.max(0, Math.floor(d))) : 0;
}

/** Builds a nested list from consecutive items of one list (depth 0 = top level). */
export function buildList(items: CodexBlock[]): ListNode {
  const root: ListNode = { ordered: Boolean(items[0]?.list?.ordered), items: [] };
  // stack[i] is the open list at nesting level i.
  const stack: ListNode[] = [root];

  for (const block of items) {
    // Never jump more than one level deeper than the current list, and never
    // nest under a list that has no item yet.
    let depth = Math.min(depthOf(block), stack.length);
    while (depth > 0 && stack[Math.min(depth, stack.length) - 1].items.length === 0) depth--;

    if (depth < stack.length) {
      stack.length = depth + 1;
    } else {
      const parent = stack[stack.length - 1];
      const child: ListNode = { ordered: Boolean(block.list?.ordered), items: [] };
      parent.items[parent.items.length - 1].children.push(child);
      stack.push(child);
    }
    stack[stack.length - 1].items.push({ block, children: [] });
  }
  return root;
}

function keyOf(block: CodexBlock, index: number): string {
  return block.id ? String(block.id) : `b${index}`;
}

/** Groups blocks into render units (lists, figures, single blocks), preserving order. */
export function groupBlocks(blocks: CodexBlock[]): RenderUnit[] {
  const units: RenderUnit[] = [];
  let i = 0;
  while (i < blocks.length) {
    const block = blocks[i];
    const next = blocks[i + 1];

    const lk = listKey(block);
    if (lk !== null) {
      let j = i;
      while (j < blocks.length && listKey(blocks[j]) === lk) j++;
      units.push({ kind: 'list', key: keyOf(block, i), list: buildList(blocks.slice(i, j)) });
      i = j;
      continue;
    }

    if (block.type === 'image') {
      if (next?.type === 'caption') {
        units.push({ kind: 'figure', key: keyOf(block, i), image: block, caption: next, captionFirst: false });
        i += 2;
      } else {
        units.push({ kind: 'figure', key: keyOf(block, i), image: block, captionFirst: false });
        i += 1;
      }
      continue;
    }

    // Caption above its image, unless that image already has a caption below it.
    if (block.type === 'caption' && next?.type === 'image' && blocks[i + 2]?.type !== 'caption') {
      units.push({ kind: 'figure', key: keyOf(next, i + 1), image: next, caption: block, captionFirst: true });
      i += 2;
      continue;
    }

    units.push({ kind: 'block', key: keyOf(block, i), block });
    i += 1;
  }
  return units;
}

const LOOPBACK_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]']);
// Characters allowed in a manifest-relative path (no scheme, no query/fragment, no backslash).
const RELATIVE_PATH_RE = /^[A-Za-z0-9._~\-/%]+$/;

/**
 * Returns a safe URL for an image `src`, or null if it must not be rendered.
 *
 * Allowed:
 *  - `https:` URLs (`http:` only for loopback hosts, i.e. a local Supabase);
 *  - root-relative paths (`/x/y.webp`);
 *  - manifest-relative paths (`assets/y.webp`), resolved against `assetBase`
 *    (the directory containing the manifest) when one is given.
 * Rejected: every other scheme (`javascript:`, `data:`, `blob:`, `file:`, ...),
 * protocol-relative URLs (`//host/x`), backslashes, whitespace/control
 * characters, and `..` path segments. `data:` is rejected outright, including
 * `data:image/webp`: the parser never emits inline images, so there is nothing
 * to justify the extra surface.
 */
export function safeImageSrc(src: unknown, assetBase?: string): string | null {
  if (typeof src !== 'string') return null;
  const value = src.trim();
  if (!value || value.length > 2048) return null;
  // Whitespace, control characters and backslashes are never legitimate here and
  // are how scheme / host checks get confused ("java\tscript:", "/\\evil.com").
  if (/[\s\u0000-\u001f\u007f\\]/.test(value)) return null;

  if (/^[A-Za-z][A-Za-z0-9+.-]*:/.test(value)) {
    let url: URL;
    try {
      url = new URL(value);
    } catch {
      return null;
    }
    if (url.username || url.password) return null;
    if (url.protocol === 'https:') return url.href;
    if (url.protocol === 'http:' && LOOPBACK_HOSTS.has(url.hostname)) return url.href;
    return null;
  }

  if (value.startsWith('//')) return null;

  const path = value.split(/[?#]/, 1)[0];
  if (path.split('/').some((segment) => segment === '..' || /^%2e%2e$/i.test(segment))) return null;

  if (value.startsWith('/')) return value;

  if (!RELATIVE_PATH_RE.test(value)) return null;
  const relative = value.replace(/^(\.\/)+/, '');
  if (!assetBase) return relative;
  return `${assetBase.replace(/\/+$/, '')}/${relative}`;
}
