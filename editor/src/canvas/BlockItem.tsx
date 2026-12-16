import { memo, useId } from 'react';
import { useSortable } from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import { safeImageSrc, youTubeWidgetOf } from '@codex/ui';
import type { CodexBlock } from '@codex/ui/types';
import { MAX_ALT } from '../data/manifestRules';
import { cx } from '../shared/ui';
import { blockLabel, isHidden, isTextBlock } from './model';
import { TextEditable, type TextEditableProps } from './TextEditable';

/** Mirrors the reader's typography (@codex/ui CodexBlocks) so editing looks like reading. */
const TEXT_CLASSES: Record<string, string> = {
  h1: 'text-4xl font-bold tracking-tight text-text-main leading-tight',
  h2: 'text-2xl font-bold tracking-tight text-text-main border-b border-border-main pb-2',
  h3: 'text-xl font-semibold text-text-main',
  h4: 'text-lg font-semibold text-text-main',
  h5: 'text-base font-semibold text-text-main',
  h6: 'text-base font-medium italic text-text-main',
  p: 'text-lg leading-relaxed text-text-muted',
  li: 'text-lg leading-relaxed text-text-muted',
  caption: 'text-center text-sm text-text-muted italic',
};

export interface BlockActions extends Pick<TextEditableProps, 'onText' | 'onKeyDown' | 'onPaste' | 'onBreak'> {
  registerWrapper(id: string, el: HTMLElement | null): void;
  registerEditable(id: string, el: HTMLElement | null): void;
  setActive(id: string): void;
  wrapperKeyDown(e: React.KeyboardEvent<HTMLElement>, id: string): void;
  setAlt(id: string, alt: string): void;
  editVideo(id: string, opener: HTMLElement): void;
  openInsertMenu(index: number, anchor: HTMLElement): void;
}

export interface BlockItemProps {
  block: CodexBlock;
  index: number;
  total: number;
  active: boolean;
  /** "1." / "•" for list items. */
  marker: string | null;
  imageUrl: string | null;
  instructionsId: string;
  actions: BlockActions;
}

