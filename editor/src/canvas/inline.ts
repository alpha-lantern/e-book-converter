/**
 * Inline text model of the canvas: block `content` (the inline markdown subset
 * of CONTRACTS section 2: ***bold italic***, **bold**, *italic*, [text](url))
 * <-> "runs" (text with bold/italic/link flags) <-> the contentEditable DOM.
 *
 * Security: markdown only ever becomes HTML through @codex/ui's
 * renderInlineMarkdown (escapes everything, allows only safe links). DOM is
 * only ever read back as text plus the three allowed formats; any other
 * element, attribute or unsafe link is dropped. Nothing here builds HTML.
 */
import { renderInlineMarkdown } from '@codex/ui';
import { isAllowedLinkUrl } from '../data/manifestRules';

export interface Run {
  text: string;
  bold: boolean;
  italic: boolean;
  href: string | null;
}

type Format = Omit<Run, 'text'>;
const PLAIN: Format = { bold: false, italic: false, href: null };

const sameFormat = (a: Format, b: Format) => a.bold === b.bold && a.italic === b.italic && a.href === b.href;

/** Merges neighbours with the same format and drops empty runs. */
export function normalizeRuns(runs: Run[]): Run[] {
  const out: Run[] = [];
  for (const r of runs) {
    if (!r.text) continue;
    const last = out[out.length - 1];
    if (last && sameFormat(last, r)) out[out.length - 1] = { ...last, text: last.text + r.text };
    else out.push({ ...r });
  }
  return out;
}

export const runsText = (runs: Run[]) => runs.map((r) => r.text).join('');
export const runsLength = (runs: Run[]) => runs.reduce((n, r) => n + r.text.length, 0);

export function runsEqual(a: Run[], b: Run[]): boolean {
  const x = normalizeRuns(a);
  const y = normalizeRuns(b);
  return x.length === y.length && x.every((r, i) => r.text === y[i].text && sameFormat(r, y[i]));
}

// ---------------------------------------------------------------------------
// DOM -> runs

const SKIP_TAGS = new Set([
  'script', 'style', 'noscript', 'template', 'head', 'title', 'meta', 'link', 'iframe', 'object', 'embed',
  'svg', 'math', 'canvas', 'video', 'audio', 'img', 'picture', 'select', 'textarea', 'input', 'button',
]);
const BLOCK_TAGS = new Set([
  'p', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'ul', 'ol', 'blockquote', 'pre', 'section', 'article',
  'header', 'footer', 'aside', 'tr', 'table', 'figure', 'figcaption', 'dd', 'dt', 'dl', 'hr',
]);

export interface DomReadOptions {
  /**
   * 'paste': also read inline styles (Google Docs and Word mark bold/italic
   * with font-weight/font-style) and report block boundaries as '\n\n'.
   */
  mode?: 'editor' | 'paste';
}

/** One entry per text position source in the DOM, used for caret offsets. */
interface Piece {
  node: Node;
  /** Length in runs text (text node length, or 1 for a <br>). */
  length: number;
  kind: 'text' | 'br';
}

function formatOf(el: Element, fmt: Format, mode: 'editor' | 'paste'): Format {
  const tag = el.tagName.toLowerCase();
  let { bold, italic, href } = fmt;
  if (tag === 'strong' || tag === 'b') bold = true;
  if (tag === 'em' || tag === 'i') italic = true;
  if (tag === 'a') {
    const h = el.getAttribute('href');
    href = h !== null && isAllowedLinkUrl(h) ? h : null;
  }
  if (mode === 'paste' && el instanceof HTMLElement) {
    const w = el.style.fontWeight;
    if (w === 'bold' || w === 'bolder' || Number(w) >= 600) bold = true;
    else if (w === 'normal' || (w !== '' && Number(w) > 0 && Number(w) < 600)) bold = false;
    const s = el.style.fontStyle;
    if (s === 'italic' || s === 'oblique') italic = true;
    else if (s === 'normal') italic = false;
  }
  return { bold, italic, href };
}

function walk(
  root: Node,
  mode: 'editor' | 'paste',
  onText: (text: string, fmt: Format, piece: Piece) => void,
  onBreak: () => void,
) {
  const visit = (node: Node, fmt: Format) => {
    for (let child = node.firstChild; child; child = child.nextSibling) {
      if (child.nodeType === Node.TEXT_NODE) {
        const data = (child as Text).data;
        if (data) onText(data, fmt, { node: child, length: data.length, kind: 'text' });
        continue;
      }
      if (child.nodeType !== Node.ELEMENT_NODE) continue;
      const el = child as Element;
      const tag = el.tagName.toLowerCase();
      if (SKIP_TAGS.has(tag)) continue;
      if (tag === 'br') {
        // A trailing <br> is the browser's placeholder in an empty line, not content.
        if (mode === 'editor' && isTrailing(el, root)) continue;
        onText('\n', fmt, { node: el, length: 1, kind: 'br' });
        continue;
      }
      if (mode === 'paste' && BLOCK_TAGS.has(tag)) {
        onBreak();
        visit(el, formatOf(el, fmt, mode));
        onBreak();
        continue;
      }
      visit(el, formatOf(el, fmt, mode));
    }
  };
  visit(root, PLAIN);
}

