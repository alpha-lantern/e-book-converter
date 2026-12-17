import { describe, expect, it } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import type { CodexBlock } from '../types';
import { CodexBlocks, assetBaseResolver, relativeAssetResolver } from './CodexBlocks';
import type { CodexBlocksProps } from './CodexBlocks';
import { isValidYouTubeId, youTubeEmbedUrl, youTubeWidgetOf } from '../widgets/YouTubeEmbed';

const bbox = { x0: 0, y0: 0, x1: 0, y1: 0 };
let n = 0;
const b = (type: CodexBlock['type'], content = '', extra: Partial<CodexBlock> = {}): CodexBlock => ({
  id: `b${++n}`,
  type,
  content,
  bbox,
  ...extra,
});

const render = (blocks: CodexBlock[], props: Partial<CodexBlocksProps> = {}) =>
  renderToStaticMarkup(<CodexBlocks blocks={blocks} {...props} />);

const youtube = (properties: Record<string, unknown>) => b('widget', '', { properties });

describe('data-block-id', () => {
  it('marks the outermost element of each block with its id', () => {
    const html = render([
      b('h2', 'Title', { id: 'h-1' }),
      b('p', 'Text', { id: 'p-1' }),
      b('li', 'item', { id: 'li-1', list: { list_id: 1, depth: 0, ordered: false } }),
      b('image', '', { id: 'img-1', src: 'https://cdn.example.com/a.webp' }),
      b('caption', 'cap', { id: 'cap-1' }),
    ]);
    expect(html).toMatch(/<h2 data-block-id="h-1"/);
    expect(html).toMatch(/<p data-block-id="p-1"/);
    expect(html).toMatch(/<li data-block-id="li-1"/);
    expect(html).toMatch(/<figure data-block-id="img-1"/);
    expect(html).toMatch(/<figcaption data-block-id="cap-1"/);
  });

  it('omits the attribute for blocks without an id', () => {
    const html = render([{ type: 'p', content: 'x', bbox }]);
    expect(html).not.toContain('data-block-id');
  });
});

describe('hidden blocks', () => {
  const blocks = () => [
    b('p', 'visible'),
    b('p', 'hidden text', { id: 'hid', properties: { hidden: true } }),
    b('li', 'hidden item', { properties: { hidden: true }, list: { list_id: 1, depth: 0, ordered: true } }),
    b('image', '', { src: 'https://cdn.example.com/x.webp', alt: 'hidden image', properties: { hidden: true } }),
  ];

  it('are skipped by default (reader)', () => {
    const html = render(blocks());
    expect(html).toContain('visible');
    expect(html).not.toContain('hidden text');
    expect(html).not.toContain('hidden item');
    expect(html).not.toContain('hidden image');
    expect(html).not.toContain('data-hidden');
  });

  it('render dimmed with showHidden (editor)', () => {
    const html = render(blocks(), { showHidden: true });
    expect(html).toMatch(/<p data-block-id="hid" data-hidden="true" class="[^"]*opacity-40[^"]*"/);
    expect(html).toMatch(/<li [^>]*data-hidden="true"[^>]*class="opacity-40"><span>hidden item/);
    expect(html).toMatch(/<figure [^>]*data-hidden="true"[^>]*class="my-8 opacity-40"/);
    // Visible blocks are not dimmed.
    expect(html).toMatch(/<p data-block-id="b\d+" class="text-lg[^"]*">visible/);
  });

  it('only treat a literal true as hidden', () => {
    const html = render([b('p', 'stays', { properties: { hidden: 'true' } })]);
    expect(html).toContain('stays');
  });
});

