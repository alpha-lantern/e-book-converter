import React from 'react';
import { useStore } from '@nanostores/react';
import type { CodexManifest } from '../types/codex';
import { $currentPage } from '../stores/codexStore';
import { SidebarToggle } from './SidebarToggle';
import { Sidebar } from './Sidebar';
import { NavigationControls } from './NavigationControls';
import ReadingView from './ReadingView';

interface DynamicReaderProps {
  /** The manifest to render, validated server-side (index.astro, /b/[slug]). */
  initialManifest: CodexManifest;
  /**
   * Directory that manifest-relative image paths resolve against (see
   * ReadingView). For published books: the publication's public folder.
   */
  assetBaseUrl?: string;
  /**
   * Published books: show only manifest-relative images under `assetBaseUrl`
   * (absolute, root-relative and `..` srcs are dropped).
   */
  relativeAssetsOnly?: boolean;
  /** Show a title page (cover, title, author) above the first section. */
  showTitlePage?: boolean;
  /** Absolute cover image URL for the title page. */
  coverUrl?: string;
}

function TitlePage({ title, author, coverUrl }: { title: string; author?: string; coverUrl?: string }) {
  return (
    <section className="codex-title-page flex flex-col items-center text-center gap-6 pb-12 mb-12 border-b border-border-main">
      {coverUrl && (
        <img
          src={coverUrl}
          alt={`Cover of ${title}`}
          className="max-h-[70vh] w-auto max-w-full rounded shadow-lg"
          decoding="async"
        />
      )}
      <h1 className="text-3xl sm:text-4xl font-bold tracking-tight">{title}</h1>
      {author && <p className="text-lg text-text-muted">{author}</p>}
    </section>
  );
}

/** Renders one manifest: header with navigation, sidebar, optional title page and the current section. */
export const DynamicReader: React.FC<DynamicReaderProps> = ({
  initialManifest,
  assetBaseUrl,
  relativeAssetsOnly,
  showTitlePage,
  coverUrl,
}) => {
  const currentPage = useStore($currentPage);
  const { meta, blocks = [] } = initialManifest;
  const chapters = meta.chapters || [];
  const totalPages = chapters.length || 1;
  const title = meta.title || 'Codex';
  // The title page carries the book's <h1> when shown; otherwise the header does.
  const HeaderTitle = showTitlePage ? 'span' : 'h1';

  return (
    <div>
      <header className="sticky top-0 z-30 bg-bg-main/80 backdrop-blur-md border-b border-border-main px-4 h-16 flex items-center justify-between">
        <div className="flex items-center gap-4">
          <SidebarToggle />
          <div className="flex flex-col">
            <HeaderTitle className="text-base sm:text-lg font-bold tracking-tight truncate max-w-[200px] sm:max-w-md">
              {title}
            </HeaderTitle>
            {meta.author && <span className="text-xs text-text-muted hidden sm:block">by {meta.author}</span>}
          </div>
        </div>

        <NavigationControls totalPages={totalPages} />

        <div className="w-10 sm:hidden"></div>
      </header>

      <Sidebar chapters={chapters} />

      <main className="max-w-3xl mx-auto py-12 px-6">
        {showTitlePage && currentPage <= 1 && (
          <TitlePage title={title} author={meta.author || undefined} coverUrl={coverUrl} />
        )}
        <ReadingView
          blocks={blocks}
          chapters={chapters}
          assetBaseUrl={assetBaseUrl}
          relativeAssetsOnly={relativeAssetsOnly}
        />
      </main>
    </div>
  );
};

export default DynamicReader;
