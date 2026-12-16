import type { CodexBlock } from '@codex/ui/types';
import { findManifestProblem } from '../data/manifestRules';
import { markdownToRuns } from './inline';
import {
  findMatches,
  mergeWithPrevious,
  moveBy,
  moveTo,
  newTextBlock,
  newYouTubeBlock,
  pasteParagraphs,
  replaceMatches,
  setHidden,
  setKind,
  splitBlock,
  uniqueBlockId,
} from './model';

const BOX = { x0: 1, y0: 2, x1: 3, y1: 4 };
const blk = (id: string, type: CodexBlock['type'], content: string, extra: Partial<CodexBlock> = {}): CodexBlock => ({
  id,
  type,
  content,
  bbox: BOX,
  page: 3,
  ...extra,
});

const sample = (): CodexBlock[] => [
  blk('h', 'h2', 'Starting small', { level: 2 }),
  blk('p1', 'p', 'Begin with **one container** and one plant.'),
  blk('p2', 'p', 'Water it *weekly*.'),
  blk('img', 'image', '', { src: 'assets/a.webp', alt: 'Pots' }),
  blk('l1', 'li', 'First', { list: { ordered: true, list_id: 4, depth: 0 } }),
];

const ids = (bs: CodexBlock[]) => bs.map((b) => b.id);
const ID_RE = /^b-[A-Za-z0-9_-]{10}$/;
const manifest = (blocks: CodexBlock[]) => ({ meta: { title: 'T', author: 'A', base_size: 12 }, blocks });

describe('block ids', () => {
  it('creates b- + 10 chars ids that are unique in the book', () => {
    const bs = sample();
    const seen = new Set<string>();
    for (let i = 0; i < 500; i++) {
      const id = uniqueBlockId(bs);
      expect(id).toMatch(ID_RE);
      seen.add(id);
    }
    expect(seen.size).toBe(500);
  });

  it('never reuses an id that exists', () => {
    const spy = vi.spyOn(crypto, 'getRandomValues');
    // First draw collides with an existing id ("b-AAAAAAAAAA"), second does not.
    let n = 0;
    spy.mockImplementation(<T extends ArrayBufferView | null>(arr: T): T => {
      (arr as unknown as Uint8Array).fill(n++ === 0 ? 0 : 1);
      return arr;
    });
    const id = uniqueBlockId([blk('b-AAAAAAAAAA', 'p', 'x')]);
    expect(id).toBe('b-BBBBBBBBBB');
  });

  it('new blocks have zero bbox, no page, and pass the manifest rules', () => {
    const bs = sample();
    const p = newTextBlock(bs, 'h3', 'Hi');
    const v = newYouTubeBlock(bs, 'dQw4w9WgXcQ', 'Demo');
    expect(p).toMatchObject({ type: 'h3', level: 3, content: 'Hi', bbox: { x0: 0, y0: 0, x1: 0, y1: 0 } });
    expect(p.page).toBeUndefined();
    expect(v).toMatchObject({ type: 'widget', content: '', properties: { kind: 'youtube', video_id: 'dQw4w9WgXcQ', title: 'Demo' } });
    expect(findManifestProblem(manifest([...bs, p, v]))).toBeNull();
  });
});

describe('split and merge', () => {
  it('splits at the caret, keeping formatting and creating a new block of the same kind', () => {
    const bs = sample();
    const { blocks, newId } = splitBlock(bs, 'p1', 16); // "Begin with one c|ontainer..."
    expect(newId).toMatch(ID_RE);
    expect(blocks[1].content).toBe('Begin with **one c**');
    expect(blocks[2]).toMatchObject({ id: newId, type: 'p', content: '**ontainer** and one plant.', bbox: { x0: 0, y0: 0, x1: 0, y1: 0 } });
    expect(blocks[2].page).toBeUndefined();
    expect(bs[1].content).toBe('Begin with **one container** and one plant.'); // input untouched
    expect(findManifestProblem(manifest(blocks))).toBeNull();
  });

  it('turns Enter at the end of a heading into a new paragraph', () => {
    const { blocks } = splitBlock(sample(), 'h', 'Starting small'.length);
    expect(blocks[1]).toMatchObject({ type: 'p', content: '' });
    expect(blocks[1].level).toBeUndefined();
  });

  it('continues a list, and ends it on an empty item', () => {
    const { blocks, newId } = splitBlock(sample(), 'l1', 5);
    const item = blocks.find((b) => b.id === newId);
    expect(item).toMatchObject({ type: 'li', list: { ordered: true, list_id: 4, depth: 0 } });
    const ended = splitBlock(blocks, newId as string, 0);
    expect(ended.newId).toBeNull();
    expect(ended.blocks.find((b) => b.id === newId)).toMatchObject({ type: 'p' });
  });

  it('merges a block into the previous text block and reports the caret position', () => {
    const r = mergeWithPrevious(sample(), 'p2');
    expect(r).not.toBeNull();
    expect(ids(r!.blocks)).toEqual(['h', 'p1', 'img', 'l1']);
    expect(r!.blocks[1].content).toBe('Begin with **one container** and one plant.Water it *weekly*.');
    expect(r).toMatchObject({ focusId: 'p1', offset: 'Begin with one container and one plant.'.length });
  });

  it('does not merge into an image', () => {
    expect(mergeWithPrevious(sample(), 'l1')).toBeNull();
    expect(mergeWithPrevious(sample(), 'h')).toBeNull();
  });

  it('pastes several paragraphs around the caret', () => {
    const paras = [markdownToRuns('A'), markdownToRuns('**B**'), markdownToRuns('C')];
    const r = pasteParagraphs(sample(), 'p2', 6, 6, paras); // "Water |it *weekly*."
    expect(r.blocks.slice(2, 5).map((b) => b.content)).toEqual(['Water A', '**B**', 'Cit *weekly*.']);
    expect(r.offset).toBe(1);
    expect(r.focusId).toBe(r.blocks[4].id);
  });
});