function isTrailing(el: Element, root: Node): boolean {
  for (let n: Node | null = el; n && n !== root; n = n.parentNode) {
    for (let s = n.nextSibling; s; s = s.nextSibling) {
      if (s.nodeType === Node.ELEMENT_NODE || (s.nodeType === Node.TEXT_NODE && (s as Text).data)) return false;
    }
  }
  return true;
}

// Typing spaces in a contentEditable often produces no-break spaces.
const clean = (text: string) => text.replace(/ /g, ' ');

/** Reads an editable element (or any DOM subtree) as runs. */
export function domToRuns(root: Node): Run[] {
  const runs: Run[] = [];
  walk(
    root,
    'editor',
    (text, fmt) => runs.push({ text: clean(text), ...fmt }),
    () => undefined,
  );
  return normalizeRuns(runs);
}

function pieces(root: Node): Piece[] {
  const out: Piece[] = [];
  walk(root, 'editor', (_t, _f, piece) => out.push(piece), () => undefined);
  return out;
}

// ---------------------------------------------------------------------------
// runs -> markdown

type Emphasis = 'nested-bold' | 'nested-italic' | 'flat';

function wrap(text: string, marker: string) {
  return text ? `${marker}${text}${marker}` : '';
}

function emphasize(runs: Run[], strategy: Emphasis): string {
  if (strategy === 'flat') {
    return runs
      .map((r) => (r.bold && r.italic ? wrap(r.text, '***') : r.bold ? wrap(r.text, '**') : r.italic ? wrap(r.text, '*') : r.text))
      .join('');
  }
  const outer: 'bold' | 'italic' = strategy === 'nested-bold' ? 'bold' : 'italic';
  const inner: 'bold' | 'italic' = outer === 'bold' ? 'italic' : 'bold';
  const om = outer === 'bold' ? '**' : '*';
  const im = inner === 'bold' ? '**' : '*';
  let out = '';
  let i = 0;
  while (i < runs.length) {
    const on = runs[i][outer];
    let j = i;
    let body = '';
    while (j < runs.length && runs[j][outer] === on) {
      // Inside one outer stretch, group the inner format.
      const innerOn = runs[j][inner];
      let k = j;
      let text = '';
      while (k < runs.length && runs[k][outer] === on && runs[k][inner] === innerOn) text += runs[k++].text;
      body += innerOn ? wrap(text, im) : text;
      j = k;
    }
    out += on ? wrap(body, om) : body;
    i = j;
  }
  return out;
}

/** Link URLs may not contain parentheses in the markdown syntax; encode them. */
export function markdownSafeUrl(url: string): string {
  return url.replace(/\(/g, '%28').replace(/\)/g, '%29');
}

function serialize(runs: Run[], strategy: Emphasis): string {
  let out = '';
  let i = 0;
  while (i < runs.length) {
    const href = runs[i].href;
    let j = i;
    while (j < runs.length && runs[j].href === href) j++;
    const seg = runs.slice(i, j);
    const label = runsText(seg);
    const url = href ? markdownSafeUrl(href) : null;
    if (url && isAllowedLinkUrl(url) && label.trim() && !/[[\]]/.test(label)) {
      out += `[${emphasize(seg, strategy)}](${url})`;
    } else {
      // A label with brackets cannot be written as a link; keep the text.
      out += emphasize(seg, strategy);
    }
    i = j;
  }
  return out;
}

const STRATEGIES: Emphasis[] = ['nested-bold', 'nested-italic', 'flat'];

/**
 * Serializes runs to the inline markdown subset. The format has no escape
 * syntax, so a few combinations (for example italic text directly followed by
 * bold text, or literal asterisks next to formatting) are ambiguous; we try
 * the candidate spellings and keep the shortest that renders back to the
 * same runs, falling back to the nested spelling.
 */
export function runsToMarkdown(input: Run[]): string {
  const runs = normalizeRuns(input);
  if (runs.every((r) => !r.bold && !r.italic && !r.href)) return runsText(runs);
  let best: string | null = null;
  for (const s of STRATEGIES) {
    const md = serialize(runs, s);
    if ((best === null || md.length < best.length) && runsEqual(markdownToRuns(md), runs)) best = md;
  }
  return best ?? serialize(runs, STRATEGIES[0]);
}

// ---------------------------------------------------------------------------
// markdown -> runs / DOM

const parseCache = new Map<string, Run[]>();
const PARSE_CACHE_MAX = 4000;

