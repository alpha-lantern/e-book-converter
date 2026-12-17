import { useMemo } from 'react';
import type { CodexBlock } from '../types';
import { renderInlineMarkdown } from '../text/inlineMarkdown';
import { groupBlocks, safeImageSrc } from '../layout/blockLayout';
import type { ListNode, RenderUnit } from '../layout/blockLayout';
import { YouTubeEmbed, youTubeWidgetOf } from '../widgets/YouTubeEmbed';

/**
 * Maps a manifest image `src` (e.g. `assets/x.webp`) to the URL to load, or
 * undefined/null when it cannot be shown. The reader resolves against its
 * asset base URL; the editor returns signed storage URLs. Whatever it returns
 * is still checked with `safeImageSrc` before it reaches an <img>.
 */
export type ResolveImageSrc = (src: string) => string | null | undefined;

export interface BlockRenderOptions {
  /** See ResolveImageSrc. Default: the manifest `src` as is (relative paths stay relative). */
  resolveImageSrc?: ResolveImageSrc;
  /**
   * Render blocks with `properties.hidden: true` dimmed (editor) instead of
   * skipping them (reader, the default).
   */
  showHidden?: boolean;
}

export interface CodexBlocksProps extends BlockRenderOptions {
  blocks: CodexBlock[];
  /** Class of the element wrapping all blocks. */
  className?: string;
}

/** Image resolver for manifests whose relative paths resolve against `assetBase`. */
export function assetBaseResolver(assetBase?: string): ResolveImageSrc {
  return (src) => safeImageSrc(src, assetBase);
}

/**
 * Strict resolver for published books: only manifest-relative paths
 * ("assets/x.webp", "./assets/x.webp") are shown, always under `assetBase`.
 * Absolute URLs, root-relative paths, protocol-relative URLs and `..`
 * segments are dropped, so a manifest can never point an image outside the
 * publication's folder. `assetBase` must be an absolute https (or loopback
 * http) URL; anything else yields a resolver that drops every image.
 */
