import { describe, expect, it } from 'vitest';
import { DEFAULT_ICONS, buildWebManifest, shortName } from './webManifest';
import { PUBLIC_BASE } from './testData';

const cover = {
  webp: `${PUBLIC_BASE}cover.webp`,
  png192: `${PUBLIC_BASE}cover-192.png`,
  png512: `${PUBLIC_BASE}cover-512.png`,
};

describe('shortName', () => {
  it.each([
    ['Calm Home', 'Calm Home'],
    ['Twelve chars', 'Twelve chars'],
    ['Running a Calm Household', 'Running a'],
    ['Supercalifragilistic', 'Supercalifr…'],
    ['  ', 'Codex'],
    ['📚📚📚📚📚📚📚📚📚📚📚📚📚', '📚📚📚📚📚📚📚📚📚📚📚…'],
  ])('%s -> %s', (title, expected) => {
    const result = shortName(title);
    expect(result).toBe(expected);
    expect(Array.from(result).length).toBeLessThanOrEqual(12);
  });
});

describe('buildWebManifest', () => {
  it('scopes the app to the book and uses the cover icons', () => {
    const m = buildWebManifest({ slug: 'a-calm-book', title: 'Running a Calm Household', description: 'About calm.', cover });
    expect(m).toEqual({
      id: '/b/a-calm-book/',
      name: 'Running a Calm Household',
      short_name: 'Running a',
      description: 'About calm.',
      start_url: '/b/a-calm-book/',
      scope: '/b/a-calm-book/',
      display: 'standalone',
      theme_color: '#ffffff',
      background_color: '#ffffff',
      icons: [
        { src: cover.png192, sizes: '192x192', type: 'image/png' },
        { src: cover.png512, sizes: '512x512', type: 'image/png' },
      ],
    });
  });

  it('uses the default Codex icons without a cover and omits an empty description', () => {
    const m = buildWebManifest({ slug: 'x', title: 'X', description: '  ', cover: null });
    expect(m.icons).toEqual(DEFAULT_ICONS);
    expect(m).not.toHaveProperty('description');
  });

  it('serializes to JSON a browser accepts', () => {
    const json = JSON.parse(JSON.stringify(buildWebManifest({ slug: 'x', title: 'X', cover: null })));
    expect(json.start_url.startsWith(json.scope)).toBe(true);
  });
});