export const BlockItem = memo(function BlockItem({ block, index, total, active, marker, imageUrl, instructionsId, actions }: BlockItemProps) {
  const id = block.id as string;
  // No activator node: dnd-kit's keyboard sensor only starts from the activator when one is set, and
  // keyboard moves start on the focusable block itself. The pointer listener goes on the grip only.
  const { setNodeRef, listeners, transform, transition, isDragging } = useSortable({ id });
  const label = blockLabel(block);
  const hidden = isHidden(block);
  const altId = useId();

  const onPointerDown = listeners?.onPointerDown as React.PointerEventHandler<HTMLElement> | undefined;
  const onDndKeyDown = listeners?.onKeyDown as React.KeyboardEventHandler<HTMLElement> | undefined;

  let body: React.ReactNode;
  if (isTextBlock(block)) {
    const depth = block.type === 'li' ? (block.list?.depth ?? 0) : 0;
    body = (
      <div className={cx('relative', block.type === 'li' && 'pl-7')} style={depth ? { marginLeft: `${depth * 1.5}rem` } : undefined}>
        {marker && (
          <span aria-hidden="true" className="absolute left-0 w-5 text-right text-lg leading-relaxed text-text-muted">
            {marker}
          </span>
        )}
        <TextEditable
          id={id}
          content={block.content}
          label={`${label} text`}
          placeholder={block.type.startsWith('h') ? 'Heading' : 'Type text, or “/” for options'}
          className={TEXT_CLASSES[block.type] ?? TEXT_CLASSES.p}
          register={actions.registerEditable}
          onText={actions.onText}
          onKeyDown={actions.onKeyDown}
          onPaste={actions.onPaste}
          onBreak={actions.onBreak}
        />
      </div>
    );
  } else if (block.type === 'image') {
    const src = imageUrl ? safeImageSrc(imageUrl) : null;
    const alt = block.alt ?? '';
    body = (
      <figure className="m-0">
        {src ? (
          <img
            src={src}
            alt={alt}
            style={block.aspect_ratio && block.aspect_ratio > 0 ? { aspectRatio: String(block.aspect_ratio) } : undefined}
            className="h-auto w-full rounded-2xl border border-border-main object-contain"
          />
        ) : (
          <div className="flex aspect-[3/2] w-full items-center justify-center rounded-2xl border border-dashed border-slate-400 bg-slate-50 text-sm text-slate-600">
            Image preview not available
          </div>
        )}
        <div className="mt-2 rounded-lg border border-slate-200 bg-white p-3">
          <div className="flex flex-wrap items-center gap-2">
            <label htmlFor={altId} className="text-sm font-semibold text-slate-900">
              Alt text
            </label>
            {!alt.trim() && <span className="rounded-full bg-amber-100 px-2 py-0.5 text-xs font-bold text-amber-900">Missing alt text</span>}
          </div>
          <input
            id={altId}
            value={alt}
            maxLength={MAX_ALT}
            placeholder="Describe the image for people who can’t see it"
            onChange={(e) => actions.setAlt(id, e.target.value)}
            className="mt-1 block w-full rounded-md border border-slate-400 bg-white px-3 py-2 text-base text-slate-900"
          />
        </div>
      </figure>
    );
  } else if (block.type === 'widget') {
    const video = youTubeWidgetOf(block);
    body = (
      <div className="flex flex-wrap items-center gap-4 rounded-xl border-2 border-dashed border-purple-200 bg-purple-50 p-4">
        <div aria-hidden="true" className="grid aspect-video w-28 place-items-center rounded-md bg-slate-700 text-white">
          ▶
        </div>
        <div className="min-w-0 flex-1">
          <p className="font-semibold text-slate-900">{video ? (video.title ?? 'YouTube video') : 'Unsupported widget'}</p>
          {video && <p className="break-all text-sm text-slate-700">youtube.com/watch?v={video.videoId}</p>}
          <p className="text-sm text-slate-600">The player loads in the reader and in Preview, not while editing.</p>
          <button
            type="button"
            className="mt-2 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm font-semibold text-slate-900 hover:bg-slate-100"
            onClick={(e) => actions.editVideo(id, e.currentTarget)}
          >
            Change video
          </button>
        </div>
      </div>
    );
  } else {
    body = <p className="text-sm text-slate-600">This block type cannot be edited here.</p>;
  }

  return (
    <div
      ref={(el) => {
        setNodeRef(el);
        actions.registerWrapper(id, el);
      }}
      data-block-id={id}
      data-hidden={hidden ? 'true' : undefined}
      tabIndex={active ? 0 : -1}
      role="group"
      aria-roledescription="block"
      aria-label={`${label}${hidden ? ', hidden from readers' : ''}, ${index + 1} of ${total}`}
      aria-describedby={instructionsId}
      onFocus={() => actions.setActive(id)}
      onKeyDown={(e) => {
        if (e.target !== e.currentTarget) return;
        actions.wrapperKeyDown(e, id);
        if (!e.defaultPrevented) onDndKeyDown?.(e);
      }}
      style={{ transform: CSS.Translate.toString(transform), transition }}
      className={cx(
        'codex-block group relative rounded-lg outline-offset-4',
        active && 'ring-2 ring-indigo-200',
        hidden && 'codex-hidden',
        isDragging && 'z-10 opacity-60 shadow-lg',
      )}
    >
      <button
        type="button"
        tabIndex={-1}
        aria-hidden="true"
        title="Drag to reorder"
        onPointerDown={onPointerDown}
        className="absolute -left-11 -top-1.5 grid h-10 w-10 cursor-grab touch-none place-items-center rounded text-slate-500 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 hover:bg-slate-100 [@media(hover:none)]:opacity-60"
      >
        <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="3.2" strokeLinecap="round">
          <path d="M9 6h.01M15 6h.01M9 12h.01M15 12h.01M9 18h.01M15 18h.01" />
        </svg>
      </button>
      {hidden && (
        <span className="absolute -top-5 right-0 text-xs font-bold uppercase tracking-wide text-slate-600">Hidden from readers</span>
      )}
      {body}
      <button
        type="button"
        tabIndex={-1}
        aria-label="Insert block below"
        title="Insert block below"
        onClick={(e) => actions.openInsertMenu(index + 1, e.currentTarget)}
        className="absolute -bottom-6 left-1/2 z-10 grid h-7 w-7 -translate-x-1/2 place-items-center rounded-full border border-slate-300 bg-white text-indigo-700 opacity-0 group-hover:opacity-100 [@media(hover:none)]:opacity-60"
      >
        +
      </button>
    </div>
  );
});
