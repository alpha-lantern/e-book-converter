import { waitFor } from '@testing-library/react';
import type { CodexBlock, CodexManifest } from '@codex/ui/types';
import { BackendError } from '../data/backend';
import { MAX_BLOCK_CONTENT } from '../data/manifestRules';
import { testBackend } from '../test/render';
import { Autosaver, type AutosaveStatus } from './autosave';
import { setContent } from './model';

async function setup(opts: { delayMs?: number } = {}) {
  const backend = testBackend({ signedIn: true });
  const bookId = backend.debug.seedIds.garden;
  const loaded = await backend.getManifest(bookId);
  const statuses: AutosaveStatus[] = [];
  const saved: Array<{ revision: number; manifest: CodexManifest }> = [];
  const save = vi.fn((rev: number, m: CodexManifest) => backend.saveManifest(bookId, rev, m));
  const saver = new Autosaver(
    {
      revision: loaded.revision,
      delayMs: opts.delayMs ?? 5,
      networkRetryMs: 10,
      rateLimitRetryMs: 10,
      build: (blocks) => ({ ...loaded.manifest, blocks }),
      save,
      onStatus: (s) => statuses.push(s),
      onSaved: (r, manifest) => saved.push({ revision: r.revision, manifest }),
    },
    loaded.manifest.blocks ?? [],
  );
  const status = () => statuses[statuses.length - 1];
  return { backend, bookId, loaded, saver, save, statuses, status, saved, blocks: loaded.manifest.blocks ?? [] };
}

const edit = (blocks: CodexBlock[], text: string) => setContent(blocks, blocks[1].id as string, text);

