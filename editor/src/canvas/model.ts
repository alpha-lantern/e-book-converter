/**
 * Pure block operations of the canvas. Every function returns a new array and
 * never mutates its input, so history snapshots can share unchanged blocks.
 */
import type { CodexBlock } from '@codex/ui/types';
import { MAX_BLOCKS, newBlockId } from '../data/manifestRules';
import {
  insertRuns,
  markdownToRuns,
  normalizeRuns,
  replaceText,
  runsLength,
  runsText,
  runsToMarkdown,
  splitRuns,
  type Run,
} from './inline';

/** What the type picker offers; `ul`/`ol` are `li` blocks with list info. */
export type BlockKind = 'p' | 'h1' | 'h2' | 'h3' | 'h4' | 'h5' | 'h6' | 'ul' | 'ol' | 'caption';

export const KIND_LABELS: Record<BlockKind, string> = {
  p: 'Paragraph',
  h1: 'Heading 1',
  h2: 'Heading 2',
  h3: 'Heading 3',
  h4: 'Heading 4',
  h5: 'Heading 5',
  h6: 'Heading 6',
  ul: 'Bulleted item',
  ol: 'Numbered item',
  caption: 'Caption',
};
export const KINDS = Object.keys(KIND_LABELS) as BlockKind[];

const TEXT_TYPES = new Set(['p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'caption']);
const HEADING_RE = /^h([1-6])$/;
const ZERO_BOX = { x0: 0, y0: 0, x1: 0, y1: 0 };

export type TextBlock = CodexBlock & { type: 'p' | 'h1' | 'h2' | 'h3' | 'h4' | 'h5' | 'h6' | 'li' | 'caption' };
export const isTextBlock = (b: CodexBlock | null | undefined): b is TextBlock => !!b && TEXT_TYPES.has(b.type);
export const isHidden = (b: CodexBlock) => b.properties?.hidden === true;

export function kindOf(b: CodexBlock): BlockKind | null {
  if (b.type === 'li') return b.list?.ordered ? 'ol' : 'ul';
  return TEXT_TYPES.has(b.type) ? (b.type as BlockKind) : null;
}

export function blockLabel(b: CodexBlock): string {
  const k = kindOf(b);
  if (k) return KIND_LABELS[k];
  if (b.type === 'image') return 'Image';
  if (b.type === 'widget') return b.properties?.kind === 'youtube' ? 'YouTube video' : 'Widget';
  return 'Block';
}

export const indexOf = (blocks: CodexBlock[], id: string) => blocks.findIndex((b) => b.id === id);

/** A `b-` + 10 char id not used by any block yet (CONTRACTS section 2). */
export function uniqueBlockId(blocks: CodexBlock[]): string {
  const used = new Set(blocks.map((b) => b.id));
  let id = newBlockId();
  while (used.has(id)) id = newBlockId();
  return id;
}

export function canAddBlocks(blocks: CodexBlock[], count = 1): boolean {
  return blocks.length + count <= MAX_BLOCKS;
}

function nextListId(blocks: CodexBlock[]): number {
  let max = 0;
  for (const b of blocks) if (b.type === 'li' && typeof b.list?.list_id === 'number') max = Math.max(max, b.list.list_id);
  return max + 1;
}

/** Applies a kind to one block; `blocks` is the context used to join neighbouring lists. */
function withKind(block: CodexBlock, kind: BlockKind, blocks: CodexBlock[], index: number): CodexBlock {
  const { level: _level, list: _list, ...rest } = block;
  if (kind === 'ul' || kind === 'ol') {
    const ordered = kind === 'ol';
    if (block.type === 'li' && block.list && block.list.ordered === ordered) return block;
    const near = [blocks[index - 1], blocks[index + 1]].find(
      (b) => b && b.type === 'li' && b.list && Boolean(b.list.ordered) === ordered,
    );
    const listId = near?.list?.list_id ?? nextListId(blocks);
    return { ...rest, type: 'li', list: { ordered, list_id: listId, depth: near?.list?.depth ?? 0 } };
  }
  const h = HEADING_RE.exec(kind);
  if (h) return { ...rest, type: kind, level: Number(h[1]) as 1 | 2 | 3 | 4 | 5 | 6 };
  return { ...rest, type: kind };
}

export function newTextBlock(blocks: CodexBlock[], kind: BlockKind, content = '', index = blocks.length): CodexBlock {
  const base: CodexBlock = { id: uniqueBlockId(blocks), type: 'p', content, bbox: { ...ZERO_BOX } };
  return withKind(base, kind, blocks, index);
}

export function newYouTubeBlock(blocks: CodexBlock[], videoId: string, title?: string): CodexBlock {
  const properties: Record<string, unknown> = { kind: 'youtube', video_id: videoId };
  if (title) properties.title = title;
  return { id: uniqueBlockId(blocks), type: 'widget', content: '', bbox: { ...ZERO_BOX }, properties };
}

export function updateBlock(blocks: CodexBlock[], id: string, patch: (b: CodexBlock) => CodexBlock): CodexBlock[] {
  const i = indexOf(blocks, id);
  if (i < 0) return blocks;
  const next = patch(blocks[i]);
  if (next === blocks[i]) return blocks;
  const out = blocks.slice();
  out[i] = next;
  return out;
}

export const setContent = (blocks: CodexBlock[], id: string, content: string) =>
  updateBlock(blocks, id, (b) => (b.content === content ? b : { ...b, content }));

export function setKind(blocks: CodexBlock[], id: string, kind: BlockKind): CodexBlock[] {
  const i = indexOf(blocks, id);
  if (i < 0 || !isTextBlock(blocks[i])) return blocks;
  return updateBlock(blocks, id, (b) => withKind(b, kind, blocks, i));
}

export function setHidden(blocks: CodexBlock[], id: string, hidden: boolean): CodexBlock[] {
  return updateBlock(blocks, id, (b) => {
    const { hidden: _h, ...props } = b.properties ?? {};
    if (hidden) return { ...b, properties: { ...props, hidden: true } };
    if (Object.keys(props).length === 0) {
      const { properties: _p, ...rest } = b;
      return rest;
    }
    return { ...b, properties: props };
  });
}

export function setAlt(blocks: CodexBlock[], id: string, alt: string): CodexBlock[] {
  return updateBlock(blocks, id, (b) => (b.alt === alt ? b : { ...b, alt }));
}

export function setYouTube(blocks: CodexBlock[], id: string, videoId: string, title?: string): CodexBlock[] {
  return updateBlock(blocks, id, (b) => {
    const properties: Record<string, unknown> = { kind: 'youtube', video_id: videoId };
    if (title) properties.title = title;
    if (b.properties?.hidden === true) properties.hidden = true;
    return { ...b, properties };
  });
}

/** List nesting (0-8), for `li` blocks. */
export function setDepth(blocks: CodexBlock[], id: string, delta: number): CodexBlock[] {
  return updateBlock(blocks, id, (b) => {
    if (b.type !== 'li' || !b.list) return b;
    const depth = Math.min(8, Math.max(0, (b.list.depth ?? 0) + delta));
    return depth === (b.list.depth ?? 0) ? b : { ...b, list: { ...b.list, depth } };
  });
}

export function insertAt(blocks: CodexBlock[], index: number, ...added: CodexBlock[]): CodexBlock[] {
  const out = blocks.slice();
  out.splice(Math.max(0, Math.min(index, blocks.length)), 0, ...added);
  return out;
}

export const removeBlock = (blocks: CodexBlock[], id: string) => blocks.filter((b) => b.id !== id);

/** Moves the block at `from` to `to` (indices in the current array). */
export function moveTo(blocks: CodexBlock[], from: number, to: number): CodexBlock[] {
  if (from === to || from < 0 || from >= blocks.length || to < 0 || to >= blocks.length) return blocks;
  const out = blocks.slice();
  const [b] = out.splice(from, 1);
  out.splice(to, 0, b);
  return out;
}

export function moveBy(blocks: CodexBlock[], id: string, delta: number): CodexBlock[] {
  const i = indexOf(blocks, id);
  return i < 0 ? blocks : moveTo(blocks, i, i + delta);
}

export interface SplitResult {
  blocks: CodexBlock[];
  /** The new block, or null when nothing was split (an empty list item became a paragraph). */
  newId: string | null;
}

/**
 * Enter: the text after the caret moves to a new block below. Splitting at the
 * end of a heading makes a paragraph; an empty list item ends the list
 * (becomes a paragraph) instead of adding another item.
 */
export function splitBlock(blocks: CodexBlock[], id: string, offset: number): SplitResult {
  const i = indexOf(blocks, id);
  const b = blocks[i];
  if (!isTextBlock(b)) return { blocks, newId: null };
  const runs = markdownToRuns(b.content);
  if (b.type === 'li' && runsText(runs).trim() === '') return { blocks: setKind(blocks, id, 'p'), newId: null };
  const [left, right] = splitRuns(runs, offset);
  const kind: BlockKind = HEADING_RE.test(b.type) && runsLength(right) === 0 ? 'p' : (kindOf(b) as BlockKind);
  const { page: _page, properties, ...base } = b;
  const created: CodexBlock = {
    ...withKind({ ...base, id: uniqueBlockId(blocks), bbox: { ...ZERO_BOX } }, kind, blocks, i),
    content: runsToMarkdown(right),
  };
  if (properties?.hidden === true) created.properties = { hidden: true };
  const out = blocks.slice();
  out[i] = { ...b, content: runsToMarkdown(left) };
  out.splice(i + 1, 0, created);
  return { blocks: out, newId: created.id as string };
}

/**
 * Backspace at the start of a block: its text is appended to the previous
 * text block. Returns where the caret goes, or null when there is no text
 * block directly above.
 */
export function mergeWithPrevious(blocks: CodexBlock[], id: string): { blocks: CodexBlock[]; focusId: string; offset: number } | null {
  const i = indexOf(blocks, id);
  const prev = blocks[i - 1];
  const cur = blocks[i];
  if (i <= 0 || !isTextBlock(prev) || !isTextBlock(cur)) return null;
  const a = markdownToRuns(prev.content);
  const b = markdownToRuns(cur.content);
  const out = blocks.slice();
  out[i - 1] = { ...prev, content: runsToMarkdown(normalizeRuns([...a, ...b])) };
  out.splice(i, 1);
  return { blocks: out, focusId: prev.id as string, offset: runsLength(a) };
}

/** Inserts runs at a selection (paste of one paragraph). */
export function insertInto(blocks: CodexBlock[], id: string, start: number, end: number, inserted: Run[]) {
  const b = blocks.find((x) => x.id === id);
  if (!isTextBlock(b)) return blocks;
  return setContent(blocks, id, runsToMarkdown(insertRuns(markdownToRuns(b.content), start, end, inserted)));
}

/**
 * Pastes several paragraphs: the first joins the text before the selection,
 * the last joins the text after it, the others become new blocks of the same
 * kind (paragraphs for headings).
 */
export function pasteParagraphs(
  blocks: CodexBlock[],
  id: string,
  start: number,
  end: number,
  paras: Run[][],
): { blocks: CodexBlock[]; focusId: string; offset: number } {
  const i = indexOf(blocks, id);
  const b = blocks[i];
  if (!isTextBlock(b) || paras.length === 0) return { blocks, focusId: id, offset: start };
  const runs = markdownToRuns(b.content);
  if (paras.length === 1) {
    return {
      blocks: setContent(blocks, id, runsToMarkdown(insertRuns(runs, start, end, paras[0]))),
      focusId: id,
      offset: start + runsLength(paras[0]),
    };
  }
  const [before] = splitRuns(runs, start);
  const [, after] = splitRuns(runs, end);
  const kind: BlockKind = HEADING_RE.test(b.type) ? 'p' : (kindOf(b) as BlockKind);
  let out = blocks.slice();
  out[i] = { ...b, content: runsToMarkdown(normalizeRuns([...before, ...paras[0]])) };
  const added: CodexBlock[] = [];
  const last = paras.length - 1;
  for (let k = 1; k <= last; k++) {
    const content = k === last ? normalizeRuns([...paras[k], ...after]) : paras[k];
    const nb = newTextBlock([...out, ...added], kind, runsToMarkdown(content), i + k);
    if (nb.type === 'li' && b.type === 'li' && b.list) nb.list = { ...b.list };
    added.push(nb);
  }
  out = insertAt(out, i + 1, ...added);
  return { blocks: out, focusId: added[added.length - 1].id as string, offset: runsLength(paras[last]) };
}

// ---------------------------------------------------------------------------
// Find and replace (on the visible text, not the markdown markers)

export interface Match {
  id: string;
  start: number;
  end: number;
}

export function findMatches(blocks: CodexBlock[], query: string, caseSensitive: boolean): Match[] {
  if (!query) return [];
  const q = caseSensitive ? query : query.toLocaleLowerCase();
  const out: Match[] = [];
  for (const b of blocks) {
    if (!isTextBlock(b) || !b.content) continue;
    let text = runsText(markdownToRuns(b.content));
    if (!caseSensitive) text = text.toLocaleLowerCase();
    // toLocaleLowerCase can change lengths for a few characters; offsets then
    // only stay right for same-length text, so skip such blocks for safety.
    if (!caseSensitive && text.length !== runsLength(markdownToRuns(b.content))) continue;
    let from = 0;
    for (;;) {
      const at = text.indexOf(q, from);
      if (at < 0) break;
      out.push({ id: b.id as string, start: at, end: at + q.length });
      from = at + Math.max(1, q.length);
    }
  }
  return out;
}

/** Replaces the given matches (all from one findMatches call) in one pass. */
export function replaceMatches(blocks: CodexBlock[], matches: Match[], replacement: string): CodexBlock[] {
  const byBlock = new Map<string, Match[]>();
  for (const m of matches) byBlock.set(m.id, [...(byBlock.get(m.id) ?? []), m]);
  let out = blocks;
  for (const [id, ms] of byBlock) {
    const b = out.find((x) => x.id === id);
    if (!isTextBlock(b)) continue;
    let runs = markdownToRuns(b.content);
    // Right to left, so earlier offsets stay valid.
    for (const m of [...ms].sort((x, y) => y.start - x.start)) runs = replaceText(runs, m.start, m.end, replacement);
    out = setContent(out, id, runsToMarkdown(runs));
  }
  return out;
}