/** Parses content exactly as the reader renders it (through renderInlineMarkdown). */
export function markdownToRuns(md: string): Run[] {
  if (!md) return [];
  const hit = parseCache.get(md);
  if (hit) return hit;
  const tpl = document.createElement('template');
  // Safe: renderInlineMarkdown escapes all text and only emits <strong>, <em> and safe <a>.
  tpl.innerHTML = renderInlineMarkdown(md);
  const runs = domToRuns(tpl.content);
  if (parseCache.size >= PARSE_CACHE_MAX) parseCache.clear();
  parseCache.set(md, runs);
  return runs;
}

/** Plain text of block content (formatting markers removed). */
export const plainText = (md: string) => runsText(markdownToRuns(md));

/** Fills an editable element with rendered content. */
export function renderInto(el: HTMLElement, md: string) {
  // Safe: see markdownToRuns.
  el.innerHTML = renderInlineMarkdown(md);
}

// ---------------------------------------------------------------------------
// Run editing

/** Splits runs at a text offset. */
export function splitRuns(runs: Run[], offset: number): [Run[], Run[]] {
  const left: Run[] = [];
  const right: Run[] = [];
  let pos = 0;
  for (const r of runs) {
    const end = pos + r.text.length;
    if (end <= offset) left.push(r);
    else if (pos >= offset) right.push(r);
    else {
      left.push({ ...r, text: r.text.slice(0, offset - pos) });
      right.push({ ...r, text: r.text.slice(offset - pos) });
    }
    pos = end;
  }
  return [normalizeRuns(left), normalizeRuns(right)];
}

/** Returns [before, selected, after]. */
export function sliceRuns(runs: Run[], start: number, end: number): [Run[], Run[], Run[]] {
  const [a, rest] = splitRuns(runs, start);
  const [b, c] = splitRuns(rest, end - start);
  return [a, b, c];
}

/** Format of the character before `offset` (the one at 0 for offset 0): what typing there continues. */
export function formatAt(runs: Run[], offset: number): Format {
  const target = Math.max(0, offset - 1);
  let pos = 0;
  for (const r of runs) {
    if (target < pos + r.text.length) return { bold: r.bold, italic: r.italic, href: r.href };
    pos += r.text.length;
  }
  const last = runs[runs.length - 1];
  return last ? { bold: last.bold, italic: last.italic, href: last.href } : PLAIN;
}

/** Bold/italic on a range: removes the mark when the whole range has it, else adds it. */
export function toggleMark(runs: Run[], start: number, end: number, mark: 'bold' | 'italic'): Run[] {
  const [a, b, c] = sliceRuns(runs, start, end);
  const all = b.length > 0 && b.every((r) => r[mark]);
  return normalizeRuns([...a, ...b.map((r) => ({ ...r, [mark]: !all })), ...c]);
}

export function hasMark(runs: Run[], start: number, end: number, mark: 'bold' | 'italic'): boolean {
  const [, b] = sliceRuns(runs, start, end);
  return b.length > 0 && b.every((r) => r[mark]);
}

export function setLink(runs: Run[], start: number, end: number, href: string | null): Run[] {
  const [a, b, c] = sliceRuns(runs, start, end);
  return normalizeRuns([...a, ...b.map((r) => ({ ...r, href })), ...c]);
}

/** The link covering a range, if the whole range is one link. */
export function linkAt(runs: Run[], start: number, end: number): string | null {
  const [, b] = sliceRuns(runs, start, Math.max(end, start + 1));
  const href = b[0]?.href ?? null;
  return href && b.every((r) => r.href === href) ? href : null;
}

export function insertRuns(runs: Run[], start: number, end: number, inserted: Run[]): Run[] {
  const [a, , c] = sliceRuns(runs, start, end);
  return normalizeRuns([...a, ...inserted, ...c]);
}

/** Replaces a range with plain text that takes the format of the range's first character. */
export function replaceText(runs: Run[], start: number, end: number, text: string): Run[] {
  const fmt = formatAt(runs, start === end ? start : start + 1);
  return insertRuns(runs, start, end, [{ text, ...fmt }]);
}

// ---------------------------------------------------------------------------
// Paste

const MAX_PASTE_CHARS = 200_000;

/** `[label](url)` with an unsafe url becomes its label, so pasted text never carries a link the server rejects. */
export function neutralizeUnsafeLinks(text: string): string {
  return text.replace(/\[([^[\]]+)\]\(([^()\s]+)\)/g, (whole, label: string, url: string) =>
    isAllowedLinkUrl(url) ? whole : label,
  );
}

/**
 * Clipboard -> paragraphs of runs. HTML keeps only bold, italic and safe
 * links; plain text keeps the inline markdown subset. Blank lines (or block
 * elements in HTML) separate paragraphs; single line breaks become spaces.
 */