describe('reorder, type and visibility', () => {
  it('moves blocks by one and to an index, without mutating', () => {
    const bs = sample();
    expect(ids(moveBy(bs, 'p2', -1))).toEqual(['h', 'p2', 'p1', 'img', 'l1']);
    expect(ids(moveBy(bs, 'h', -1))).toEqual(ids(bs));
    expect(ids(moveTo(bs, 0, 4))).toEqual(['p1', 'p2', 'img', 'l1', 'h']);
    expect(ids(bs)).toEqual(['h', 'p1', 'p2', 'img', 'l1']);
  });

  it('changes types: headings get a level, list items join a neighbouring list', () => {
    let bs = setKind(sample(), 'p1', 'h4');
    expect(bs[1]).toMatchObject({ type: 'h4', level: 4 });
    bs = setKind(bs, 'p1', 'p');
    expect(bs[1].level).toBeUndefined();
    bs = moveTo(bs, 2, 3); // p2 right above l1
    bs = setKind(bs, 'p2', 'ol');
    expect(bs.find((b) => b.id === 'p2')).toMatchObject({ type: 'li', list: { ordered: true, list_id: 4 } });
    bs = setKind(bs, 'h', 'ul');
    expect(bs[0]).toMatchObject({ type: 'li', list: { ordered: false, list_id: 5, depth: 0 } });
    expect(findManifestProblem(manifest(bs))).toBeNull();
  });

  it('hides and unhides with properties.hidden, leaving other properties alone', () => {
    const v = newYouTubeBlock([], 'dQw4w9WgXcQ');
    let bs = setHidden([v], v.id as string, true);
    expect(bs[0].properties).toEqual({ kind: 'youtube', video_id: 'dQw4w9WgXcQ', hidden: true });
    bs = setHidden(bs, v.id as string, false);
    expect(bs[0].properties).toEqual({ kind: 'youtube', video_id: 'dQw4w9WgXcQ' });
    const p = setHidden(setHidden(sample(), 'p1', true), 'p1', false)[1];
    expect('properties' in p).toBe(false);
  });
});

describe('find and replace', () => {
  const bs = [
    blk('a', 'p', 'The **Garden** and the garden path.'),
    blk('b', 'h2', 'Gardens'),
    blk('c', 'image', '', { src: 'assets/x.webp', alt: 'garden' }),
    blk('d', 'p', 'A [garden link](https://g.example).'),
  ];

  it('finds matches in visible text, ignoring formatting markers and image alt text', () => {
    expect(findMatches(bs, 'garden', false)).toEqual([
      { id: 'a', start: 4, end: 10 },
      { id: 'a', start: 19, end: 25 },
      { id: 'b', start: 0, end: 6 },
      { id: 'd', start: 2, end: 8 },
    ]);
    expect(findMatches(bs, 'Garden', true).map((m) => m.id)).toEqual(['a', 'b']);
    expect(findMatches(bs, '**', false)).toEqual([]);
  });

  it('replaces all matches, keeping formatting and links', () => {
    const out = replaceMatches(bs, findMatches(bs, 'garden', false), 'yard');
    expect(out.map((b) => b.content)).toEqual(['The **yard** and the yard path.', 'yards', '', 'A [yard link](https://g.example).']);
    expect(bs[0].content).toBe('The **Garden** and the garden path.');
  });

  it('replaces one match', () => {
    const [, second] = findMatches(bs, 'garden', false);
    expect(replaceMatches(bs, [second], 'lawn')[0].content).toBe('The **Garden** and the lawn path.');
  });
});