describe('autosave', () => {
  it('debounces changes into one save and tracks the new revision', async () => {
    const t = await setup({ delayMs: 20 });
    let bs = t.blocks;
    for (const text of ['a', 'ab', 'abc']) {
      bs = edit(bs, text);
      t.saver.change(bs);
    }
    expect(t.status()).toEqual({ kind: 'unsaved' });
    await waitFor(() => expect(t.status().kind).toBe('saved'));
    expect(t.save).toHaveBeenCalledTimes(1);
    expect((await t.backend.getManifest(t.bookId)).manifest.blocks?.[1].content).toBe('abc');
    // The next save uses the revision the last one returned.
    t.saver.change(edit(bs, 'abcd'));
    await waitFor(() => expect(t.save).toHaveBeenCalledTimes(2));
    expect(t.save.mock.calls[1][0]).toBe(t.saved[0].revision);
    await waitFor(() => expect(t.status().kind).toBe('saved'));
  });

  it('stops on a version conflict and never overwrites the other copy', async () => {
    const t = await setup();
    t.backend.debug.touchRevision(t.bookId); // another tab saved
    const before = await t.backend.getManifest(t.bookId);
    t.saver.change(edit(t.blocks, 'mine'));
    await waitFor(() => expect(t.status()).toEqual({ kind: 'conflict' }));
    // Later edits are not sent either.
    t.saver.change(edit(t.blocks, 'mine again'));
    await t.saver.flush();
    expect(t.save).toHaveBeenCalledTimes(1);
    const after = await t.backend.getManifest(t.bookId);
    expect(after.revision).toBe(before.revision);
    expect(after.manifest).toEqual(before.manifest);
    expect(t.saver.hasUnsavedChanges()).toBe(true);
  });

  it('checks the manifest limits before sending', async () => {
    const t = await setup();
    t.saver.change(edit(t.blocks, 'x'.repeat(MAX_BLOCK_CONTENT + 1)));
    await waitFor(() => expect(t.status().kind).toBe('invalid'));
    expect(t.save).not.toHaveBeenCalled();
    expect((t.status() as { message: string }).message).toMatch(/longer than 20000/);
    // Fixing it resumes saving.
    t.saver.change(edit(t.blocks, 'fine'));
    await waitFor(() => expect(t.status().kind).toBe('saved'));
  });

  it('shows the server detail for invalid_manifest', async () => {
    const t = await setup();
    t.save.mockRejectedValueOnce(new BackendError('invalid_manifest', 'nope', 'Block 2 (x): bad link.'));
    t.saver.change(edit(t.blocks, 'x'));
    await waitFor(() => expect(t.status()).toEqual({ kind: 'invalid', message: 'Block 2 (x): bad link.' }));
  });

  it.each([
    ['network', 'network'],
    ['rate_limited', 'rate_limited'],
  ] as const)('retries after %s errors with backoff, then saves', async (code, reason) => {
    const t = await setup();
    t.backend.debug.failNext(code);
    t.saver.change(edit(t.blocks, 'retry me'));
    await waitFor(() => expect(t.statuses.some((s) => s.kind === 'retrying' && s.reason === reason)).toBe(true));
    await waitFor(() => expect(t.status().kind).toBe('saved'));
    expect(t.save).toHaveBeenCalledTimes(2);
    expect((await t.backend.getManifest(t.bookId)).manifest.blocks?.[1].content).toBe('retry me');
  });

  it('treats thrown non-backend errors (fetch failures) as network errors', async () => {
    const t = await setup();
    t.save.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    t.saver.change(edit(t.blocks, 'x'));
    await waitFor(() => expect(t.statuses.some((s) => s.kind === 'retrying')).toBe(true));
    await waitFor(() => expect(t.status().kind).toBe('saved'));
  });

  it('stops when signed out', async () => {
    const t = await setup();
    await t.backend.auth.signOut();
    t.saver.change(edit(t.blocks, 'x'));
    await waitFor(() => expect(t.status().kind).toBe('failed'));
  });

  it('saves edits made while a save is in flight', async () => {
    const t = await setup({ delayMs: 1 });
    const one = edit(t.blocks, 'one');
    t.saver.change(one);
    const pending = t.saver.flush();
    t.saver.change(edit(one, 'two'));
    await pending;
    await waitFor(() => expect(t.status().kind).toBe('saved'));
    expect((await t.backend.getManifest(t.bookId)).manifest.blocks?.[1].content).toBe('two');
  });

  it('marks undo back to the saved state as saved without sending', async () => {
    const t = await setup({ delayMs: 50 });
    t.saver.change(edit(t.blocks, 'x'));
    t.saver.change(t.blocks);
    expect(t.status().kind).toBe('saved');
    await new Promise((r) => setTimeout(r, 80));
    expect(t.save).not.toHaveBeenCalled();
  });

  describe('settle (before restore or leaving)', () => {
    it('sends a debounced change right away and resolves true once saved', async () => {
      const t = await setup({ delayMs: 60_000 });
      t.saver.change(edit(t.blocks, 'typed just now'));
      expect(t.save).not.toHaveBeenCalled();
      await expect(t.saver.settle()).resolves.toBe(true);
      expect(t.saver.hasUnsavedChanges()).toBe(false);
      expect((await t.backend.getManifest(t.bookId)).manifest.blocks?.[1].content).toBe('typed just now');
      expect(t.saver.baseRevision).toBe(t.saved[0].revision);
    });

    it('waits for the save in flight and the follow-up save of later edits', async () => {
      const t = await setup({ delayMs: 60_000 });
      const one = edit(t.blocks, 'one');
      t.saver.change(one);
      void t.saver.flush();
      t.saver.change(edit(one, 'two'));
      await expect(t.saver.settle()).resolves.toBe(true);
      expect((await t.backend.getManifest(t.bookId)).manifest.blocks?.[1].content).toBe('two');
      expect(t.save).toHaveBeenCalledTimes(2);
    });

    it('resolves true at once when nothing is pending', async () => {
      const t = await setup();
      await expect(t.saver.settle()).resolves.toBe(true);
      expect(t.save).not.toHaveBeenCalled();
    });

    it.each([
      ['a conflict', (t: Awaited<ReturnType<typeof setup>>) => t.backend.debug.touchRevision(t.bookId), 'conflict'],
      ['a network error', (t: Awaited<ReturnType<typeof setup>>) => t.backend.debug.failNext('network'), 'retrying'],
    ] as const)('resolves false on %s and keeps the changes', async (_name, breakIt, kind) => {
      const t = await setup({ delayMs: 60_000 });
      breakIt(t);
      t.saver.change(edit(t.blocks, 'unsaved'));
      await expect(t.saver.settle()).resolves.toBe(false);
      expect(t.status().kind).toBe(kind);
      expect(t.saver.hasUnsavedChanges()).toBe(true);
      t.saver.dispose();
    });

    it('resolves false for an invalid manifest without sending it', async () => {
      const t = await setup({ delayMs: 60_000 });
      t.saver.change(edit(t.blocks, 'x'.repeat(MAX_BLOCK_CONTENT + 1)));
      await expect(t.saver.settle()).resolves.toBe(false);
      expect(t.save).not.toHaveBeenCalled();
    });

    it('discard drops pending changes so a later flush sends nothing', async () => {
      const t = await setup({ delayMs: 60_000 });
      t.saver.change(edit(t.blocks, 'thrown away'));
      t.saver.discard();
      expect(t.saver.hasUnsavedChanges()).toBe(false);
      await t.saver.flush();
      expect(t.save).not.toHaveBeenCalled();
    });
  });
});
