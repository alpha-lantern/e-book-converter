/**
 * Codex manifest types for the reader.
 *
 * The types (generated from the engine's Pydantic models by
 * scripts/gen_types.py) live in the shared package `@codex/ui`
 * (packages/codex-ui/src/types/). This file re-exports them so existing
 * reader imports keep working.
 */
export * from '@codex/ui/types';
