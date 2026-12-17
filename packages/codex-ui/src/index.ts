/**
 * @codex/ui: React rendering of Codex manifests, shared by the public reader
 * (reader/) and the editor (editor/). Source-only ESM TypeScript: consumers
 * compile it with their own Vite/Astro and must add this package's sources to
 * their Tailwind `@source` (docs/phase-2/CONTRACTS.md, section 1).
 */
export * from './blocks/CodexBlocks';
export { YouTubeEmbed, isValidYouTubeId, youTubeEmbedUrl, youTubeWidgetOf } from './widgets/YouTubeEmbed';
export type { YouTubeWidget } from './widgets/YouTubeEmbed';
export { buildList, groupBlocks, safeImageSrc } from './layout/blockLayout';
export type { ListItemNode, ListNode, RenderUnit } from './layout/blockLayout';
export { splitIntoSections } from './layout/sections';
export { escapeHtml, renderInlineMarkdown } from './text/inlineMarkdown';
export { snakeToCamel } from './style/styleUtils';
export type * from './types';
