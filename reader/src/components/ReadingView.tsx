import React, { useMemo, useEffect } from 'react';
import { useStore } from '@nanostores/react';
import { $currentPage } from '../stores/codexStore';
import type { CodexBlock, CodexChapter } from '../types/codex';
import { renderInlineMarkdown } from '../utils/inlineMarkdown';
import { groupBlocks, safeImageSrc } from '../utils/blockLayout';
import type { ListNode, RenderUnit } from '../utils/blockLayout';
import { splitIntoSections } from '../utils/sections';

interface ReadingViewProps {
  blocks: CodexBlock[];
  chapters: CodexChapter[];
  /**
   * Base URL that manifest-relative image paths ("assets/x.webp") resolve against,
   * i.e. the directory that contains the manifest. Omit for manifests whose image
   * URLs are already absolute (e.g. manifests stored by the parser pipeline).
   */
  assetBaseUrl?: string;
}

// Block content is untrusted PDF text: renderInlineMarkdown escapes it before
// adding emphasis tags, so it is safe for dangerouslySetInnerHTML.
const parseMarkdown = (text: string | null | undefined) => ({ __html: renderInlineMarkdown(text) });

const HEADING_CLASSES: Record<string, string> = {
  h1: 'text-4xl font-bold tracking-tight text-text-main leading-tight',
  h2: 'text-2xl font-bold tracking-tight text-text-main border-b border-border-main pb-2',
  h3: 'text-xl font-semibold text-text-main',
  h4: 'text-lg font-semibold text-text-main',
  h5: 'text-base font-semibold text-text-main',
  h6: 'text-base font-medium italic text-text-main',
};

const HEADING_TAGS = new Set(['h1', 'h2', 'h3', 'h4', 'h5', 'h6']);

function ListView({ list, depth = 0 }: { list: ListNode; depth?: number }) {
  const Tag = list.ordered ? 'ol' : 'ul';
  const marker = list.ordered ? 'list-decimal' : depth === 0 ? 'list-disc' : 'list-[circle]';
  return (
    <Tag className={`${marker} pl-6 space-y-2 text-lg leading-relaxed text-text-muted ${depth > 0 ? 'mt-2' : ''}`}>
      {list.items.map((item, i) => (
        <li key={item.block.id ? String(item.block.id) : i}>
          <span dangerouslySetInnerHTML={parseMarkdown(item.block.content)} />
          {item.children.map((child, j) => (
            <ListView key={j} list={child} depth={depth + 1} />
          ))}
        </li>
      ))}
    </Tag>
  );
}

function Caption({ block, as: Tag }: { block: CodexBlock; as: 'figcaption' | 'p' }) {
  return (
    <Tag
      className="codex-caption mt-3 text-center text-sm text-text-muted italic"
      dangerouslySetInnerHTML={parseMarkdown(block.content)}
    />
  );
}

function FigureView({ unit, assetBaseUrl }: { unit: Extract<RenderUnit, { kind: 'figure' }>; assetBaseUrl?: string }) {
  const src = safeImageSrc(unit.image.src, assetBaseUrl);
  if (!src) {
    // Unsafe or missing image URL: drop the image but keep its caption text.
    return unit.caption ? <Caption block={unit.caption} as="p" /> : null;
  }
  const ratio = unit.image.aspect_ratio;
  const caption = unit.caption ? <Caption block={unit.caption} as="figcaption" /> : null;
  return (
    <figure className="my-8">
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

function BlockView({ block }: { block: CodexBlock }) {
  if (HEADING_TAGS.has(block.type)) {
    const Tag = block.type as 'h1' | 'h2' | 'h3' | 'h4' | 'h5' | 'h6';
    return <Tag className={HEADING_CLASSES[block.type]} dangerouslySetInnerHTML={parseMarkdown(block.content)} />;
  }
  if (block.type === 'p') {
    return (
      <p
        className="text-lg leading-relaxed text-text-muted whitespace-pre-wrap"
        dangerouslySetInnerHTML={parseMarkdown(block.content)}
      />
    );
  }
  if (block.type === 'caption') {
    return <Caption block={block} as="p" />;
  }
  return null;
}

/**
 * ReadingView Component
 * Implements "Logical Sectioning" by grouping blocks into unified chapters.
 * This prevents headers from being separated from their content across PDF pages.
 */
export const ReadingView: React.FC<ReadingViewProps> = ({ blocks, chapters, assetBaseUrl }) => {
  const currentPage = useStore($currentPage);

  // 1. Group blocks into logical sections based on the Table of Contents
  const sections = useMemo(() => splitIntoSections(blocks, chapters), [blocks, chapters]);

  // Ensure we don't overflow
  const activeIndex = Math.max(0, Math.min(currentPage - 1, sections.length - 1));
  const activeBlocks = sections[activeIndex] || [];
  const units = useMemo(() => groupBlocks(activeBlocks), [activeBlocks]);

  // Scroll to top on section change
  useEffect(() => {
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }, [currentPage]);

  return (
    <div className="codex-reading-view min-h-[70vh] animate-in fade-in slide-in-from-bottom-4 duration-500">
      <div className="space-y-10">
        {units.map((unit) => (
          <div key={unit.key} className="block-content">
            {unit.kind === 'list' && <ListView list={unit.list} />}
            {unit.kind === 'figure' && <FigureView unit={unit} assetBaseUrl={assetBaseUrl} />}
            {unit.kind === 'block' && <BlockView block={unit.block} />}
          </div>
        ))}
      </div>

      {activeBlocks.length === 0 && (
        <div className="py-20 text-center text-gray-500">
          No content found for this section.
        </div>
      )}
    </div>
  );
};

export default ReadingView;
