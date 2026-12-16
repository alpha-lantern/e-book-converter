/**
 * The block-editing canvas (CONTRACTS section 5: owned by agent D). Renders
 * the manifest as editable blocks with reorder, inline formatting, block
 * actions, undo/redo, find & replace and debounced autosave. Preview renders
 * through @codex/ui exactly like the reader.
 */
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  closestCenter,
  DndContext,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
  type Announcements,
  type DragEndEvent,
} from '@dnd-kit/core';
import { SortableContext, sortableKeyboardCoordinates, verticalListSortingStrategy } from '@dnd-kit/sortable';
import { CodexBlocks } from '@codex/ui';
import type { CodexBlock, CodexManifest } from '@codex/ui/types';
import type { CodexBackend, LoadedManifest, SaveResult } from '../data/backend';
import { isAllowedLinkUrl, MAX_BLOCKS, MAX_WIDGET_TITLE } from '../data/manifestRules';
import type { SaveState } from '../editor/saveState';
import { btn, cx } from '../shared/ui';
import { Autosaver, type AutosaveStatus } from './autosave';
import { BlockItem, type BlockActions } from './BlockItem';
import { FindBar } from './FindBar';
import { canRedo, canUndo, commit, initHistory, redo, undo, type History } from './history';
import {
  clipboardToParagraphs,
  formatAt,
  getSelectionOffsets,
  insertRuns,
  linkAt,
  markdownSafeUrl,
  markdownToRuns,
  rangeFor,
  runsText,
  runsToMarkdown,
  setLink,
  setSelectionOffsets,
  splitRuns,
  textLength,
  toggleMark,
} from './inline';
import {
  blockLabel,
  canAddBlocks,
  findMatches,
  indexOf,
  insertAt,
  isTextBlock,
  KIND_LABELS,
  KINDS,
  mergeWithPrevious,
  moveBy,
  moveTo,
  newTextBlock,
  newYouTubeBlock,
  pasteParagraphs,
  removeBlock,
  replaceMatches,
  setAlt,
  setContent,
  setDepth,
  setHidden,
  setKind,
  setYouTube,
  splitBlock,
  type BlockKind,
} from './model';
import { FormDialog, Menu, TextField, type MenuItem } from './Popups';
import { MOD, Toolbar } from './Toolbar';
import { parseYouTube } from './youtube';
import './canvas.css';

export interface CanvasProps {
  backend: CodexBackend;
  bookId: string;
  /** Manifest with a stable id on every block (ensureBlockIds already applied). Read once, at mount. */
  loaded: LoadedManifest;
  /** Preview: render as the reader would (hidden blocks skipped, no editing UI). */
  preview: boolean;
  /** Report the save indicator state shown in the top bar. */
  onSaveState(state: SaveState): void;
  /** Call after a successful save so the shell keeps the new revision. */
  onSaved(result: SaveResult, manifest: CodexManifest): void;
  /** Reload the book from the server (after a conflict). Default: reload the page. */
  onReload?(): void;
  /** Autosave debounce (ms). */
  autosaveDelayMs?: number;
  /** Filled with a handle the shell uses before restoring a version or leaving. */
  controlRef?: { current: CanvasControl | null };
}

/** What the editor shell may ask of the canvas's autosave. */
export interface CanvasControl {
  /** Saves pending changes and waits. True when nothing is left unsaved. */
  settle(): Promise<boolean>;
  hasUnsavedChanges(): boolean;
  /** Drops pending changes and stops saving (the user chose to discard them). */
  discard(): void;
  /** The revision of the last successful save (or of the loaded version). */
  revision(): number;
}

type FocusAt = 'wrapper' | 'start' | 'end' | number | [number, number];
interface FocusRequest {
  id: string;
  at: FocusAt;
}

type DialogState =
  | { kind: 'link'; id: string; start: number; end: number; url: string; existing: boolean }
  | { kind: 'video'; mode: 'insert'; index: number; url: string; title: string }
  | { kind: 'video'; mode: 'edit'; id: string; url: string; title: string };

type MenuState = { kind: 'insert'; index: number; anchor: HTMLElement } | { kind: 'slash'; id: string; anchor: HTMLElement };

const SHORTCUTS: Array<[string, BlockKind]> = [
  ['### ', 'h3'],
  ['## ', 'h2'],
  ['# ', 'h1'],
  ['- ', 'ul'],
  ['1. ', 'ol'],
];

const LIMIT_MESSAGE = `A book can have at most ${MAX_BLOCKS.toLocaleString('en')} blocks.`;

/** Accepts URLs with or without a scheme, and bare email addresses. Returns null when not allowed. */
export function normalizeLinkInput(input: string): string | null {
  let v = input.trim();
  if (!v) return null;
  if (/^[^\s@/:]+@[^\s@/]+\.[^\s@/]+$/.test(v)) v = `mailto:${v}`;
  else if (!/^[a-z][a-z0-9+.-]*:/i.test(v) && /^[^\s/]+\.[^\s/]+/.test(v)) v = `https://${v}`;
  v = markdownSafeUrl(v);
  return isAllowedLinkUrl(v) ? v : null;
}

function toSaveState(s: AutosaveStatus): SaveState {
  switch (s.kind) {
    case 'idle':
    case 'unsaved':
    case 'saving':
      return { kind: s.kind };
    case 'saved':
      return { kind: 'saved', at: s.at };
    case 'invalid':
      return { kind: 'error', message: 'Not saved: see the message below the toolbar' };
    case 'conflict':
      return { kind: 'error', message: 'Not saved: this book changed elsewhere' };
    case 'retrying':
      return { kind: 'error', message: s.reason === 'network' ? 'Not saved: offline, retrying' : 'Not saved: retrying shortly' };
    case 'failed':
      return { kind: 'error', message: 'Not saved' };
  }
}