describe('YouTube widgets', () => {
  it('render a click-to-load embed for a valid id', () => {
    const html = render([youtube({ kind: 'youtube', video_id: 'dQw4w9WgXcQ', title: 'A <talk>' })]);
    expect(html).toContain('https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg');
    expect(html).toContain('aria-label="Play video: A &lt;talk&gt;"');
    expect(html).not.toContain('<iframe');
  });

  it.each([
    ['wrong kind', { kind: 'vimeo', video_id: 'dQw4w9WgXcQ' }],
    ['no kind', { video_id: 'dQw4w9WgXcQ' }],
    ['short id', { kind: 'youtube', video_id: 'dQw4w9WgXc' }],
    ['long id', { kind: 'youtube', video_id: 'dQw4w9WgXcQQ' }],
    ['bad chars', { kind: 'youtube', video_id: 'dQw4w9WgX"Q' }],
    ['path injection', { kind: 'youtube', video_id: '../../x?a=1' }],
    ['non-string id', { kind: 'youtube', video_id: 12345678901 }],
    ['title too long', { kind: 'youtube', video_id: 'dQw4w9WgXcQ', title: 'x'.repeat(201) }],
    ['non-string title', { kind: 'youtube', video_id: 'dQw4w9WgXcQ', title: 5 }],
  ])('render nothing for %s', (_name, properties) => {
    const html = render([b('p', 'before'), youtube(properties)]);
    expect(html).not.toContain('ytimg');
    expect(html).not.toContain('Placeholder');
    expect(html.match(/block-content/g)).toHaveLength(2);
    expect(html).toMatch(/<div class="block-content"><\/div>/);
  });

  it('validation helpers', () => {
    expect(isValidYouTubeId('a-b_c123456')).toBe(true);
    expect(isValidYouTubeId('a-b_c12345')).toBe(false);
    expect(youTubeWidgetOf(b('p', '', { properties: { kind: 'youtube', video_id: 'dQw4w9WgXcQ' } }))).toBeNull();
    expect(youTubeWidgetOf(youtube({ kind: 'youtube', video_id: 'dQw4w9WgXcQ' }))).toEqual({ videoId: 'dQw4w9WgXcQ' });
  });
});

describe('resolveImageSrc', () => {
  const image = () => b('image', '', { src: 'assets/abc.webp', alt: 'pic' });

  it('uses the resolved URL (e.g. a signed URL)', () => {
    const seen: string[] = [];
    const html = render([image()], {
      resolveImageSrc: (src) => {
        seen.push(src);
        return `https://storage.example.com/signed/${src}?token=t`;
      },
    });
    expect(seen).toEqual(['assets/abc.webp']);
    expect(html).toContain('src="https://storage.example.com/signed/assets/abc.webp?token=t"');
  });

  it('still rejects unsafe resolved URLs and keeps the caption', () => {
    const html = render([image(), b('caption', 'cap')], { resolveImageSrc: () => 'javascript:alert(1)' });
    expect(html).not.toContain('<img');
    expect(html).not.toContain('javascript:');
    expect(html).toContain('cap');
  });

  it('drops the image when the resolver has no URL', () => {
    const html = render([image()], { resolveImageSrc: () => undefined });
    expect(html).not.toContain('<img');
  });

  it('keeps relative paths as is without a resolver', () => {
    expect(render([image()])).toContain('src="assets/abc.webp"');
  });

  it('assetBaseResolver resolves against the base and blocks traversal', () => {
    const resolve = assetBaseResolver('/local-assets');
    expect(resolve('assets/abc.webp')).toBe('/local-assets/assets/abc.webp');
    expect(resolve('../secret.webp')).toBeNull();
    expect(render([image()], { resolveImageSrc: resolve })).toContain('src="/local-assets/assets/abc.webp"');
  });
});

describe('relativeAssetResolver', () => {
  const base = 'https://x.supabase.co/storage/v1/object/public/published/b1/p1/';
  const resolve = relativeAssetResolver(base);

  it('resolves manifest-relative paths under the base', () => {
    expect(resolve('assets/a.webp')).toBe(`${base}assets/a.webp`);
    expect(resolve('./assets/a.webp')).toBe(`${base}assets/a.webp`);
  });

  it.each([
    'https://evil.example/a.webp',
    'http://127.0.0.1/a.webp',
    '//evil.example/a.webp',
    '/assets/a.webp',
    '../other/assets/a.webp',
    'assets/../../x.webp',
    'assets/%2e%2e/x.webp',
    'javascript:alert(1)',
    'data:image/png;base64,AAAA',
    'assets\\a.webp',
    '',
  ])('drops %s', (src) => {
    expect(resolve(src)).toBeNull();
  });

  it('drops everything when the base is not an absolute http(s) URL', () => {
    expect(relativeAssetResolver('/local')('assets/a.webp')).toBeNull();
    expect(relativeAssetResolver('javascript:x')('assets/a.webp')).toBeNull();
  });
});

describe('youTubeEmbedUrl', () => {
  it('uses the privacy-enhanced youtube-nocookie host', () => {
    expect(youTubeEmbedUrl('dQw4w9WgXcQ')).toBe('https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?autoplay=1&rel=0');
  });
});
