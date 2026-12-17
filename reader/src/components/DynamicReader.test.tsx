import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import type { CodexManifest } from '../types/codex';
import { DynamicReader } from './DynamicReader';

const manifest: CodexManifest = {
  version: '0.1.0',
  meta: { title: 'A Calm Book', author: 'Ann Author', base_size: 11, chapters: [] },
  blocks: [{ id: 'p1', type: 'p', content: 'Hello', bbox: { x0: 0, y0: 0, x1: 0, y1: 0 } }],
} as CodexManifest;

describe('DynamicReader', () => {
  it('shows a title page with the cover above title and author', () => {
    const html = renderToStaticMarkup(
      <DynamicReader initialManifest={manifest} showTitlePage coverUrl="https://x.example/cover.webp" />,
    );
    const cover = html.indexOf('src="https://x.example/cover.webp"');
    const title = html.indexOf('<h1');
    expect(cover).toBeGreaterThan(-1);
    expect(title).toBeGreaterThan(cover);
    expect(html).toContain('alt="Cover of A Calm Book"');
    expect(html.match(/<h1/g)).toHaveLength(1);
    expect(html).toContain('Hello');
  });

  it('shows the title page without a cover, and none unless asked', () => {
    expect(renderToStaticMarkup(<DynamicReader initialManifest={manifest} showTitlePage />)).not.toContain('<img');
    const plain = renderToStaticMarkup(<DynamicReader initialManifest={manifest} />);
    expect(plain).not.toContain('codex-title-page');
    expect(plain.match(/<h1/g)).toHaveLength(1);
  });
});
