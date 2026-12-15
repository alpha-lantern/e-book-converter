import type { CodexBlock, CodexChapter } from '../types/codex';

const HEADING_TYPES = new Set(['h1', 'h2', 'h3', 'h4', 'h5', 'h6']);

const plain = (text: string | null | undefined) => (text ?? '').replace(/\*+/g, '').trim();

/**
 * Splits blocks into one section per chapter, so section i is exactly what the
 * table of contents entry i (and page i of the navigation) shows.
 *
 * Chapters are matched in order to heading blocks (any level) with the same
 * plain-text title. Content before the first chapter heading (front matter)
 * is shown with the first section. A chapter whose heading cannot be found gets
 * an empty section instead of shifting every following chapter.
 * Without chapters, everything is a single section.
 */
export function splitIntoSections(blocks: CodexBlock[], chapters: CodexChapter[]): CodexBlock[][] {
  if (chapters.length === 0) return [blocks];

  const starts: number[] = [];
  let cursor = 0;
  for (const chapter of chapters) {
    const title = plain(chapter.title);
    let found = -1;
    for (let i = cursor; i < blocks.length; i++) {
      if (HEADING_TYPES.has(blocks[i].type) && plain(blocks[i].content) === title) {
        found = i;
        break;
      }
    }
    starts.push(found);
    if (found >= 0) cursor = found + 1;
  }

  const sections: CodexBlock[][] = chapters.map(() => []);
  const firstFound = starts.findIndex((s) => s >= 0);
  if (firstFound < 0) {
    sections[0] = blocks;
    return sections;
  }
  for (let k = 0; k < starts.length; k++) {
    if (starts[k] < 0) continue;
    let end = blocks.length;
    for (let n = k + 1; n < starts.length; n++) {
      if (starts[n] >= 0) {
        end = starts[n];
        break;
      }
    }
    const begin = k === firstFound ? 0 : starts[k];
    sections[k] = blocks.slice(begin, end);
  }
  return sections;
}
