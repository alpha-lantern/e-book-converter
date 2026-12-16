/**
 * PLACEHOLDER for the editing canvas (owned by agent D). Renders the manifest
 * read-only with @codex/ui. The editor shell (screens/Editor.tsx) mounts it
 * with CanvasProps; D replaces the body and may extend the props.
 */
import { useEffect, useMemo, useState } from 'react';
import { CodexBlocks } from '@codex/ui';
import type { CodexBackend, LoadedManifest, SaveResult } from '../data/backend';
import type { CodexManifest } from '@codex/ui/types';
import type { SaveState } from '../editor/saveState';

export interface CanvasProps {
  backend: CodexBackend;
  bookId: string;
  /** Manifest with a stable id on every block (ensureBlockIds already applied). */
  loaded: LoadedManifest;
  /** Preview: render as the reader would (hidden blocks skipped, no editing UI). */
  preview: boolean;
  /** Report the save indicator state shown in the top bar. */
  onSaveState(state: SaveState): void;
  /** Call after a successful save so the shell keeps the new revision. */
  onSaved(result: SaveResult, manifest: CodexManifest): void;
}

export function Canvas({ backend, bookId, loaded, preview }: CanvasProps) {
  const blocks = useMemo(() => loaded.manifest.blocks ?? [], [loaded]);
  const [imageUrls, setImageUrls] = useState<Record<string, string>>({});

  useEffect(() => {
    const srcs = blocks.filter((b) => b.type === 'image' && b.src).map((b) => b.src as string);
    if (srcs.length === 0) return;
    let active = true;
    backend
      .resolveImageUrls(bookId, loaded.assetPrefix, srcs)
      .then((urls) => active && setImageUrls(urls))
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [backend, bookId, loaded.assetPrefix, blocks]);

  return (
    <article aria-label="Book content" className="mx-auto max-w-[70ch] space-y-4 px-4 py-8 text-text-main">
      <CodexBlocks blocks={blocks} showHidden={!preview} resolveImageSrc={(src) => imageUrls[src] ?? null} />
    </article>
  );
}
