import { describe, expect, it } from 'vitest';
import type { CodexBlock } from '../types/codex';
import { buildList, groupBlocks, safeImageSrc } from './blockLayout';

const bbox = { x0: 0, y0: 0, x1: 1, y1: 1 };
let n = 0;
const block = (type: CodexBlock['type'], content = '', extra: Partial<CodexBlock> = {}): CodexBlock => ({
  id: `id-${++n}`,
  type,
  content,
  page: 1,
  bbox,
  ...extra,
});
const li = (content: string, list_id: number, depth = 0, ordered = false) =>
  block('li', content, { list: { list_id, depth, ordered } });

describe('groupBlocks: lists', () => {
  it('groups consecutive li blocks with the same list_id', () => {
    const units = groupBlocks([block('p', 'a'), li('1', 1), li('2', 1), li('x', 2, 0, true), block('p', 'b')]);
    expect(units.map((u) => u.kind)).toEqual(['block', 'list', 'list', 'block']);
    const [, first, second] = units;
    expect(first.kind === 'list' && first.list.items.map((i) => i.block.content)).toEqual(['1', '2']);
    expect(first.kind === 'list' && first.list.ordered).toBe(false);
    expect(second.kind === 'list' && second.list.ordered).toBe(true);
  });

  it('splits a list interrupted by another block', () => {
    const units = groupBlocks([li('1', 1), block('p', 'x'), li('2', 1)]);
    expect(units.map((u) => u.kind)).toEqual(['list', 'block', 'list']);
  });

  it('nests items by depth', () => {
    const list = buildList([li('a', 1), li('a.1', 1, 1, true), li('a.2', 1, 1, true), li('a.2.1', 1, 2), li('b', 1)]);
    expect(list.items.map((i) => i.block.content)).toEqual(['a', 'b']);
    const sub = list.items[0].children[0];
    expect(sub.ordered).toBe(true);
    expect(sub.items.map((i) => i.block.content)).toEqual(['a.1', 'a.2']);
    expect(sub.items[1].children[0].items[0].block.content).toBe('a.2.1');
  });

  it('never skips levels or nests under nothing', () => {
    const list = buildList([li('deep first', 1, 3), li('jump', 1, 5)]);
    expect(list.items.map((i) => i.block.content)).toEqual(['deep first']);
    expect(list.items[0].children[0].items[0].block.content).toBe('jump');
  });

  it('treats li without list info as one unordered list', () => {
    const units = groupBlocks([block('li', 'a'), block('li', 'b')]);
    expect(units).toHaveLength(1);
    expect(units[0].kind === 'list' && units[0].list.items).toHaveLength(2);
  });
});

describe('groupBlocks: figures', () => {
  const img = () => block('image', '', { src: 'assets/a.webp', alt: 'A' });

  it('pairs an image with the caption after it', () => {
    const units = groupBlocks([img(), block('caption', 'Fig 1')]);
    expect(units).toHaveLength(1);
    expect(units[0].kind === 'figure' && units[0].caption?.content).toBe('Fig 1');
    expect(units[0].kind === 'figure' && units[0].captionFirst).toBe(false);
  });

  it('pairs a caption with the image after it', () => {
    const units = groupBlocks([block('caption', 'Above'), img()]);
    expect(units).toHaveLength(1);
    expect(units[0].kind === 'figure' && units[0].captionFirst).toBe(true);
  });

  it('prefers the caption below when an image has captions on both sides', () => {
    const units = groupBlocks([block('caption', 'stray'), img(), block('caption', 'below')]);
    expect(units.map((u) => u.kind)).toEqual(['block', 'figure']);
    expect(units[1].kind === 'figure' && units[1].caption?.content).toBe('below');
  });

  it('keeps lone images and captions', () => {
    const units = groupBlocks([img(), block('p', 'x'), block('caption', 'alone')]);
    expect(units.map((u) => u.kind)).toEqual(['figure', 'block', 'block']);
  });
});

describe('safeImageSrc', () => {
  it.each([
    ['https://cdn.example.com/a.webp', 'https://cdn.example.com/a.webp'],
    ['/local-assets/assets/a.webp', '/local-assets/assets/a.webp'],
    ['assets/p1-img1.webp', 'assets/p1-img1.webp'],
    ['./assets/a.webp', 'assets/a.webp'],
    ['http://127.0.0.1:54321/storage/v1/object/public/book_assets/a.webp',
      'http://127.0.0.1:54321/storage/v1/object/public/book_assets/a.webp'],
  ])('accepts %s', (src, expected) => {
    expect(safeImageSrc(src)).toBe(expected);
  });

  it.each([
    'javascript:alert(1)',
    'JavaScript:alert(1)',
    ' javascript:alert(1)',
    'java\tscript:alert(1)',
    'data:image/webp;base64,AAAA',
    'data:image/svg+xml,<svg onload=alert(1)>',
    'vbscript:x',
    'blob:https://x/1',
    'file:///etc/passwd',
    'http://evil.example/a.webp',
    'https://user:pw@evil.example/a.webp',
    '//evil.example/a.webp',
    '/\\evil.example/a.webp',
    '\\\\evil.example\\a.webp',
    'assets/../../secret.webp',
    '/a/%2e%2e/b.webp',
    'assets/a b.webp',
    'assets/a.webp"onerror="x',
    '',
    null,
    undefined,
    42,
  ])('rejects %s', (src) => {
    expect(safeImageSrc(src)).toBeNull();
  });

  it('resolves manifest-relative paths against the asset base', () => {
    expect(safeImageSrc('assets/a.webp', '/local-assets/')).toBe('/local-assets/assets/a.webp');
    expect(safeImageSrc('assets/a.webp', 'https://cdn.example.com/book')).toBe(
      'https://cdn.example.com/book/assets/a.webp',
    );
    // Absolute and root-relative URLs ignore the base.
    expect(safeImageSrc('https://x.example/a.webp', '/local-assets')).toBe('https://x.example/a.webp');
    expect(safeImageSrc('/a.webp', '/local-assets')).toBe('/a.webp');
  });
});
