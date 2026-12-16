import { useId } from 'react';
import type { CodexBlock } from '@codex/ui/types';
import { cx } from '../shared/ui';
import { blockLabel, isHidden, isTextBlock, KIND_LABELS, KINDS, kindOf, type BlockKind } from './model';

const PATHS = {
  undo: 'M9 14 4 9l5-5M4 9h10a6 6 0 0 1 0 12h-3',
  redo: 'm15 14 5-5-5-5M20 9H10a6 6 0 0 0 0 12h3',
  search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14ZM21 21l-5-5',
  up: 'm6 15 6-6 6 6',
  down: 'm6 9 6 6 6-6',
  eye: 'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12ZM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6Z',
  eyeoff: 'M3 3l18 18M10.6 10.6a2 2 0 0 0 2.8 2.8M9.9 5.1A10 10 0 0 1 12 5c6.5 0 10 7 10 7a17 17 0 0 1-3.1 3.9M6.6 6.6C3.8 8.4 2 12 2 12s3.5 7 10 7a9.7 9.7 0 0 0 5.4-1.6',
  plus: 'M12 5v14M5 12h14',
  trash: 'M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14',
  link: 'M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1',
  merge: 'M7 4v5l5 5 5-5V4M12 14v6',
  indent: 'M3 6h18M11 12h10M11 18h10M3 10l4 3-4 3',
  outdent: 'M3 6h18M11 12h10M11 18h10M7 10l-4 3 4 3',
};

function Icon({ name }: { name: keyof typeof PATHS }) {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d={PATHS[name]} />
    </svg>
  );
}

const tool =
  'inline-flex min-h-10 min-w-10 items-center justify-center gap-1.5 rounded-md border border-transparent px-2 text-sm font-semibold text-slate-800 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-50 aria-pressed:border-indigo-300 aria-pressed:bg-indigo-50';

export const MOD = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || '') ? '⌘' : 'Ctrl+';

export interface ToolbarProps {
  canUndo: boolean;
  canRedo: boolean;
  onUndo(): void;
  onRedo(): void;
  findOpen: boolean;
  findBarId: string;
  onToggleFind(): void;
  active: CodexBlock | null;
  activeIndex: number;
  total: number;
  prevIsText: boolean;
  onKind(kind: BlockKind): void;
  onMark(mark: 'bold' | 'italic'): void;
  onLink(): void;
  onDepth(delta: number): void;
  onMove(delta: number): void;
  onToggleHidden(): void;
  onInsert(anchor: HTMLElement): void;
  onMerge(): void;
  onDelete(): void;
}

/** Sticky block tools. Buttons keep the text selection (no focus steal on mouse down). */
export function Toolbar(p: ToolbarProps) {
  const typeId = useId();
  const b = p.active;
  const text = isTextBlock(b ?? undefined);
  const hidden = b ? isHidden(b) : false;
  const keep = (e: React.MouseEvent) => e.preventDefault();

  return (
    <div
      role="toolbar"
      aria-label="Block tools"
      className="sticky top-[3.25rem] z-10 flex flex-wrap items-center gap-1 border-b border-slate-200 bg-white/95 px-3 py-1.5 backdrop-blur"
    >
      <button type="button" className={tool} aria-label="Undo" title={`Undo (${MOD}Z)`} disabled={!p.canUndo} onMouseDown={keep} onClick={p.onUndo}>
        <Icon name="undo" />
      </button>
      <button type="button" className={tool} aria-label="Redo" title={`Redo (Shift+${MOD}Z)`} disabled={!p.canRedo} onMouseDown={keep} onClick={p.onRedo}>
        <Icon name="redo" />
      </button>
      <button type="button" className={tool} aria-expanded={p.findOpen} aria-controls={p.findBarId} onClick={p.onToggleFind}>
        <Icon name="search" />
        <span className="hidden sm:inline">Find &amp; replace</span>
        <span className="sr-only sm:hidden">Find and replace</span>
      </button>
      <span className="mx-1 h-6 w-px bg-slate-200" aria-hidden="true" />
      {!b ? (
        <p className="px-1 text-sm text-slate-600">
          Click text to edit. Type “/” in an empty block for options. {MOD}Z undoes.
        </p>
      ) : (
        <>
          <span className="px-1 text-sm font-bold text-slate-800">
            {blockLabel(b)} <span className="font-normal text-slate-600">({p.activeIndex + 1} of {p.total})</span>
          </span>
          {text && (
            <>
              <label htmlFor={typeId} className="sr-only">
                Block type
              </label>
              <select
                id={typeId}
                value={kindOf(b) ?? 'p'}
                onChange={(e) => p.onKind(e.target.value as BlockKind)}
                className="min-h-10 rounded-md border border-slate-300 bg-white px-2 text-sm text-slate-900"
              >
                {KINDS.map((k) => (
                  <option key={k} value={k}>
                    {KIND_LABELS[k]}
                  </option>
                ))}
              </select>
              <button type="button" className={cx(tool, 'font-bold')} aria-label="Bold" title={`Bold (${MOD}B)`} onMouseDown={keep} onClick={() => p.onMark('bold')}>
                B
              </button>
              <button type="button" className={cx(tool, 'italic')} aria-label="Italic" title={`Italic (${MOD}I)`} onMouseDown={keep} onClick={() => p.onMark('italic')}>
                I
              </button>
              <button type="button" className={tool} aria-label="Link" title={`Link (${MOD}K)`} onMouseDown={keep} onClick={p.onLink}>
                <Icon name="link" />
              </button>
              {b.type === 'li' && (
                <>
                  <button type="button" className={tool} aria-label="Outdent list item" onMouseDown={keep} onClick={() => p.onDepth(-1)}>
                    <Icon name="outdent" />
                  </button>
                  <button type="button" className={tool} aria-label="Indent list item" onMouseDown={keep} onClick={() => p.onDepth(1)}>
                    <Icon name="indent" />
                  </button>
                </>
              )}
              <button
                type="button"
                className={tool}
                aria-label="Merge with previous block"
                disabled={!p.prevIsText}
                onMouseDown={keep}
                onClick={p.onMerge}
              >
                <Icon name="merge" />
              </button>
            </>
          )}
          <button
            type="button"
            className={tool}
            aria-label="Move up"
            title="Move up (Alt+Shift+↑)"
            disabled={p.activeIndex <= 0}
            onMouseDown={keep}
            onClick={() => p.onMove(-1)}
          >
            <Icon name="up" />
          </button>
          <button
            type="button"
            className={tool}
            aria-label="Move down"
            title="Move down (Alt+Shift+↓)"
            disabled={p.activeIndex >= p.total - 1}
            onMouseDown={keep}
            onClick={() => p.onMove(1)}
          >
            <Icon name="down" />
          </button>
          <button
            type="button"
            className={tool}
            aria-label="Hide from readers"
            aria-pressed={hidden}
            onMouseDown={keep}
            onClick={p.onToggleHidden}
          >
            <Icon name={hidden ? 'eyeoff' : 'eye'} />
          </button>
          <button type="button" className={tool} aria-label="Insert block below" aria-haspopup="menu" onClick={(e) => p.onInsert(e.currentTarget)}>
            <Icon name="plus" />
          </button>
          <button type="button" className={cx(tool, 'text-red-800')} aria-label="Delete block" onMouseDown={keep} onClick={p.onDelete}>
            <Icon name="trash" />
          </button>
        </>
      )}
    </div>
  );
}
