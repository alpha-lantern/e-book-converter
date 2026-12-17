import React, { useMemo, useEffect } from 'react';
import { useStore } from '@nanostores/react';
import { CodexBlocks, assetBaseResolver, relativeAssetResolver, splitIntoSections } from '@codex/ui';
import { $currentPage } from '../stores/codexStore';
import type { CodexBlock, CodexChapter } from '../types/codex';

interface ReadingViewProps {
  blocks: CodexBlock[];
  chapters: CodexChapter[];
  /**
   * Base URL that manifest-relative image paths ("assets/x.webp") resolve against,
   * i.e. the directory that contains the manifest. Omit for manifests whose image
   * URLs are already absolute (e.g. manifests stored by the parser pipeline).
   */
  assetBaseUrl?: string;
  /** Published books: only manifest-relative srcs, always under `assetBaseUrl` (see relativeAssetResolver). */
  relativeAssetsOnly?: boolean;
}

/**
 * ReadingView Component
 * Implements "Logical Sectioning" by grouping blocks into unified chapters.
 * This prevents headers from being separated from their content across PDF pages.
 * Block rendering itself lives in @codex/ui (shared with the editor).
 */
export const ReadingView: React.FC<ReadingViewProps> = ({ blocks, chapters, assetBaseUrl, relativeAssetsOnly }) => {
  const currentPage = useStore($currentPage);

  // 1. Group blocks into logical sections based on the Table of Contents
  const sections = useMemo(() => splitIntoSections(blocks, chapters), [blocks, chapters]);
  const resolveImageSrc = useMemo(
    () => (relativeAssetsOnly ? relativeAssetResolver(assetBaseUrl ?? '') : assetBaseResolver(assetBaseUrl)),
    [assetBaseUrl, relativeAssetsOnly],
  );

  // Ensure we don't overflow
  const activeIndex = Math.max(0, Math.min(currentPage - 1, sections.length - 1));
  const activeBlocks = sections[activeIndex] || [];

  // Scroll to top on section change
  useEffect(() => {
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }, [currentPage]);

  return (
    <div className="codex-reading-view min-h-[70vh] animate-in fade-in slide-in-from-bottom-4 duration-500">
      <CodexBlocks className="space-y-10" blocks={activeBlocks} resolveImageSrc={resolveImageSrc} />

      {activeBlocks.length === 0 && (
        <div className="py-20 text-center text-gray-500">
          No content found for this section.
        </div>
      )}
    </div>
  );
};

export default ReadingView;
