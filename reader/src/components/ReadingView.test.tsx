import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import type { CodexBlock } from '../types/codex';
import { ReadingView } from './ReadingView';

const bbox = { x0: 0, y0: 0, x1: 1, y1: 1 };
let n = 0;
const b = (type: CodexBlock['type'], content = '', extra: Partial<CodexBlock> = {}): CodexBlock => ({
  id: `b${++n}`,
  type,
  content,
  page: 1,
  bbox,
  ...extra,
});

const render = (blocks: CodexBlock[], assetBaseUrl?: string) =>
  renderToStaticMarkup(<ReadingView blocks={blocks} chapters={[]} assetBaseUrl={assetBaseUrl} />);

describe('ReadingView', () => {
  it('renders h4-h6 as real headings', () => {
    const html = render([b('h4', 'four'), b('h5', 'five'), b('h6', 'six')]);
    expect(html).toMatch(/<h4[^>]*>four<\/h4>/);
    expect(html).toMatch(/<h5[^>]*>five<\/h5>/);
    expect(html).toMatch(/<h6[^>]*>six<\/h6>/);
  });

  it('renders nested ordered/unordered lists with escaped text', () => {
    const html = render([
      b('li', '<b>x</b> **bold**', { list: { list_id: 1, depth: 0, ordered: false } }),
      b('li', 'sub', { list: { list_id: 1, depth: 1, ordered: true } }),
    ]);
    expect(html).toMatch(/^<div.*<ul[^>]*><li data-block-id=\"b\d+\"><span>&lt;b&gt;x&lt;\/b&gt; <strong>bold<\/strong><\/span><ol[^>]*><li data-block-id=\"b\d+\"><span>sub<\/span><\/li><\/ol><\/li><\/ul>/);
  });

  it('renders an image with its caption as a lazy figure without layout shift', () => {
    const html = render(
      [b('image', '', { src: 'assets/a.webp', alt: 'A "cat"', aspect_ratio: 1.5 }), b('caption', 'Fig. *1*')],
      '/local-assets',
    );
    expect(html).toContain('<figure');
    expect(html).toContain('src="/local-assets/assets/a.webp"');
    expect(html).toContain('alt="A &quot;cat&quot;"');
    expect(html).toContain('loading="lazy"');
    expect(html).toContain('aspect-ratio:1.5');
    expect(html).toMatch(/<figcaption[^>]*>Fig\. <em>1<\/em><\/figcaption><\/figure>/);
  });

  it('drops images with unsafe src but keeps the caption', () => {
    const html = render([b('image', '', { src: 'javascript:alert(1)', alt: 'x' }), b('caption', 'kept')]);
    expect(html).not.toContain('<img');
    expect(html).not.toContain('javascript:');
    expect(html).toContain('kept');
  });

  it('uses an empty alt for images without alt text', () => {
    const html = render([b('image', '', { src: 'https://cdn.example.com/a.webp' })]);
    expect(html).toContain('alt=""');
  });

  it('skips hidden blocks and drops non-YouTube widgets', () => {
    const html = render([
      b('p', 'shown'),
      b('p', 'secret', { properties: { hidden: true } }),
      b('widget', '', { properties: { kind: 'counter' } }),
    ]);
    expect(html).toContain('shown');
    expect(html).not.toContain('secret');
    expect(html).not.toContain('Widget Placeholder');
    expect(html).not.toContain('counter');
  });

  it('renders a valid YouTube widget as a click-to-load embed', () => {
    const html = render([b('widget', '', { properties: { kind: 'youtube', video_id: 'dQw4w9WgXcQ', title: 'Demo' } })]);
    expect(html).toContain('aria-label="Play video: Demo"');
    expect(html).not.toContain('<iframe');
  });

  it('shows only relative images under the publication when relativeAssetsOnly is set', () => {
    const base = 'https://proj.supabase.co/storage/v1/object/public/published/b1/p1/';
    const html = renderToStaticMarkup(
      <ReadingView
        blocks={[
          b('image', '', { src: 'assets/a.webp' }),
          b('image', '', { src: 'https://cdn.example.com/b.webp' }),
          b('image', '', { src: '../c.webp' }),
        ]}
        chapters={[]}
        assetBaseUrl={base}
        relativeAssetsOnly
      />,
    );
    expect(html).toContain(`src="${base}assets/a.webp"`);
    expect(html).not.toContain('cdn.example.com');
    expect(html).not.toContain('c.webp');
  });
});