function listMarkers(blocks: CodexBlock[]): Map<string, string> {
  const out = new Map<string, string>();
  let counters: number[] = [];
  let listId: number | null = null;
  for (const b of blocks) {
    if (b.type !== 'li') {
      counters = [];
      listId = null;
      continue;
    }
    const id = typeof b.list?.list_id === 'number' ? b.list.list_id : -1;
    if (id !== listId) {
      counters = [];
      listId = id;
    }
    const depth = Math.max(0, Math.min(8, b.list?.depth ?? 0));
    counters.length = depth + 1;
    counters[depth] = (counters[depth] ?? 0) + 1;
    out.set(b.id as string, b.list?.ordered ? `${counters[depth]}.` : depth === 0 ? '•' : '◦');
  }
  return out;
}

export function Canvas(props: CanvasProps) {
  const { backend, bookId, preview } = props;
  const base = useRef(props.loaded).current;
  const [history, setHistory] = useState<History>(() => initHistory(base.manifest.blocks ?? []));
  const historyRef = useRef(history);
  const blocks = history.present.blocks;
  const [activeId, setActiveId] = useState<string | null>(null);
  const [status, setStatus] = useState<AutosaveStatus>({ kind: 'idle' });
  const [live, setLive] = useState('');
  const [notice, setNotice] = useState<string | null>(null);
  const [menu, setMenu] = useState<MenuState | null>(null);
  const [dialog, setDialog] = useState<DialogState | null>(null);
  const [dialogError, setDialogError] = useState<string | null>(null);
  const [find, setFind] = useState({ open: false, query: '', replacement: '', caseSensitive: false, index: 0 });
  const [imageUrls, setImageUrls] = useState<Record<string, string>>({});

  const wrappers = useRef(new Map<string, HTMLElement>());
  const editables = useRef(new Map<string, HTMLElement>());
  const pendingFocus = useRef<FocusRequest | null>(null);
  const lastSelection = useRef<{ id: string; start: number; end: number } | null>(null);
  const saver = useRef<Autosaver | null>(null);
  const revision = useRef(base.revision);
  const dragging = useRef(false);
  const propsRef = useRef(props);
  propsRef.current = props;

  const instructionsId = useId();
  const findBarId = useId();

  const current = () => historyRef.current.present.blocks;

  const announce = useCallback((text: string) => {
    // A zero-width space toggle makes repeated messages announce again.
    setLive((prev) => (prev === text ? `${text}​` : text));
  }, []);

  const apply = useCallback(
    (next: CodexBlock[], opts: { key?: string; focusId?: string | null; focus?: FocusRequest; announce?: string } = {}) => {
      const h = commit(historyRef.current, next, { key: opts.key, focusId: opts.focusId ?? opts.focus?.id ?? null });
      if (opts.focus) pendingFocus.current = opts.focus;
      if (opts.announce) announce(opts.announce);
      if (h === historyRef.current) return;
      historyRef.current = h;
      setHistory(h);
    },
    [announce],
  );

  // ---------------------------------------------------------------- autosave

  useEffect(() => {
    const s = new Autosaver(
      {
        revision: revision.current,
        delayMs: propsRef.current.autosaveDelayMs ?? 1500,
        build: (b) => ({ ...base.manifest, blocks: b }),
        save: (rev, m) => backend.saveManifest(bookId, rev, m),
        onStatus: (st) => {
          setStatus(st);
          // Directly, so the top bar sees every step (React would batch saving -> saved).
          propsRef.current.onSaveState(toSaveState(st));
        },
        onSaved: (r, m) => {
          revision.current = r.revision;
          propsRef.current.onSaved(r, m);
        },
      },
      historyRef.current.present.blocks,
    );
    saver.current = s;
    const control = propsRef.current.controlRef;
    const handle: CanvasControl = {
      settle: () => s.settle(),
      hasUnsavedChanges: () => s.hasUnsavedChanges(),
      discard: () => s.discard(),
      revision: () => s.baseRevision,
    };
    if (control) control.current = handle;
    return () => {
      saver.current = null;
      if (control && control.current === handle) control.current = null;
      // Leaving the editor: send what is pending, then stop.
      void s.flush().finally(() => s.dispose());
    };
  }, [backend, bookId, base]);

  useEffect(() => {
    saver.current?.change(blocks);
  }, [blocks]);

  useEffect(() => {
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      if (saver.current?.hasUnsavedChanges()) {
        void saver.current.flush();
        e.preventDefault();
        // Older browsers show the prompt only when returnValue is set.
        e.returnValue = '';
      }
    };
    window.addEventListener('beforeunload', onBeforeUnload);
    return () => window.removeEventListener('beforeunload', onBeforeUnload);
  }, []);

  // ------------------------------------------------------------------ images

  const srcKey = useMemo(
    () =>
      [...new Set(blocks.filter((b) => b.type === 'image' && typeof b.src === 'string').map((b) => b.src as string))]
        .sort()
        .join('\n'),
    [blocks],
  );

  useEffect(() => {
    if (!srcKey) return;
    let active = true;
    const load = () =>
      backend
        .resolveImageUrls(bookId, base.assetPrefix, srcKey.split('\n'))
        .then((urls) => active && setImageUrls(urls))
        .catch(() => undefined);
    void load();
    // Signed URLs live for an hour.
    const timer = setInterval(load, 50 * 60_000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [backend, bookId, base, srcKey]);

  // ------------------------------------------------------------------- focus

  useLayoutEffect(() => {
    const f = pendingFocus.current;
    if (!f || preview) return;
    pendingFocus.current = null;
    const ed = editables.current.get(f.id);
    const wr = wrappers.current.get(f.id);
    if (f.at === 'wrapper' || !ed) {
      wr?.focus({ preventScroll: true });
      wr?.scrollIntoView?.({ block: 'nearest' });
      return;
    }
    ed.focus({ preventScroll: true });
    const len = textLength(ed);
    if (Array.isArray(f.at)) setSelectionOffsets(ed, Math.min(f.at[0], len), Math.min(f.at[1], len));
    else setSelectionOffsets(ed, f.at === 'start' ? 0 : f.at === 'end' ? len : Math.min(f.at, len));
    ed.scrollIntoView?.({ block: 'nearest' });
  });

  useEffect(() => {
    const onSel = () => {
      const sel = document.getSelection();
      const node = sel?.anchorNode;
      const el = (node?.nodeType === Node.ELEMENT_NODE ? (node as Element) : node?.parentElement)?.closest<HTMLElement>('[data-editable-for]');
      const id = el?.dataset.editableFor;
      if (!el || !id || editables.current.get(id) !== el) return;
      const r = getSelectionOffsets(el);
      if (r) lastSelection.current = { id, ...r };
    };
    document.addEventListener('selectionchange', onSel);
    return () => document.removeEventListener('selectionchange', onSel);
  }, []);

  /** Selection in a block's text: live when it is there, else the last one seen. */
  const selectionIn = useCallback((id: string) => {
    const ed = editables.current.get(id);
    const live = ed ? getSelectionOffsets(ed) : null;
    if (live) return live;
    const last = lastSelection.current;
    return last && last.id === id ? { start: last.start, end: last.end } : null;
  }, []);

  // --------------------------------------------------------------- commands

  const doUndo = useCallback(() => {
    const { history: h, focusId } = undo(historyRef.current);
    if (h === historyRef.current) return announce('Nothing to undo');
    historyRef.current = h;
    setHistory(h);
    if (focusId && !wrappers.current.get(focusId)?.contains(document.activeElement)) pendingFocus.current = { id: focusId, at: 'end' };
    announce('Undone');
  }, [announce]);

  const doRedo = useCallback(() => {
    const { history: h, focusId } = redo(historyRef.current);
    if (h === historyRef.current) return announce('Nothing to redo');
    historyRef.current = h;
    setHistory(h);
    if (focusId && !wrappers.current.get(focusId)?.contains(document.activeElement)) pendingFocus.current = { id: focusId, at: 'end' };
    announce('Redone');
  }, [announce]);

  const move = useCallback(
    (id: string, delta: number, focus: FocusAt | null) => {
      const bs = current();
      const i = indexOf(bs, id);
      const to = i + delta;
      if (i < 0 || to < 0 || to >= bs.length) return announce(delta < 0 ? 'Already at the top' : 'Already at the bottom');
      apply(moveBy(bs, id, delta), {
        focusId: id,
        focus: focus === null ? undefined : { id, at: focus },
        announce: `Moved to position ${to + 1} of ${bs.length}`,
      });
    },
    [apply, announce],
  );

  const deleteBlock = useCallback(
    (id: string) => {
      const bs = current();
      const i = indexOf(bs, id);
      if (i < 0) return;
      const next = removeBlock(bs, id);
      const target = next[Math.min(i, next.length - 1)];
      apply(next, {
        focusId: id,
        focus: target ? { id: target.id as string, at: 'wrapper' } : undefined,
        announce: `${blockLabel(bs[i])} deleted. Press ${MOD}Z to undo.`,
      });
      setActiveId((a) => (a === id ? ((target?.id as string | undefined) ?? null) : a));
    },
    [apply],
  );

  const toggleHidden = useCallback(
    (id: string) => {
      const b = current().find((x) => x.id === id);
      if (!b) return;
      const hide = b.properties?.hidden !== true;
      apply(setHidden(current(), id, hide), { focusId: id, announce: hide ? 'Hidden from readers' : 'Shown to readers' });
    },
    [apply],
  );

  const changeKind = useCallback(
    (id: string, kind: BlockKind, focus?: FocusAt) => {
      apply(setKind(current(), id, kind), {
        focusId: id,
        focus: focus === undefined ? undefined : { id, at: focus },
        announce: `Changed to ${KIND_LABELS[kind]}`,
      });
    },
    [apply],
  );

  const insertText = useCallback(
    (index: number, kind: BlockKind) => {
      const bs = current();
      if (!canAddBlocks(bs)) return setNotice(LIMIT_MESSAGE);
      const nb = newTextBlock(bs, kind, '', index);
      apply(insertAt(bs, index, nb), { focus: { id: nb.id as string, at: 'start' }, announce: `${KIND_LABELS[kind]} inserted` });
    },
    [apply],
  );

  const mark = useCallback(
    (id: string, which: 'bold' | 'italic') => {
      const b = current().find((x) => x.id === id);
      const sel = selectionIn(id);
      if (!isTextBlock(b)) return;
      if (!sel || sel.start === sel.end) return announce('Select some text first');
      const runs = toggleMark(markdownToRuns(b.content), sel.start, sel.end, which);
      apply(setContent(current(), id, runsToMarkdown(runs)), { focus: { id, at: [sel.start, sel.end] } });
    },
    [apply, announce, selectionIn],
  );

  const openLink = useCallback(
    (id: string) => {
      const b = current().find((x) => x.id === id);
      const sel = selectionIn(id);
      if (!isTextBlock(b)) return;
      if (!sel || sel.start === sel.end) return announce(`Select some text first, then press ${MOD}K.`);
      const href = linkAt(markdownToRuns(b.content), sel.start, sel.end);
      setDialogError(null);
      setDialog({ kind: 'link', id, start: sel.start, end: sel.end, url: href ?? '', existing: href !== null });
    },
    [announce, selectionIn],
  );

  const split = useCallback(
    (id: string, el: HTMLElement) => {
      const bs = current();
      const b = bs.find((x) => x.id === id);
      if (!isTextBlock(b)) return;
      if (!canAddBlocks(bs)) return setNotice(LIMIT_MESSAGE);
      const sel = getSelectionOffsets(el) ?? { start: textLength(el), end: textLength(el) };
      let work = bs;
      if (sel.start !== sel.end) {
        work = setContent(work, id, runsToMarkdown(insertRuns(markdownToRuns(b.content), sel.start, sel.end, [])));
      }
      const r = splitBlock(work, id, sel.start);
      if (r.newId) apply(r.blocks, { focusId: id, focus: { id: r.newId, at: 'start' } });
      else apply(r.blocks, { focusId: id, focus: { id, at: 'start' }, announce: 'List ended. The block is now a paragraph.' });
    },
    [apply],
  );

  const softBreak = useCallback(
    (id: string, el: HTMLElement) => {
      const b = current().find((x) => x.id === id);
      if (!b || b.type !== 'p') return;
      const sel = getSelectionOffsets(el) ?? { start: textLength(el), end: textLength(el) };
      const runs = markdownToRuns(b.content);
      const next = insertRuns(runs, sel.start, sel.end, [{ text: '\n', ...formatAt(runs, sel.start) }]);
      apply(setContent(current(), id, runsToMarkdown(next)), { focus: { id, at: sel.start + 1 } });
    },
    [apply],
  );

  // ----------------------------------------------------------- block events

  const actions = useMemo<BlockActions>(
    () => ({
      registerWrapper: (id, el) => {
        if (el) wrappers.current.set(id, el);
        else wrappers.current.delete(id);
      },
      registerEditable: (id, el) => {
        if (el) editables.current.set(id, el);
        else if (editables.current.get(id)) editables.current.delete(id);
      },
      setActive: (id) => setActiveId(id),

      onText: (id, md, el) => {
        const bs = current();
        const b = bs.find((x) => x.id === id);
        if (!b) return;
        if (b.type === 'p') {
          const runs = markdownToRuns(md);
          const text = runsText(runs);
          for (const [prefix, kind] of SHORTCUTS) {
            if (!text.startsWith(prefix)) continue;
            const sel = getSelectionOffsets(el);
            if (!sel || sel.start !== prefix.length || sel.end !== prefix.length) break;
            const rest = runsToMarkdown(splitRuns(runs, prefix.length)[1]);
            apply(setKind(setContent(bs, id, rest), id, kind), {
              focusId: id,
              focus: { id, at: 'start' },
              announce: `Changed to ${KIND_LABELS[kind]}`,
            });
            return;
          }
        }
        apply(setContent(bs, id, md), { key: `text:${id}`, focusId: id });
      },

      onKeyDown: (e, id, el) => {
        if (e.nativeEvent.isComposing || dragging.current) return;
        const mod = e.ctrlKey || e.metaKey;
        const key = e.key;
        if (e.altKey && e.shiftKey && (key === 'ArrowUp' || key === 'ArrowDown')) return; // root handler moves the block
        if (mod && !e.altKey && !e.shiftKey && (key === 'b' || key === 'B' || key === 'i' || key === 'I')) {
          e.preventDefault();
          mark(id, key.toLowerCase() === 'b' ? 'bold' : 'italic');
          return;
        }
        if (mod && !e.altKey && (key === 'k' || key === 'K')) {
          e.preventDefault();
          openLink(id);
          return;
        }
        if (mod) return;
        const bs = current();
        const i = indexOf(bs, id);
        const len = textLength(el);
        const sel = getSelectionOffsets(el) ?? { start: len, end: len };
        const collapsed = sel.start === sel.end;

        if (key === 'Enter') {
          e.preventDefault();
          if (e.shiftKey) softBreak(id, el);
          else split(id, el);
          return;
        }
        if (key === 'Escape') {
          e.preventDefault();
          wrappers.current.get(id)?.focus();
          return;
        }
        if (key === '/' && len === 0 && !e.altKey) {
          e.preventDefault();
          setMenu({ kind: 'slash', id, anchor: el });
          return;
        }
        if (key === 'Backspace' && collapsed && sel.start === 0) {
          const prev = bs[i - 1];
          if (isTextBlock(prev)) {
            e.preventDefault();
            const r = mergeWithPrevious(bs, id);
            if (r) apply(r.blocks, { focusId: r.focusId, focus: { id: r.focusId, at: r.offset } });
          } else if (len === 0 && bs.length > 1) {
            e.preventDefault();
            const target = prev ?? bs[i + 1];
            apply(removeBlock(bs, id), { focusId: id, focus: { id: target.id as string, at: 'end' }, announce: 'Empty block removed' });
          }
          return;
        }
        if (key === 'Delete' && collapsed && sel.start === len) {
          const next = bs[i + 1];
          if (isTextBlock(next)) {
            e.preventDefault();
            const r = mergeWithPrevious(bs, next.id as string);
            if (r) apply(r.blocks, { focusId: id, focus: { id, at: r.offset } });
          }
          return;
        }
        const goPrev = (key === 'ArrowUp' || key === 'ArrowLeft') && collapsed && sel.start === 0;
        const goNext = (key === 'ArrowDown' || key === 'ArrowRight') && collapsed && sel.end === len;
        if ((goPrev || goNext) && !e.shiftKey && !e.altKey) {
          const t = bs[i + (goPrev ? -1 : 1)];
          if (!t) return;
          e.preventDefault();
          pendingFocus.current = { id: t.id as string, at: isTextBlock(t) ? (goPrev ? 'end' : 'start') : 'wrapper' };
          setActiveId(t.id as string);
        }
      },

      onPaste: (e, id, el) => {
        e.preventDefault();
        const html = e.clipboardData.getData('text/html');
        const text = e.clipboardData.getData('text/plain');
        const paras = clipboardToParagraphs(html || null, text || null);
        if (!paras.length) return;
        const bs = current();
        if (!canAddBlocks(bs, paras.length - 1)) return setNotice(LIMIT_MESSAGE);
        const len = textLength(el);
        const sel = getSelectionOffsets(el) ?? { start: len, end: len };
        const r = pasteParagraphs(bs, id, sel.start, sel.end, paras);
        apply(r.blocks, { focusId: id, focus: { id: r.focusId, at: r.offset } });
      },

      onBreak: (id, el, soft) => (soft ? softBreak(id, el) : split(id, el)),

      wrapperKeyDown: (e, id) => {
        if (dragging.current || e.altKey || e.ctrlKey || e.metaKey) return;
        const bs = current();
        const i = indexOf(bs, id);
        const b = bs[i];
        const focusWrapper = (j: number) => {
          const t = bs[j];
          if (!t) return;
          e.preventDefault();
          wrappers.current.get(t.id as string)?.focus();
          wrappers.current.get(t.id as string)?.scrollIntoView?.({ block: 'nearest' });
        };
        switch (e.key) {
          case 'Enter':
          case 'F2': {
            e.preventDefault();
            const ed = editables.current.get(id);
            if (ed) {
              ed.focus();
              setSelectionOffsets(ed, textLength(ed));
            } else {
              wrappers.current.get(id)?.querySelector<HTMLElement>('input, button:not([tabindex="-1"])')?.focus();
            }
            break;
          }
          case 'ArrowUp':
            focusWrapper(i - 1);
            break;
          case 'ArrowDown':
            focusWrapper(i + 1);
            break;
          case 'Home':
            focusWrapper(0);
            break;
          case 'End':
            focusWrapper(bs.length - 1);
            break;
          case 'Delete':
          case 'Backspace':
            e.preventDefault();
            if (b) deleteBlock(id);
            break;
        }
      },

      setAlt: (id, alt) => apply(setAlt(current(), id, alt), { key: `alt:${id}`, focusId: id }),

      editVideo: (id) => {
        const b = current().find((x) => x.id === id);
        const vid = typeof b?.properties?.video_id === 'string' ? b.properties.video_id : '';
        const title = typeof b?.properties?.title === 'string' ? b.properties.title : '';
        setDialogError(null);
        setDialog({ kind: 'video', mode: 'edit', id, url: vid ? `https://www.youtube.com/watch?v=${vid}` : '', title });
      },

      openInsertMenu: (index, anchor) => setMenu({ kind: 'insert', index, anchor }),
    }),
    [apply, deleteBlock, mark, openLink, softBreak, split],
  );

  // Undo/redo and keyboard moves anywhere in the canvas (not in the find bar or dialogs).
  const onRootKeyDown = (e: React.KeyboardEvent) => {
    const target = e.target as HTMLElement;
    if (target.closest('[data-canvas-ignore-keys]') || dragging.current) return;
    const mod = e.ctrlKey || e.metaKey;
    const key = e.key.toLowerCase();
    if (mod && !e.altKey && key === 'z') {
      e.preventDefault();
      if (e.shiftKey) doRedo();
      else doUndo();
      return;
    }
    if (mod && !e.altKey && !e.shiftKey && key === 'y') {
      e.preventDefault();
      doRedo();
      return;
    }
    if (e.altKey && e.shiftKey && !mod && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) {
      const wrapper = target.closest<HTMLElement>('[data-block-id]');
      const id = wrapper?.dataset.blockId;
      if (!id) return;
      e.preventDefault();
      const ed = editables.current.get(id);
      const sel = ed && target === ed ? getSelectionOffsets(ed) : null;
      move(id, e.key === 'ArrowUp' ? -1 : 1, sel ? [sel.start, sel.end] : target === wrapper ? 'wrapper' : null);
    }
  };

  // -------------------------------------------------------------- drag & drop

  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 5 } }),
    useSensor(KeyboardSensor, {
      coordinateGetter: sortableKeyboardCoordinates,
      keyboardCodes: { start: ['Space'], cancel: ['Escape'], end: ['Space', 'Enter'] },
    }),
  );

  // Same array while only text changes, so typing does not re-render every sortable block.
  const idsKey = useMemo(() => blocks.map((b) => b.id as string).join('\n'), [blocks]);
  const ids = useMemo(() => (idsKey ? idsKey.split('\n') : []), [idsKey]);

  const announcements = useMemo<Announcements>(() => {
    const describe = (id: string | number) => {
      const bs = current();
      const i = indexOf(bs, String(id));
      return { label: i >= 0 ? blockLabel(bs[i]) : 'Block', pos: i + 1, total: bs.length };
    };
    return {
      onDragStart: ({ active }) => {
        const d = describe(active.id);
        return `Picked up ${d.label}, position ${d.pos} of ${d.total}. Use the up and down arrow keys to move it, Space to drop, Escape to cancel.`;
      },
      onDragOver: ({ active, over }) => {
        const d = describe(active.id);
        return over ? `${d.label} is over position ${describe(over.id).pos} of ${d.total}.` : `${d.label} is not over a drop position.`;
      },
      onDragEnd: ({ active, over }) => {
        const d = describe(active.id);
        return over ? `${d.label} dropped at position ${describe(over.id).pos} of ${d.total}.` : `${d.label} dropped.`;
      },
      onDragCancel: ({ active }) => {
        const d = describe(active.id);
        return `Move cancelled. ${d.label} is back at position ${d.pos} of ${d.total}.`;
      },
    };
  }, []);

  const onDragEnd = (e: DragEndEvent) => {
    dragging.current = false;
    const bs = current();
    const id = String(e.active.id);
    const from = indexOf(bs, id);
    const to = e.over ? indexOf(bs, String(e.over.id)) : -1;
    if (from < 0 || to < 0 || from === to) {
      pendingFocus.current = { id, at: 'wrapper' };
      setActiveId(id);
      return;
    }
    apply(moveTo(bs, from, to), { focusId: id, focus: { id, at: 'wrapper' } });
    setActiveId(id);
  };

  // ------------------------------------------------------------ find/replace

  const matches = useMemo(
    () => (find.open ? findMatches(blocks, find.query, find.caseSensitive) : []),
    [blocks, find.open, find.query, find.caseSensitive],
  );
  const matchIndex = matches.length ? Math.min(find.index, matches.length - 1) : 0;
  const currentMatch = matches[matchIndex];

  useEffect(() => {
    const registry = typeof CSS !== 'undefined' ? (CSS as unknown as { highlights?: Map<string, unknown> }).highlights : undefined;
    const HighlightCtor = (globalThis as unknown as { Highlight?: new (...r: Range[]) => unknown }).Highlight;
    if (!registry || !HighlightCtor) return;
    if (!find.open || preview || !matches.length) {
      registry.delete('codex-find');
      registry.delete('codex-find-current');
      return;
    }
    const others: Range[] = [];
    let cur: Range | null = null;
    matches.forEach((m, k) => {
      const el = editables.current.get(m.id);
      if (!el) return;
      const r = rangeFor(el, m.start, m.end);
      if (k === matchIndex) cur = r;
      else others.push(r);
    });
    registry.set('codex-find', new HighlightCtor(...others));
    registry.set('codex-find-current', cur ? new HighlightCtor(cur) : new HighlightCtor());
    return () => {
      registry.delete('codex-find');
      registry.delete('codex-find-current');
    };
  }, [matches, matchIndex, find.open, preview]);

  useEffect(() => {
    if (currentMatch) wrappers.current.get(currentMatch.id)?.scrollIntoView?.({ block: 'center' });
  }, [currentMatch]);

  const replaceOne = () => {
    if (!currentMatch) return;
    apply(replaceMatches(current(), [currentMatch], find.replacement), { focusId: currentMatch.id, announce: 'Replaced 1 match' });
    const q = find.caseSensitive ? find.query : find.query.toLocaleLowerCase();
    const r = find.caseSensitive ? find.replacement : find.replacement.toLocaleLowerCase();
    if (r.includes(q)) setFind((f) => ({ ...f, index: matchIndex + 1 }));
  };

  const replaceAll = () => {
    if (!matches.length) return;
    const n = matches.length;
    apply(replaceMatches(current(), matches, find.replacement), {
      focusId: matches[0].id,
      announce: `Replaced ${n} ${n === 1 ? 'match' : 'matches'}. Press ${MOD}Z to undo.`,
    });
  };

  // ----------------------------------------------------------------- dialogs

  const closeDialog = (focus?: FocusRequest) => {
    setDialog(null);
    setDialogError(null);
    if (focus) pendingFocus.current = focus;
  };

  const submitDialog = () => {
    if (!dialog) return;
    if (dialog.kind === 'link') {
      const url = normalizeLinkInput(dialog.url);
      if (!url) {
        setDialogError('Use a web address starting with https:// or http://, or an email address. Spaces and the characters < > " are not allowed.');
        return;
      }
      const b = current().find((x) => x.id === dialog.id);
      if (!isTextBlock(b)) return closeDialog();
      const label = runsText(splitRuns(splitRuns(markdownToRuns(b.content), dialog.end)[0], dialog.start)[1]);
      if (/[[\]]/.test(label)) {
        setDialogError('Link text cannot contain square brackets [ ].');
        return;
      }
      const runs = setLink(markdownToRuns(b.content), dialog.start, dialog.end, url);
      apply(setContent(current(), dialog.id, runsToMarkdown(runs)), { focusId: dialog.id, announce: 'Link added' });
      closeDialog({ id: dialog.id, at: [dialog.start, dialog.end] });
      return;
    }
    const parsed = parseYouTube(dialog.url);
    if ('error' in parsed) {
      setDialogError(parsed.error);
      return;
    }
    const title = dialog.title.trim().slice(0, MAX_WIDGET_TITLE) || undefined;
    if (dialog.mode === 'edit') {
      apply(setYouTube(current(), dialog.id, parsed.id, title), { focusId: dialog.id, announce: 'Video changed' });
      closeDialog({ id: dialog.id, at: 'wrapper' });
    } else {
      const bs = current();
      if (!canAddBlocks(bs)) {
        setNotice(LIMIT_MESSAGE);
        return closeDialog();
      }
      const nb = newYouTubeBlock(bs, parsed.id, title);
      apply(insertAt(bs, dialog.index, nb), { focus: { id: nb.id as string, at: 'wrapper' }, announce: 'YouTube video inserted' });
      closeDialog();
    }
  };

  const removeLink = () => {
    if (dialog?.kind !== 'link') return;
    const b = current().find((x) => x.id === dialog.id);
    if (!isTextBlock(b)) return closeDialog();
    const runs = setLink(markdownToRuns(b.content), dialog.start, dialog.end, null);
    apply(setContent(current(), dialog.id, runsToMarkdown(runs)), { focusId: dialog.id, announce: 'Link removed' });
    closeDialog({ id: dialog.id, at: [dialog.start, dialog.end] });
  };

  const menuItems = (m: MenuState): MenuItem[] => {
    if (m.kind === 'insert') {
      return [
        ...KINDS.map((k, i) => ({ label: KIND_LABELS[k], group: i === 0 ? 'Text' : undefined, onSelect: () => insertText(m.index, k) })),
        {
          label: 'YouTube video…',
          group: 'Media',
          onSelect: () => {
            setDialogError(null);
            setDialog({ kind: 'video', mode: 'insert', index: m.index, url: '', title: '' });
          },
        },
      ];
    }
    const at = indexOf(current(), m.id);
    return [
      ...KINDS.map((k, i) => ({ label: KIND_LABELS[k], group: i === 0 ? 'Turn into' : undefined, onSelect: () => changeKind(m.id, k, 'start') })),
      {
        label: 'YouTube video below…',
        group: 'Insert',
        onSelect: () => {
          setDialogError(null);
          setDialog({ kind: 'video', mode: 'insert', index: at + 1, url: '', title: '' });
        },
      },
    ];
  };

  // ------------------------------------------------------------------ render

  const markers = useMemo(() => listMarkers(blocks), [blocks]);
  const activeIndex = activeId ? indexOf(blocks, activeId) : -1;
  const active = activeIndex >= 0 ? blocks[activeIndex] : null;
  const tabStopId = active ? (active.id as string) : (blocks[0]?.id as string | undefined);

  const resolveImageSrc = useCallback((src: string) => imageUrls[src] ?? null, [imageUrls]);

  const downloadCopy = () => {
    if (typeof URL.createObjectURL !== 'function') return;
    const blob = new Blob([JSON.stringify({ ...base.manifest, blocks: current() }, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'codex-unsaved-changes.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const banners = (
    <>
      {status.kind === 'conflict' && (
        <div role="alert" className="mx-3 mt-3 rounded-md border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-900">
          <p className="font-semibold">This book was changed in another tab or window, so your latest changes here are not saved.</p>
          <p className="mt-1">Reload to continue with the latest version. Changes made here since the last save will be lost, so download a copy first if you need them.</p>
          <div className="mt-2 flex flex-wrap gap-2">
            <button type="button" className={btn.primary} onClick={() => (props.onReload ? props.onReload() : window.location.reload())}>
              Reload the latest version
            </button>
            <button type="button" className={btn.secondary} onClick={downloadCopy}>
              Download my changes
            </button>
          </div>
        </div>
      )}
      {status.kind === 'invalid' && (
        <div role="alert" className="mx-3 mt-3 rounded-md border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-900">
          <p>
            <span className="font-semibold">Your latest changes are not saved.</span> {status.message}
          </p>
          <p className="mt-1">Fix it or undo the last change; saving starts again with your next edit.</p>
        </div>
      )}
      {status.kind === 'retrying' && (
        <div role="alert" className="mx-3 mt-3 flex flex-wrap items-center gap-2 rounded-md border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-950">
          <p className="grow">
            {status.reason === 'network'
              ? 'Codex cannot reach the server, so your latest changes are not saved yet.'
              : 'Saving is paused because of too many saves in a short time.'}{' '}
            Trying again in about {Math.ceil(status.retryInMs / 1000)} seconds.
          </p>
          <button type="button" className={btn.secondary} onClick={() => void saver.current?.retryNow()}>
            Retry now
          </button>
        </div>
      )}
      {status.kind === 'failed' && (
        <div role="alert" className="mx-3 mt-3 rounded-md border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-900">
          {status.message}
        </div>
      )}
      {notice && (
        <div role="alert" className="mx-3 mt-3 flex items-center gap-2 rounded-md border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-900">
          <p className="grow">{notice}</p>
          <button type="button" className={btn.ghost} onClick={() => setNotice(null)}>
            Dismiss
          </button>
        </div>
      )}
    </>
  );

  if (preview) {
    return (
      <div>
        {banners}
        <article aria-label="Book content" className="mx-auto max-w-[70ch] space-y-4 px-4 py-8 text-text-main">
          <CodexBlocks blocks={blocks} showHidden={false} resolveImageSrc={resolveImageSrc} />
        </article>
        <div className="sr-only" aria-live="polite">
          {live}
        </div>
      </div>
    );
  }

  return (
    <div onKeyDown={onRootKeyDown}>
      <Toolbar
        canUndo={canUndo(history)}
        canRedo={canRedo(history)}
        onUndo={doUndo}
        onRedo={doRedo}
        findOpen={find.open}
        findBarId={findBarId}
        onToggleFind={() => setFind((f) => ({ ...f, open: !f.open }))}
        active={active}
        activeIndex={activeIndex}
        total={blocks.length}
        prevIsText={isTextBlock(blocks[activeIndex - 1])}
        onKind={(k) => active && changeKind(active.id as string, k)}
        onMark={(m) => active && mark(active.id as string, m)}
        onLink={() => active && openLink(active.id as string)}
        onDepth={(d) => active && apply(setDepth(blocks, active.id as string, d), { focusId: active.id as string })}
        onMove={(d) => active && move(active.id as string, d, null)}
        onToggleHidden={() => active && toggleHidden(active.id as string)}
        onInsert={(anchor) => setMenu({ kind: 'insert', index: activeIndex + 1, anchor })}
        onMerge={() => {
          if (!active) return;
          const r = mergeWithPrevious(blocks, active.id as string);
          if (r) apply(r.blocks, { focusId: r.focusId, focus: { id: r.focusId, at: r.offset }, announce: 'Merged with the previous block' });
        }}
        onDelete={() => active && deleteBlock(active.id as string)}
      />
      {find.open && (
        <FindBar
          id={findBarId}
          query={find.query}
          replacement={find.replacement}
          caseSensitive={find.caseSensitive}
          count={matches.length}
          current={matchIndex}
          onQuery={(query) => setFind((f) => ({ ...f, query, index: 0 }))}
          onReplacement={(replacement) => setFind((f) => ({ ...f, replacement }))}
          onCaseSensitive={(caseSensitive) => setFind((f) => ({ ...f, caseSensitive, index: 0 }))}
          onStep={(d) => matches.length && setFind((f) => ({ ...f, index: (matchIndex + d + matches.length) % matches.length }))}
          onReplaceOne={replaceOne}
          onReplaceAll={replaceAll}
          onClose={() => setFind((f) => ({ ...f, open: false }))}
        />
      )}
      {banners}
      <article aria-label="Book content" className="mx-auto max-w-[51rem] py-8 pr-4 pl-14 text-text-main">
        <p id={instructionsId} className="sr-only">
          Press Enter to edit the block and Escape to stop editing. Arrow keys move between blocks. Press Space to pick a block up and
          move it with the arrow keys, or press Alt+Shift+Up or Down to move it directly. Delete removes the block.
        </p>
        <DndContext
          sensors={sensors}
          collisionDetection={closestCenter}
          accessibility={{
            announcements,
            restoreFocus: false,
            screenReaderInstructions: {
              draggable: 'Press Space to pick the block up. Use the arrow keys to move it, Space to drop it, or Escape to cancel.',
            },
          }}
          onDragStart={() => {
            dragging.current = true;
          }}
          onDragCancel={() => {
            dragging.current = false;
          }}
          onDragEnd={onDragEnd}
        >
          <SortableContext items={ids} strategy={verticalListSortingStrategy}>
            <div className="flex flex-col gap-8">
              {blocks.map((b, i) => (
                <BlockItem
                  key={b.id}
                  block={b}
                  index={i}
                  total={blocks.length}
                  active={b.id === tabStopId}
                  marker={markers.get(b.id as string) ?? null}
                  imageUrl={b.type === 'image' && typeof b.src === 'string' ? (imageUrls[b.src] ?? null) : null}
                  instructionsId={instructionsId}
                  actions={actions}
                />
              ))}
            </div>
          </SortableContext>
        </DndContext>
        {blocks.length === 0 && <p className="text-slate-700">This book has no content yet.</p>}
        <div className="mt-10 flex justify-center">
          <button
            type="button"
            className={cx(btn.secondary)}
            aria-haspopup="menu"
            onClick={(e) => setMenu({ kind: 'insert', index: blocks.length, anchor: e.currentTarget })}
          >
            + Add a block at the end
          </button>
        </div>
      </article>
      <div className="sr-only" aria-live="polite" data-testid="canvas-live">
        {live}
      </div>

      {menu && (
        <Menu
          label={menu.kind === 'slash' ? 'Block options' : 'Insert block'}
          items={menuItems(menu)}
          anchor={menu.anchor}
          onClose={(refocus) => {
            const m = menu;
            setMenu(null);
            if (refocus && m.kind === 'slash') pendingFocus.current = { id: m.id, at: 'end' };
            else if (refocus) m.anchor.focus();
          }}
        />
      )}

      {dialog?.kind === 'link' && (
        <FormDialog
          title={dialog.existing ? 'Edit link' : 'Add link'}
          submitLabel="Apply"
          onSubmit={submitDialog}
          onCancel={() => closeDialog({ id: dialog.id, at: [dialog.start, dialog.end] })}
          extraActions={
            dialog.existing ? (
              <button type="button" className={btn.ghost} onClick={removeLink}>
                Remove link
              </button>
            ) : null
          }
        >
          <TextField
            label="Link address"
            inputMode="url"
            placeholder="https://"
            value={dialog.url}
            error={dialogError}
            hint="Web addresses (https:// or http://) and email addresses are allowed."
            onChange={(url) => setDialog({ ...dialog, url })}
          />
        </FormDialog>
      )}

      {dialog?.kind === 'video' && (
        <FormDialog
          title={dialog.mode === 'edit' ? 'Change YouTube video' : 'Insert a YouTube video'}
          submitLabel={dialog.mode === 'edit' ? 'Save' : 'Insert'}
          onSubmit={submitDialog}
          onCancel={() => closeDialog(dialog.mode === 'edit' ? { id: dialog.id, at: 'wrapper' } : undefined)}
        >
          <TextField
            label="YouTube link or video ID"
            inputMode="url"
            placeholder="https://www.youtube.com/watch?v=…"
            value={dialog.url}
            error={dialogError}
            hint="Only youtube.com and youtu.be links are accepted."
            onChange={(url) => setDialog({ ...dialog, url })}
          />
          <TextField
            label="Title (optional)"
            value={dialog.title}
            maxLength={MAX_WIDGET_TITLE}
            hint="Shown to readers before the video loads."
            onChange={(title) => setDialog({ ...dialog, title })}
          />
        </FormDialog>
      )}
    </div>
  );
}