export function relativeAssetResolver(assetBase: string): ResolveImageSrc {
  const base = safeImageSrc(assetBase);
  if (!base || !/^https?:\/\//.test(base)) return () => null;
  return (src) => {
    if (typeof src !== 'string') return null;
    const value = src.trim();
    // Reject anything with a scheme, and root- or protocol-relative paths.
    if (/^[A-Za-z][A-Za-z0-9+.-]*:/.test(value) || value.startsWith('/')) return null;
    const resolved = safeImageSrc(value, base);
    return resolved && resolved.startsWith(base.replace(/\/+$/, '') + '/') ? resolved : null;
  };
}

export function isHiddenBlock(block: CodexBlock): boolean {
  const props = block.properties;
  return Boolean(props && typeof props === 'object' && props.hidden === true);
}

const HIDDEN_CLASS = 'opacity-40';

/** Props every block's outermost element gets: its id (for editors) and the hidden marker. */
function blockAttrs(block: CodexBlock, showHidden: boolean | undefined) {
  const attrs: { 'data-block-id'?: string; 'data-hidden'?: 'true' } = {};
  if (block.id) attrs['data-block-id'] = String(block.id);
  if (showHidden && isHiddenBlock(block)) attrs['data-hidden'] = 'true';
  return attrs;
}

function cx(...classes: Array<string | false | undefined>): string {
  return classes.filter(Boolean).join(' ');
}

function dimmed(block: CodexBlock, showHidden: boolean | undefined): string | false {
  return Boolean(showHidden) && isHiddenBlock(block) && HIDDEN_CLASS;
}

// Block content is untrusted PDF text: renderInlineMarkdown escapes it before
// adding emphasis tags, so it is safe for dangerouslySetInnerHTML.
const inlineHtml = (text: string | null | undefined) => ({ __html: renderInlineMarkdown(text) });

const HEADING_CLASSES: Record<string, string> = {
  h1: 'text-4xl font-bold tracking-tight text-text-main leading-tight',
  h2: 'text-2xl font-bold tracking-tight text-text-main border-b border-border-main pb-2',
  h3: 'text-xl font-semibold text-text-main',
  h4: 'text-lg font-semibold text-text-main',
  h5: 'text-base font-semibold text-text-main',
  h6: 'text-base font-medium italic text-text-main',
};

const HEADING_TAGS = new Set(['h1', 'h2', 'h3', 'h4', 'h5', 'h6']);

export function ListView({
  list,
  depth = 0,
  showHidden,
}: {
  list: ListNode;
  depth?: number;
  showHidden?: boolean;
}) {
  const Tag = list.ordered ? 'ol' : 'ul';
  const marker = list.ordered ? 'list-decimal' : depth === 0 ? 'list-disc' : 'list-[circle]';
  return (
    <Tag className={`${marker} pl-6 space-y-2 text-lg leading-relaxed text-text-muted ${depth > 0 ? 'mt-2' : ''}`}>
      {list.items.map((item, i) => {
        const cls = dimmed(item.block, showHidden);
        return (
          <li
            key={item.block.id ? String(item.block.id) : i}
            {...blockAttrs(item.block, showHidden)}
            className={cls || undefined}
          >
            <span dangerouslySetInnerHTML={inlineHtml(item.block.content)} />
            {item.children.map((child, j) => (
              <ListView key={j} list={child} depth={depth + 1} showHidden={showHidden} />
            ))}
          </li>
        );
      })}
    </Tag>
  );
}

function Caption({
  block,
  as: Tag,
  showHidden,
}: {
  block: CodexBlock;
  as: 'figcaption' | 'p';
  showHidden?: boolean;
}) {
  return (
    <Tag
      {...blockAttrs(block, showHidden)}
      className={cx('codex-caption mt-3 text-center text-sm text-text-muted italic', dimmed(block, showHidden))}
      dangerouslySetInnerHTML={inlineHtml(block.content)}
    />
  );
}

/** Final image URL: the resolver's answer, re-validated. */
function imageUrl(src: unknown, resolveImageSrc: ResolveImageSrc | undefined): string | null {
  if (typeof src !== 'string') return null;
  const resolved = resolveImageSrc ? resolveImageSrc(src) : src;
  return resolved ? safeImageSrc(resolved) : null;
}

export function FigureView({
  unit,
  resolveImageSrc,
  showHidden,
}: {
  unit: Extract<RenderUnit, { kind: 'figure' }>;
} & BlockRenderOptions) {
  const src = imageUrl(unit.image.src, resolveImageSrc);
  if (!src) {
    // Unsafe or missing image URL: drop the image but keep its caption text.
    return unit.caption ? <Caption block={unit.caption} as="p" showHidden={showHidden} /> : null;
  }
  const ratio = unit.image.aspect_ratio;
  const caption = unit.caption ? <Caption block={unit.caption} as="figcaption" showHidden={showHidden} /> : null;
  // The image's id goes on the <figure>; the caption keeps its own id on <figcaption>.
  return (
    <figure {...blockAttrs(unit.image, showHidden)} className={cx('my-8', dimmed(unit.image, showHidden))}>
      {unit.captionFirst && caption}
      <img
        src={src}
        // Alt text comes from the PDF; an empty alt marks the image as decorative.
        alt={unit.image.alt ?? ''}
        loading="lazy"
        decoding="async"
        // Reserve the box before the image loads (no layout shift).
        style={ratio && ratio > 0 ? { aspectRatio: String(ratio) } : undefined}
        className="w-full h-auto object-contain rounded-2xl border border-border-main"
      />
      {!unit.captionFirst && caption}
    </figure>
  );
}

export function BlockView({ block, showHidden }: { block: CodexBlock; showHidden?: boolean }) {
  const attrs = blockAttrs(block, showHidden);
  const dim = dimmed(block, showHidden);
  if (HEADING_TAGS.has(block.type)) {
    const Tag = block.type as 'h1' | 'h2' | 'h3' | 'h4' | 'h5' | 'h6';
    return <Tag {...attrs} className={cx(HEADING_CLASSES[block.type], dim)} dangerouslySetInnerHTML={inlineHtml(block.content)} />;
  }
  if (block.type === 'p') {
    return (
      <p
        {...attrs}
        className={cx('text-lg leading-relaxed text-text-muted whitespace-pre-wrap', dim)}
        dangerouslySetInnerHTML={inlineHtml(block.content)}
      />
    );
  }
  if (block.type === 'caption') {
    return <Caption block={block} as="p" showHidden={showHidden} />;
  }
  if (block.type === 'widget') {
    const video = youTubeWidgetOf(block);
    // Only YouTube widgets exist (CONTRACTS section 2); anything else renders nothing.
    if (!video) return null;
    return (
      <div {...attrs} className={dim || undefined}>
        <YouTubeEmbed videoId={video.videoId} title={video.title} style={block.style} />
      </div>
    );
  }
  return null;
}

export function UnitView({ unit, resolveImageSrc, showHidden }: { unit: RenderUnit } & BlockRenderOptions) {
  if (unit.kind === 'list') return <ListView list={unit.list} showHidden={showHidden} />;
  if (unit.kind === 'figure') return <FigureView unit={unit} resolveImageSrc={resolveImageSrc} showHidden={showHidden} />;
  return <BlockView block={unit.block} showHidden={showHidden} />;
}

/**
 * Renders a run of manifest blocks: lists and figures are grouped (see
 * groupBlocks), hidden blocks are skipped unless `showHidden`. Has no global
 * side effects, so it can be embedded anywhere (reader page, editor canvas).
 */
export function CodexBlocks({ blocks, className, resolveImageSrc, showHidden }: CodexBlocksProps) {
  const units = useMemo(
    () => groupBlocks(showHidden ? blocks : blocks.filter((block) => !isHiddenBlock(block))),
    [blocks, showHidden],
  );
  return (
    <div className={className}>
      {units.map((unit) => (
        <div key={unit.key} className="block-content">
          <UnitView unit={unit} resolveImageSrc={resolveImageSrc} showHidden={showHidden} />
        </div>
      ))}
    </div>
  );
}

export default CodexBlocks;
