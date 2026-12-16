/**
 * Undo/redo as a history of block-array snapshots. Blocks are immutable, so a
 * snapshot shares every unchanged block with its neighbours and costs one
 * array. Consecutive edits with the same key (typing in one block) within
 * COALESCE_MS become one undo step.
 */
import type { CodexBlock } from '@codex/ui/types';

export const COALESCE_MS = 1000;
export const MAX_HISTORY = 300;

export interface Snapshot {
  blocks: CodexBlock[];
  /** Block the change was about; focus returns there on undo/redo. */
  focusId: string | null;
}

export interface History {
  past: Snapshot[];
  present: Snapshot;
  future: Snapshot[];
  lastKey: string | null;
  lastAt: number;
}

export const initHistory = (blocks: CodexBlock[]): History => ({
  past: [],
  present: { blocks, focusId: null },
  future: [],
  lastKey: null,
  lastAt: 0,
});

export interface CommitOptions {
  /** Same key within COALESCE_MS merges into the previous step (e.g. `text:<id>`). */
  key?: string | null;
  focusId?: string | null;
  now?: number;
}

export function commit(h: History, blocks: CodexBlock[], opts: CommitOptions = {}): History {
  if (blocks === h.present.blocks) return h;
  const now = opts.now ?? Date.now();
  const key = opts.key ?? null;
  const focusId = opts.focusId ?? null;
  if (key && key === h.lastKey && now - h.lastAt < COALESCE_MS) {
    return { ...h, present: { blocks, focusId }, future: [], lastAt: now };
  }
  const past = [...h.past, h.present];
  if (past.length > MAX_HISTORY) past.shift();
  return { past, present: { blocks, focusId }, future: [], lastKey: key, lastAt: now };
}

export const canUndo = (h: History) => h.past.length > 0;
export const canRedo = (h: History) => h.future.length > 0;

/** Returns the new history and the block to focus (the one the undone change touched). */
export function undo(h: History): { history: History; focusId: string | null } {
  if (!h.past.length) return { history: h, focusId: null };
  const prev = h.past[h.past.length - 1];
  return {
    history: { past: h.past.slice(0, -1), present: prev, future: [h.present, ...h.future], lastKey: null, lastAt: 0 },
    focusId: h.present.focusId,
  };
}

export function redo(h: History): { history: History; focusId: string | null } {
  if (!h.future.length) return { history: h, focusId: null };
  const [next, ...rest] = h.future;
  return {
    history: { past: [...h.past, h.present], present: next, future: rest, lastKey: null, lastAt: 0 },
    focusId: next.focusId,
  };
}
