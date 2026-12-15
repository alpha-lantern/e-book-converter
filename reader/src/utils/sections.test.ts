import { describe, expect, it } from 'vitest';
import type { CodexBlock } from '../types/codex';
import { splitIntoSections } from './sections';
import { assetBaseFromManifestUrl } from './bundledManifest';

const bbox = { x0: 0, y0: 0, x1: 1, y1: 1 };
const b = (type: CodexBlock['type'], content: string): CodexBlock => ({ type, content, page: 1, bbox });

describe('splitIntoSections', () => {
  const blocks = [b('p', 'front'), b('h1', 'One'), b('p', '1'), b('h3', '**Two**'), b('p', '2'), b('h2', 'Three')];

  it('creates exactly one section per chapter, front matter in the first', () => {
    const sections = splitIntoSections(blocks, [
      { title: 'One', page: 1 },
      { title: 'Two', page: 2 },
      { title: 'Three', page: 3 },
    ]);
    expect(sections.map((s) => s.map((x) => x.content))).toEqual([
      ['front', 'One', '1'],
      ['**Two**', '2'],
      ['Three'],
    ]);
  });

  it('gives an unmatched chapter an empty section without shifting the others', () => {
    const sections = splitIntoSections(blocks, [
      { title: 'One', page: 1 },
      { title: 'Missing', page: 2 },
      { title: 'Three', page: 3 },
    ]);
    expect(sections).toHaveLength(3);
    expect(sections[1]).toEqual([]);
    expect(sections[2].map((x) => x.content)).toEqual(['Three']);
  });

  it('returns everything as one section without chapters', () => {
    expect(splitIntoSections(blocks, [])).toEqual([blocks]);
  });
});

describe('assetBaseFromManifestUrl', () => {
  it.each([
    ['https://cdn.example.com/books/x/manifest.json?v=1', 'https://cdn.example.com/books/x'],
    ['/data/book.json', '/data'],
    ['/book.json', ''],
    ['javascript:alert(1)', undefined],
    ['//evil.example/book.json', undefined],
  ])('%s -> %s', (url, expected) => {
    expect(assetBaseFromManifestUrl(url)).toBe(expected);
  });
});
