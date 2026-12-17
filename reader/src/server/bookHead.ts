/**
 * Head tags of a published book page (phase-3 CONTRACTS section 7). Pure, so
 * the exact tags are unit-tested; `pages/b/[slug]` and Layout.astro render them.
 */
import type { CodexMeta } from '../types/codex';

export interface BookHeadInput {
  meta: CodexMeta;
  /** Absolute canonical URL of the page, e.g. https://reader.example/b/my-book/ */
  pageUrl: string;
  /** Absolute public cover.webp URL, when the publication has a cover. */
  coverUrl?: string | null;
  /** Absolute or root-relative URL of the per-book web app manifest. */
  manifestUrl: string;
}

export interface BookHead {
  title: string;
  description?: string;
  keywords?: string[];
  canonical: string;
  manifest: string;
  /** `<meta property=...>` pairs, in render order. */
  og: Array<{ property: string; content: string }>;
}

const MAX_DESCRIPTION = 300;

function clean(value: unknown, max: number): string | undefined {
  if (typeof value !== 'string') return undefined;
  const text = value.replace(/\s+/g, ' ').trim();
  if (!text) return undefined;
  return text.length > max ? `${text.slice(0, max - 1).trimEnd()}…` : text;
}

export function buildBookHead({ meta, pageUrl, coverUrl, manifestUrl }: BookHeadInput): BookHead {
  const title = clean(meta.seo?.title, 200) ?? clean(meta.title, 200) ?? 'Untitled book';
  const description = clean(meta.seo?.description, MAX_DESCRIPTION) ?? clean(meta.description, MAX_DESCRIPTION);
  const keywords = Array.isArray(meta.seo?.keywords)
    ? meta.seo.keywords.filter((k): k is string => typeof k === 'string' && k.trim() !== '').slice(0, 20)
    : undefined;

  const og: BookHead['og'] = [
    { property: 'og:type', content: 'book' },
    { property: 'og:title', content: title },
  ];
  if (description) og.push({ property: 'og:description', content: description });
  og.push({ property: 'og:url', content: pageUrl });
  if (coverUrl) og.push({ property: 'og:image', content: coverUrl });

  return {
    title,
    description,
    keywords: keywords && keywords.length > 0 ? keywords : undefined,
    canonical: pageUrl,
    manifest: manifestUrl,
    og,
  };
}
