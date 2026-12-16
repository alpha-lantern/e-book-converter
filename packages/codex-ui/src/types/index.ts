/**
 * Codex manifest types, shared by the reader and the editor
 * (`import type { CodexManifest } from '@codex/ui/types'`).
 *
 * The manifest shape is owned by the engine's Pydantic models
 * (engine/codex_engine/models.py). Everything here is re-exported from the
 * generated file; regenerate it with `python scripts/gen_types.py` from the
 * repo root instead of editing types by hand.
 *
 * Note: `CodexBlock.src` is deliberately just `string`. Manifests are JSON, so
 * they can never carry Astro's `ImageMetadata`; components that also accept
 * locally imported images (e.g. the reader's BookImage) declare that in their own props.
 */
export * from './codex.generated';

import type { CodexBlockType } from './codex.generated';

/** Heading levels the renderers support (h1-h6). */
export type HeadingLevel = 1 | 2 | 3 | 4 | 5 | 6;

/** Block types that render as headings. */
export type HeadingBlockType = Extract<CodexBlockType, `h${HeadingLevel}`>;
