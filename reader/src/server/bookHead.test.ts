import { describe, expect, it } from 'vitest';
import { buildBookHead } from './bookHead';
import { manifest } from './testData';

const pageUrl = 'https://read.example/b/a-calm-book/';
const coverUrl = 'https://proj.supabase.co/storage/v1/object/public/published/b/p/cover.webp';
const head = (meta: Parameters<typeof manifest>[0], cover: string | null = coverUrl) =>
  buildBookHead({ meta: manifest(meta).meta, pageUrl, coverUrl: cover, manifestUrl: '/b/a-calm-book/manifest.webmanifest' });

describe('buildBookHead', () => {
  it('prefers the SEO title and description', () => {
    const h = head({ description: 'plain', seo: { title: 'SEO Title', description: 'SEO description' } });
    expect(h.title).toBe('SEO Title');
    expect(h.description).toBe('SEO description');
    expect(h.og).toContainEqual({ property: 'og:title', content: 'SEO Title' });
    expect(h.og).toContainEqual({ property: 'og:description', content: 'SEO description' });
  });

  it('falls back to the title and description', () => {
    const h = head({ description: 'A  quiet\nbook.', seo: { title: '  ', description: null } });
    expect(h.title).toBe('A Calm Book');
    expect(h.description).toBe('A quiet book.');
  });

  it('sets og:type book, og:url, canonical and the manifest link', () => {
    const h = head({});
    expect(h.og[0]).toEqual({ property: 'og:type', content: 'book' });
    expect(h.og).toContainEqual({ property: 'og:url', content: pageUrl });
    expect(h.canonical).toBe(pageUrl);
    expect(h.manifest).toBe('/b/a-calm-book/manifest.webmanifest');
  });

  it('sets og:image to the absolute cover only when there is one', () => {
    expect(head({}).og).toContainEqual({ property: 'og:image', content: coverUrl });
    expect(head({}, null).og.find((t) => t.property === 'og:image')).toBeUndefined();
  });

  it('omits empty descriptions and keywords, trims long descriptions', () => {
    const h = head({ description: null, seo: { keywords: ['', ' '] } });
    expect(h.description).toBeUndefined();
    expect(h.keywords).toBeUndefined();
    expect(h.og.find((t) => t.property === 'og:description')).toBeUndefined();
    const long = head({ description: 'x'.repeat(1000) });
    expect(long.description).toHaveLength(300);
    expect(long.description?.endsWith('…')).toBe(true);
  });

  it('passes SEO keywords through', () => {
    expect(head({ seo: { keywords: ['home', 'calm'] } }).keywords).toEqual(['home', 'calm']);
  });
});
