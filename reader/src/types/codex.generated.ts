// AUTO-GENERATED — do not edit; run python scripts/gen_types.py
// Source of truth: engine/codex_engine/models.py (Pydantic, serialization schema).

/** Represents a bounding box with coordinates (x0, y0, x1, y1). */
export interface CodexBBox {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

/**
 * A block of content in a codex.
 *
 * The optional fields below are only meaningful for some block types and are
 * omitted from serialized output when unset, so text-only manifests stay
 * compact and unchanged.
 */
export interface CodexBlock {
  id?: string;
  type: CodexBlockType;
  content: string;
  page?: number;
  style?: CodexStyle;
  bbox: CodexBBox;
  level?: 1 | 2 | 3 | 4 | 5 | 6 | null;
  src?: string | null;
  alt?: string | null;
  aspect_ratio?: number | null;
  properties?: Record<string, unknown> | null;
}

/** Enum for the different types of blocks in a codex. */
export const CODEX_BLOCK_TYPES = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "image", "widget"] as const;
export type CodexBlockType = (typeof CODEX_BLOCK_TYPES)[number];

/** Represents a chapter in the table of contents. */
export interface CodexChapter {
  title: string;
  page: number;
}

/** Metadata for a codex document. */
export interface CodexMeta {
  title: string;
  author: string;
  description?: string | null;
  base_size: number;
  chapters?: Array<CodexChapter>;
  seo?: CodexSEO;
}

/** Crawler-specific metadata for SEO optimization. */
export interface CodexSEO {
  title?: string | null;
  description?: string | null;
  keywords?: Array<string>;
  canonical_url?: string | null;
  og_image?: string | null;
}

/** Specialized model for CSS-like block styles to reduce memory overhead. */
export interface CodexStyle {
  font_size?: number | null;
  font_weight?: string | null;
  line_height?: number | null;
  color?: string | null;
  text_align?: string | null;
  margin_top?: number | null;
  margin_bottom?: number | null;
  font_family?: string | null;
  text_decoration?: string | null;
  font_style?: string | null;
}

/** The root container for a codex document. */
export interface CodexManifest {
  version?: string;
  meta: CodexMeta;
  blocks?: Array<CodexBlock>;
  assets?: Record<string, unknown>;
  /** Returns a cached mapping of block IDs for O(1) lookups during synthesis. */
  block_map: Record<string, CodexBlock>;
}
