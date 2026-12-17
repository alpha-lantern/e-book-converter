/**
 * Per-book web app manifest served at /b/<slug>/manifest.webmanifest
 * (phase-3 CONTRACTS section 7). Pure, so the output is unit-tested.
 */
import type { CoverUrls } from './publishedBook';

export interface WebManifestIcon {
  src: string;
  sizes: string;
  type: string;
  purpose?: string;
}

export interface BookWebManifest {
  id: string;
  name: string;
  short_name: string;
  description?: string;
  start_url: string;
  scope: string;
  display: 'standalone';
  theme_color: string;
  background_color: string;
  icons: WebManifestIcon[];
}

/** Codex's default icons (reader/public/icons), used when a book has no cover. */
export const DEFAULT_ICONS: WebManifestIcon[] = [
  { src: '/icons/icon-192.png', sizes: '192x192', type: 'image/png' },
  { src: '/icons/icon-512.png', sizes: '512x512', type: 'image/png' },
];

const SHORT_NAME_MAX = 12;

/** At most 12 characters (code points): the title, else its first words, else a cut with "…". */
export function shortName(title: string): string {
  const text = title.replace(/\s+/g, ' ').trim() || 'Codex';
  const chars = Array.from(text);
  if (chars.length <= SHORT_NAME_MAX) return text;
  let words = '';
  for (const word of text.split(' ')) {
    const next = words ? `${words} ${word}` : word;
    if (Array.from(next).length > SHORT_NAME_MAX) break;
    words = next;
  }
  if (words) return words;
  return `${chars.slice(0, SHORT_NAME_MAX - 1).join('')}…`;
}

export function bookScope(slug: string): string {
  return `/b/${slug}/`;
}

export function buildWebManifest(input: {
  slug: string;
  title: string;
  description?: string | null;
  cover: CoverUrls | null;
}): BookWebManifest {
  const scope = bookScope(input.slug);
  const name = input.title.replace(/\s+/g, ' ').trim().slice(0, 200) || 'Codex book';
  const description = input.description?.replace(/\s+/g, ' ').trim().slice(0, 300);
  const icons: WebManifestIcon[] = input.cover
    ? [
        { src: input.cover.png192, sizes: '192x192', type: 'image/png' },
        { src: input.cover.png512, sizes: '512x512', type: 'image/png' },
      ]
    : DEFAULT_ICONS;
  return {
    id: scope,
    name,
    short_name: shortName(name),
    ...(description ? { description } : {}),
    start_url: scope,
    scope,
    display: 'standalone',
    theme_color: '#ffffff',
    background_color: '#ffffff',
    icons,
  };
}