export function clipboardToParagraphs(html: string | null, text: string | null): Run[][] {
  if (html && html.trim()) {
    // DOMParser documents are inert: no scripts run and no images load.
    const doc = new DOMParser().parseFromString(html.slice(0, MAX_PASTE_CHARS * 4), 'text/html');
    const paras: Run[][] = [[]];
    walk(
      doc.body,
      'paste',
      (t, fmt, piece) => {
        if (piece.kind === 'br') paras[paras.length - 1].push({ text: '\n', ...fmt });
        else paras[paras.length - 1].push({ text: clean(t).replace(/\s+/g, ' '), ...fmt });
      },
      () => {
        if (paras[paras.length - 1].length) paras.push([]);
      },
    );
    return paras
      .map((p) => trimRuns(normalizeRuns(p.map((r) => (r.text === '\n' ? { ...r, text: ' ' } : r)))))
      .filter((p) => runsText(p).trim() !== '');
  }
  const plain = clean((text ?? '').slice(0, MAX_PASTE_CHARS)).replace(/\r\n?/g, '\n');
  return plain
    .split(/\n[ \t]*\n+/)
    .map((p) => p.replace(/[ \t]*\n[ \t]*/g, ' ').replace(/[\u0000-\u0008\u000b-\u001f\u007f]/g, '').trim())
    .filter(Boolean)
    .map((p) => markdownToRuns(neutralizeUnsafeLinks(p)));
}

function trimRuns(runs: Run[]): Run[] {
  const out = runs.map((r) => ({ ...r }));
  while (out.length && !out[0].text.trimStart()) out.shift();
  while (out.length && !out[out.length - 1].text.trimEnd()) out.pop();
  if (out.length) {
    out[0].text = out[0].text.replace(/^\s+/, '');
    out[out.length - 1].text = out[out.length - 1].text.replace(/\s+$/, '');
  }
  return normalizeRuns(out);
}

// ---------------------------------------------------------------------------
// Caret and selection as text offsets

export interface TextRange {
  start: number;
  end: number;
}

function offsetOf(root: HTMLElement, node: Node, offset: number): number {
  const boundary = root.ownerDocument.createRange();
  boundary.setStart(node, offset);
  boundary.collapse(true);
  let pos = 0;
  for (const p of pieces(root)) {
    if (p.kind === 'text') {
      if (p.node === node) return pos + Math.min(offset, p.length);
      // Counted when the whole text node ends at or before the boundary.
      if (boundary.comparePoint(p.node, p.length) <= 0) pos += p.length;
      else break;
    } else {
      const parent = p.node.parentNode as Node;
      const idx = Array.prototype.indexOf.call(parent.childNodes, p.node) as number;
      if (boundary.comparePoint(parent, idx + 1) <= 0) pos += p.length;
      else break;
    }
  }
  return pos;
}

/** The selection inside `root` as text offsets, or null when it is elsewhere. */
export function getSelectionOffsets(root: HTMLElement): TextRange | null {
  const sel = root.ownerDocument.getSelection();
  if (!sel || sel.rangeCount === 0) return null;
  const range = sel.getRangeAt(0);
  if (!root.contains(range.startContainer) || !root.contains(range.endContainer)) return null;
  const start = offsetOf(root, range.startContainer, range.startOffset);
  const end = offsetOf(root, range.endContainer, range.endOffset);
  return start <= end ? { start, end } : { start: end, end: start };
}

function pointAt(root: HTMLElement, offset: number): [Node, number] {
  let pos = 0;
  for (const p of pieces(root)) {
    if (offset <= pos + p.length) {
      if (p.kind === 'text') return [p.node, offset - pos];
      const parent = p.node.parentNode as Node;
      const idx = Array.prototype.indexOf.call(parent.childNodes, p.node) as number;
      return [parent, offset - pos === 0 ? idx : idx + 1];
    }
    pos += p.length;
  }
  return [root, root.childNodes.length];
}

export function setSelectionOffsets(root: HTMLElement, start: number, end = start) {
  const sel = root.ownerDocument.getSelection();
  if (!sel) return;
  const range = root.ownerDocument.createRange();
  const [sn, so] = pointAt(root, start);
  const [en, eo] = pointAt(root, end);
  range.setStart(sn, so);
  range.setEnd(en, eo);
  sel.removeAllRanges();
  sel.addRange(range);
}

/** DOM Range for a text range (used for find highlights). */
export function rangeFor(root: HTMLElement, start: number, end: number): Range {
  const range = root.ownerDocument.createRange();
  const [sn, so] = pointAt(root, start);
  const [en, eo] = pointAt(root, end);
  range.setStart(sn, so);
  range.setEnd(en, eo);
  return range;
}

export const textLength = (root: HTMLElement) => pieces(root).reduce((n, p) => n + p.length, 0);
