import type { CodexBlock } from '@codex/ui/types';
import { canRedo, canUndo, commit, initHistory, MAX_HISTORY, redo, undo } from './history';

const b = (content: string): CodexBlock[] => [{ id: 'a', type: 'p', content, bbox: { x0: 0, y0: 0, x1: 0, y1: 0 } }];

describe('history', () => {
  it('undoes and redoes snapshots, reporting the block to focus', () => {
    let h = initHistory(b('one'));
    h = commit(h, b('two'), { focusId: 'a', now: 0 });
    h = commit(h, b('three'), { focusId: 'a', now: 5000 });
    expect(canUndo(h)).toBe(true);
    let r = undo(h);
    expect(r.history.present.blocks[0].content).toBe('two');
    expect(r.focusId).toBe('a');
    r = undo(r.history);
    expect(r.history.present.blocks[0].content).toBe('one');
    expect(canUndo(r.history)).toBe(false);
    expect(undo(r.history).history).toBe(r.history);
    r = redo(r.history);
    expect(r.history.present.blocks[0].content).toBe('two');
    expect(canRedo(r.history)).toBe(true);
  });

  it('coalesces typing in the same block into one step', () => {
    let h = initHistory(b(''));
    for (const [i, text] of ['H', 'He', 'Hel', 'Hell', 'Hello'].entries()) h = commit(h, b(text), { key: 'text:a', now: i * 200 });
    expect(h.past).toHaveLength(1);
    expect(undo(h).history.present.blocks[0].content).toBe('');
  });

  it('starts a new step after a pause or a different key', () => {
    let h = initHistory(b(''));
    h = commit(h, b('a'), { key: 'text:a', now: 0 });
    h = commit(h, b('ab'), { key: 'text:a', now: 5000 });
    h = commit(h, b('abc'), { key: 'alt:a', now: 5100 });
    expect(h.past).toHaveLength(3);
  });

  it('drops the redo stack on a new change and caps its length', () => {
    let h = initHistory(b('0'));
    h = commit(h, b('1'), { now: 0 });
    h = undo(h).history;
    h = commit(h, b('x'), { now: 1 });
    expect(canRedo(h)).toBe(false);
    for (let i = 0; i < MAX_HISTORY + 50; i++) h = commit(h, b(String(i)), { now: i * 2000 });
    expect(h.past).toHaveLength(MAX_HISTORY);
  });
});
