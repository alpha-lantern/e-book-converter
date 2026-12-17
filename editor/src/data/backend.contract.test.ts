/**
 * One behavioural suite for every CodexBackend (CONTRACTS section 4).
 *
 * The mock always runs. The Supabase run needs a local stack with the Phase 2
 * migrations, a confirmed test user and a converted book they own:
 *
 *   CODEX_CONTRACT_SUPABASE=1 \
 *   CODEX_CONTRACT_URL=http://127.0.0.1:54321 CODEX_CONTRACT_ANON_KEY=<local anon key> \
 *   CODEX_CONTRACT_EMAIL=<user> CODEX_CONTRACT_PASSWORD=<password> CODEX_CONTRACT_BOOK_ID=<uuid> \
 *   CODEX_CONTRACT_PARSE_MODE=local npm run -w editor test -- backend.contract
 *
 * It writes to that book (edit versions, restores) and uploads/deletes one
 * small PDF, so never point it at a shared or production project.
 *
 * The Phase 3 cases (publishing, slugs, covers) also need the Phase 3
 * migration and the publish-book function served locally
 * (`supabase functions serve`). They publish and unpublish the book a few
 * times, which counts against the 20-per-hour publish limit.
 */
import type { CodexManifest } from '@codex/ui/types';
import { BackendError, type BackendErrorCode, type CodexBackend, type CoverFiles } from './backend';
import { ensureBlockIds } from './manifestRules';
import { createMockBackend, MOCK_DEMO_USER, type MockBackend } from './mock';

interface ContractContext {
  backend: CodexBackend;
  email: string;
  password: string;
  /** A converted book owned by the test user. */
  bookId: string;
  dispose?(): void;
}

const MISSING_ID = '00000000-0000-4000-8000-0000000000ff';

async function expectCode(p: Promise<unknown>, code: BackendErrorCode): Promise<BackendError> {
  try {
    await p;
  } catch (err) {
    expect(err).toBeInstanceOf(BackendError);
    expect((err as BackendError).code).toBe(code);
    return err as BackendError;
  }
  throw new Error(`expected BackendError ${code}, but the call succeeded`);
}

function tinyPdf(name = 'contract-test.pdf'): File {
  return new File(['%PDF-1.4\n% codex contract test\n'], name, { type: 'application/pdf' });
}

/** Tiny stand-ins for prepared cover files: the server checks type and size, not pixels. */
function fakeCoverFiles(): CoverFiles {
  return {
    image: new Blob(['RIFF....WEBPVP8 '], { type: 'image/webp' }),
    icon192: new Blob(['\u0089PNG\r\n\u001a\n'], { type: 'image/png' }),
    icon512: new Blob(['\u0089PNG\r\n\u001a\n'], { type: 'image/png' }),
  };
}

function runContract(name: string, make: () => Promise<ContractContext>) {
  describe(`CodexBackend contract: ${name}`, () => {
    let ctx: ContractContext;
    let b: CodexBackend;

    beforeEach(async () => {
      ctx = await make();
      b = ctx.backend;
      await b.auth.signIn(ctx.email, ctx.password);
    });
    afterEach(async () => {
      await b.auth.signOut().catch(() => undefined);
      ctx.dispose?.();
    });

    describe('auth', () => {
      it('rejects a wrong password with not_authenticated', async () => {
        await b.auth.signOut();
        await expectCode(b.auth.signIn(ctx.email, `${ctx.password}-wrong`), 'not_authenticated');
      });

      it('reports the session and clears it on sign-out', async () => {
        const s = await b.auth.getSession();
        expect(s?.email.toLowerCase()).toBe(ctx.email.toLowerCase());
        const seen: Array<unknown> = [];
        const off = b.auth.onSessionChange((x) => seen.push(x));
        await b.auth.signOut();
        expect(await b.auth.getSession()).toBeNull();
        await vi.waitFor(() => expect(seen).toContain(null));
        off();
        await expectCode(b.listBooks(), 'not_authenticated');
      });

      it('accepts a password-reset request without revealing whether the account exists', async () => {
        await expect(b.auth.sendPasswordReset('nobody-here@example.invalid')).resolves.toBeUndefined();
      });
    });

    describe('books', () => {
      it('lists the user’s books with their status', async () => {
        const books = await b.listBooks();
        const book = books.find((x) => x.id === ctx.bookId);
        expect(book).toBeDefined();
        expect(['processing', 'completed', 'failed']).toContain(book!.status);
        expect(typeof book!.updatedAt).toBe('string');
      });

      it('returns details, and not_found for unknown books', async () => {
        const d = await b.getBook(ctx.bookId);
        expect(d.id).toBe(ctx.bookId);
        expect(Array.isArray(d.seoTags)).toBe(true);
        expect(typeof d.enhancerConsent).toBe('boolean');
        await expectCode(b.getBook(MISSING_ID), 'not_found');
      });

      it('updates editable fields', async () => {
        const before = await b.getBook(ctx.bookId);
        try {
          const after = await b.updateBook(ctx.bookId, { author: 'Contract Test', seoTags: ['a', 'b'], enhancerConsent: true });
          expect(after.author).toBe('Contract Test');
          expect(after.seoTags).toEqual(['a', 'b']);
          expect(after.enhancerConsent).toBe(true);
          expect((await b.getBook(ctx.bookId)).author).toBe('Contract Test');
        } finally {
          await b.updateBook(ctx.bookId, { author: before.author, seoTags: before.seoTags, enhancerConsent: before.enhancerConsent });
        }
        await expectCode(b.updateBook(MISSING_ID, { author: 'x' }), 'not_found');
      });

      it('streams updates of the user’s books', async () => {
        const seen: string[] = [];
        const off = b.subscribeBooks((s) => seen.push(s.id));
        try {
          // Realtime needs a moment to join before changes are delivered.
          await new Promise((r) => setTimeout(r, name === 'mock' ? 0 : 1500));
          const d = await b.getBook(ctx.bookId);
          await b.updateBook(ctx.bookId, { description: d.description });
          await vi.waitFor(() => expect(seen).toContain(ctx.bookId), { timeout: 5000 });
        } finally {
          off();
        }
      });
    });

    describe('manifests and versions', () => {
      it('loads the current version with a revision', async () => {
        const m = await b.getManifest(ctx.bookId);
        expect(Number.isFinite(m.revision)).toBe(true);
        expect(m.assetPrefix).toMatch(/^[A-Za-z0-9_-]{1,64}$/);
        expect(typeof m.manifest.meta.title).toBe('string');
        const versions = await b.listVersions(ctx.bookId);
        expect(versions.filter((v) => v.isCurrent).map((v) => v.version)).toEqual([m.version]);
        await expectCode(b.getManifest(ctx.bookId, 999_999), 'not_found');
        await expectCode(b.getManifest(MISSING_ID), 'not_found');
      });

      it('saves with the current revision and rejects a stale one', async () => {
        const m = await b.getManifest(ctx.bookId);
        const manifest: CodexManifest = ensureBlockIds(m.manifest);
        manifest.meta = { ...manifest.meta, description: `contract ${Date.now()}` };
        const saved = await b.saveManifest(ctx.bookId, m.revision, manifest);
        expect(saved.revision).not.toBe(m.revision);
        const reloaded = await b.getManifest(ctx.bookId);
        expect(reloaded.version).toBe(saved.version);
        expect(reloaded.revision).toBe(saved.revision);
        expect(reloaded.manifest.meta.description).toBe(manifest.meta.description);

        await expectCode(b.saveManifest(ctx.bookId, m.revision, manifest), 'version_conflict');

        // A second save right after the first is coalesced into the same edit version.
        const again = await b.saveManifest(ctx.bookId, saved.revision, manifest);
        expect(again.version).toBe(saved.version);
      });

      it('rejects invalid manifests with a detail', async () => {
        const m = await b.getManifest(ctx.bookId);
        const manifest = ensureBlockIds(m.manifest);
        const blocks = manifest.blocks ?? [];
        const bad: CodexManifest = {
          ...manifest,
          blocks: [...blocks, { id: 'dup', type: 'p', content: 'x', bbox: { x0: 0, y0: 0, x1: 0, y1: 0 } }, { id: 'dup', type: 'p', content: 'y', bbox: { x0: 0, y0: 0, x1: 0, y1: 0 } }],
        };
        const err = await expectCode(b.saveManifest(ctx.bookId, m.revision, bad), 'invalid_manifest');
        expect(err.detail).toBeTruthy();
        const badImage: CodexManifest = {
          ...manifest,
          blocks: [...blocks, { id: 'img-x', type: 'image', content: '', src: 'https://example.com/x.png', bbox: { x0: 0, y0: 0, x1: 0, y1: 0 } }],
        };
        await expectCode(b.saveManifest(ctx.bookId, m.revision, badImage), 'invalid_manifest');
      });

      it('restores an older version as a new current version', async () => {
        const versions = await b.listVersions(ctx.bookId);
        const oldest = versions[versions.length - 1];
        const cur = await b.getManifest(ctx.bookId);
        const r = await b.restoreVersion(ctx.bookId, oldest.version, cur.revision);
        expect(r.version).toBeGreaterThan(cur.version);
        const after = await b.listVersions(ctx.bookId);
        const restored = after.find((v) => v.version === r.version)!;
        expect(restored.source).toBe('revert');
        expect(restored.isCurrent).toBe(true);
        await expectCode(b.restoreVersion(ctx.bookId, oldest.version, cur.revision), 'version_conflict');
        const now = await b.getManifest(ctx.bookId);
        await expectCode(b.restoreVersion(ctx.bookId, 999_999, now.revision), 'not_found');
      });

      it('resolves only well-formed image sources', async () => {
        const urls = await b.resolveImageUrls(ctx.bookId, 'p1', ['assets/fig-1.webp', '../../etc/passwd', 'https://evil.example/x.png']);
        expect(Object.keys(urls).every((k) => k === 'assets/fig-1.webp')).toBe(true);
        expect(await b.resolveImageUrls(ctx.bookId, '../x', ['assets/fig-1.webp'])).toEqual({});
      });
    });

    describe('publishing (phase 3)', () => {
      afterEach(async () => {
        await b.unpublish(ctx.bookId).catch(() => undefined);
      });

      it('requires the rights confirmation and an own book', async () => {
        await expectCode(b.publish(ctx.bookId, { confirmRights: false } as unknown as { confirmRights: true }), 'not_allowed');
        await expectCode(b.publish(MISSING_ID, { confirmRights: true }), 'not_found');
        expect((await b.getBook(ctx.bookId)).publication).toBeNull();
      });

      it('publishes a frozen copy, reports when it falls behind, updates and unpublishes', async () => {
        const before = await b.getBook(ctx.bookId);
        const pub = await b.publish(ctx.bookId, { confirmRights: true });
        expect(pub.path).toBe(`/b/${before.slug}`);
        expect(pub.version).toBe(before.currentVersion);
        expect(pub.isBehind).toBe(false);

        const published = await b.getBook(ctx.bookId);
        expect(published.isPublished).toBe(true);
        expect(published.publication).toMatchObject({ id: pub.id, version: pub.version, path: pub.path, isBehind: false });
        expect((await b.listBooks()).find((x) => x.id === ctx.bookId)?.isPublished).toBe(true);

        // A settings change after publishing puts the public copy behind.
        await new Promise((r) => setTimeout(r, 5));
        const changed = await b.updateBook(ctx.bookId, { description: `${before.description ?? ''} ` });
        expect(changed.publication?.isBehind).toBe(true);
        await b.updateBook(ctx.bookId, { description: before.description });

        const again = await b.publish(ctx.bookId, { confirmRights: true });
        expect(again.id).not.toBe(pub.id);
        expect((await b.getBook(ctx.bookId)).publication).toMatchObject({ id: again.id, isBehind: false });

        await b.unpublish(ctx.bookId);
        const after = await b.getBook(ctx.bookId);
        expect(after.isPublished).toBe(false);
        expect(after.publication).toBeNull();
        // Unpublishing an unpublished book is a no-op.
        await expect(b.unpublish(ctx.bookId)).resolves.toBeUndefined();
      });

      it('never coalesces a save into the published version', async () => {
        // A fresh edit version, which a second save would normally coalesce into…
        const m0 = await b.getManifest(ctx.bookId);
        const manifest = ensureBlockIds(m0.manifest);
        manifest.meta = { ...manifest.meta, description: `before publish ${Date.now()}` };
        const first = await b.saveManifest(ctx.bookId, m0.revision, manifest);
        // …is frozen by publishing, so the next save starts a new version.
        const pub = await b.publish(ctx.bookId, { confirmRights: true });
        expect(pub.version).toBe(first.version);
        manifest.meta = { ...manifest.meta, description: `after publish ${Date.now()}` };
        const saved = await b.saveManifest(ctx.bookId, first.revision, manifest);
        expect(saved.version).toBeGreaterThan(pub.version);
        expect((await b.getBook(ctx.bookId)).publication?.isBehind).toBe(true);
      });
    });

    describe('slugs (phase 3)', () => {
      it('changes the slug while unpublished and refuses bad, taken or published changes', async () => {
        const before = await b.getBook(ctx.bookId);
        const err = await expectCode(b.updateBook(ctx.bookId, { slug: 'Not A Slug' }), 'unknown');
        expect(err.message).toBe('invalid_slug');
        expect(err.detail).toMatch(/lowercase/);
        const fresh = `contract-${Date.now()}`;
        try {
          expect((await b.updateBook(ctx.bookId, { slug: fresh })).slug).toBe(fresh);
          const other = (await b.listBooks()).find((x) => x.id !== ctx.bookId);
          if (other) await expectCode(b.updateBook(ctx.bookId, { slug: other.slug }), 'slug_taken');
          await b.publish(ctx.bookId, { confirmRights: true });
          try {
            await expectCode(b.updateBook(ctx.bookId, { slug: `${fresh}-x` }), 'not_allowed');
            // The unchanged slug is not a change.
            expect((await b.updateBook(ctx.bookId, { slug: fresh })).slug).toBe(fresh);
          } finally {
            await b.unpublish(ctx.bookId);
          }
        } finally {
          await b.updateBook(ctx.bookId, { slug: before.slug });
        }
      });
    });

    describe('covers (phase 3)', () => {
      it('stores a custom cover, refuses wrong files, and falls back on reset', async () => {
        const before = await b.getBook(ctx.bookId);
        const bad = { ...fakeCoverFiles(), image: new Blob(['x'], { type: 'image/gif' }) };
        await expectCode(b.uploadCover(ctx.bookId, bad), 'invalid_file');
        await expectCode(b.uploadCover(MISSING_ID, fakeCoverFiles()), 'not_found');
        try {
          const custom = await b.uploadCover(ctx.bookId, fakeCoverFiles());
          expect(custom.coverSource).toBe('custom');
          expect(typeof custom.coverUrl).toBe('string');
          const listed = (await b.listBooks()).find((x) => x.id === ctx.bookId);
          expect(typeof listed?.coverUrl).toBe('string');
          // Replacing works too.
          expect((await b.uploadCover(ctx.bookId, fakeCoverFiles())).coverSource).toBe('custom');
        } finally {
          const reset = await b.resetCover(ctx.bookId);
          expect(reset.coverSource).not.toBe('custom');
          expect(reset.coverSource).toBe(before.coverSource === 'custom' ? reset.coverSource : before.coverSource);
        }
      });
    });

    describe('upload, re-parse and delete', () => {
      it('rejects files that are not PDFs', async () => {
        const notPdf = new File(['hello'], 'notes.txt', { type: 'text/plain' });
        await expectCode(b.uploadPdf(notPdf), 'invalid_file');
        const fake = new File(['PK\u0003\u0004 not a pdf'], 'fake.pdf', { type: 'application/pdf' });
        const err = await expectCode(b.uploadPdf(fake), 'invalid_file');
        expect(err.detail).toMatch(/PDF/);
      });

      it('uploads, rate-limits an immediate re-parse, and deletes', async () => {
        const progress: number[] = [];
        const book = await b.uploadPdf(tinyPdf(), (p) => progress.push(p.loaded));
        try {
          expect(book.status).toBe('processing');
          expect(book.title).toBe('contract-test');
          expect(book.slug).toMatch(/^[a-z0-9]+(-[a-z0-9]+)*$/);
          expect(progress.length).toBeGreaterThan(0);
          expect((await b.listBooks()).some((x) => x.id === book.id)).toBe(true);
          await expectCode(b.requestParse(book.id), 'rate_limited');
        } finally {
          await b.deleteBook(book.id);
        }
        expect((await b.listBooks()).some((x) => x.id === book.id)).toBe(false);
        await expectCode(b.deleteBook(book.id), 'not_found');
        await expectCode(b.requestParse(book.id), 'not_found');
      });
    });
  });
}

runContract('mock', async () => {
  const mock: MockBackend = createMockBackend({ parseStepMs: 5, uploadStepMs: 1, autoProcessSeed: false });
  return {
    backend: mock,
    email: MOCK_DEMO_USER.email,
    password: MOCK_DEMO_USER.password,
    bookId: mock.debug.seedIds.garden,
    dispose: () => mock.debug.dispose(),
  };
});

// Delete semantics that need a way to inspect or break storage, which only
// the mock offers. supabase.ts implements the same order (images, then the
// PDF, then the row); its Storage helpers are covered in storageCleanup.test.ts.
describe('deleteBook and the book’s files (mock)', () => {
  let mock: MockBackend;
  beforeEach(async () => {
    mock = createMockBackend({ parseStepMs: 5, uploadStepMs: 1, autoProcessSeed: false });
    await mock.auth.signIn(MOCK_DEMO_USER.email, MOCK_DEMO_USER.password);
  });
  afterEach(() => mock.debug.dispose());

  it('removes every image of the book, and nothing of other books', async () => {
    const { garden, bread } = mock.debug.seedIds;
    expect(mock.debug.filesOf(garden).length).toBeGreaterThan(0);
    const breadFiles = mock.debug.filesOf(bread);
    await mock.deleteBook(garden);
    expect(mock.debug.filesOf(garden)).toEqual([]);
    expect(mock.debug.filesOf(bread)).toEqual(breadFiles);
  });

  it('removes the uploaded PDF and the images of every parse', async () => {
    const book = await mock.uploadPdf(tinyPdf());
    await vi.waitFor(async () => expect((await mock.getBook(book.id)).status).toBe('completed'));
    expect(mock.debug.filesOf(book.id).some((f) => f.startsWith('raw_pdfs/'))).toBe(true);
    await mock.deleteBook(book.id);
    expect(mock.debug.filesOf(book.id)).toEqual([]);
  });

  it('keeps the book and its row when its files cannot be removed, and a retry succeeds', async () => {
    const { garden } = mock.debug.seedIds;
    mock.debug.failFileRemoval();
    const err = await expectCode(mock.deleteBook(garden), 'unknown');
    expect(err.detail).toMatch(/book was kept.*Try deleting it again/);
    expect((await mock.listBooks()).some((x) => x.id === garden)).toBe(true);
    expect((await mock.getManifest(garden)).version).toBeGreaterThan(0);
    await mock.deleteBook(garden);
    await expectCode(mock.getBook(garden), 'not_found');
  });

  it('refuses to delete another user’s book', async () => {
    const { garden } = mock.debug.seedIds;
    await mock.auth.signOut();
    await mock.auth.signUp('other@example.com', 'another-long-password');
    mock.debug.confirmEmail('other@example.com');
    await mock.auth.signIn('other@example.com', 'another-long-password');
    await expectCode(mock.deleteBook(garden), 'not_found');
    expect(mock.debug.filesOf(garden).length).toBeGreaterThan(0);
  });
});

// restore_version re-validates the restored version (20261218000000). An
// invalid stored version can only be planted through the mock's debug hook.
describe('restoreVersion validation (mock)', () => {
  let mock: MockBackend;
  beforeEach(async () => {
    mock = createMockBackend({ autoProcessSeed: false });
    await mock.auth.signIn(MOCK_DEMO_USER.email, MOCK_DEMO_USER.password);
  });
  afterEach(() => mock.debug.dispose());

  it('refuses to restore a version that breaks a section 2 rule, and writes nothing', async () => {
    const { garden } = mock.debug.seedIds;
    const cur = await mock.getManifest(garden);
    const bad: CodexManifest = {
      ...cur.manifest,
      blocks: [{ id: 'bad id', type: 'p', content: 'x', bbox: { x0: 0, y0: 0, x1: 0, y1: 0 } }],
    };
    const badVersion = mock.debug.addParseVersion(garden, bad); // becomes current
    // Restore a valid version on top, so the bad one is an older version.
    const good = await mock.restoreVersion(garden, cur.version, (await mock.getManifest(garden)).revision);
    const listBefore = await mock.listVersions(garden);
    const e = await expectCode(mock.restoreVersion(garden, badVersion, good.revision), 'invalid_manifest');
    expect(e.detail).toMatch(/id/i);
    expect(await mock.listVersions(garden)).toEqual(listBefore);
    expect((await mock.getManifest(garden)).version).toBe(good.version);
  });
});

// Publishing details that need the mock's view of storage and its clock:
// the public files, the frozen manifest and the rate limit. supabase.ts
// leaves these to the publish-book function (supabase/functions/publish-book).
describe('publishing, covers and files (mock)', () => {
  let mock: MockBackend;
  beforeEach(async () => {
    mock = createMockBackend({ parseStepMs: 5, uploadStepMs: 1, autoProcessSeed: false });
    await mock.auth.signIn(MOCK_DEMO_USER.email, MOCK_DEMO_USER.password);
  });
  afterEach(() => mock.debug.dispose());

  it('freezes the current version without hidden blocks and copies only the images it uses', async () => {
    const { garden } = mock.debug.seedIds;
    const cur = await mock.getManifest(garden);
    const manifest = ensureBlockIds(cur.manifest);
    const image = (manifest.blocks ?? []).find((x) => x.type === 'image' && typeof x.src === 'string');
    expect(image).toBeDefined();
    image!.properties = { ...image!.properties, hidden: true };
    await mock.saveManifest(garden, cur.revision, manifest);
    const pub = await mock.publish(garden, { confirmRights: true });
    const frozen = mock.debug.publishedManifest(garden)!;
    expect(frozen.blocks?.some((x) => x.id === image!.id)).toBe(false);
    const name = /^assets\/(.+)$/.exec(image!.src as string)![1];
    const files = mock.debug.publicFiles();
    expect(files.some((f) => f.endsWith(`/assets/${name}`))).toBe(false);
    expect(files).toContain(`published/${garden}/${pub.id}/cover.webp`);
    expect(files.every((f) => f.startsWith(`published/${garden}/${pub.id}/`))).toBe(true);

    // Republishing replaces the old public files.
    const again = await mock.publish(garden, { confirmRights: true });
    expect(mock.debug.publicFiles().some((f) => f.includes(pub.id))).toBe(false);
    expect(mock.debug.publicFiles().some((f) => f.includes(again.id))).toBe(true);
    await mock.unpublish(garden);
    expect(mock.debug.publicFiles()).toEqual([]);
  });

  it('refuses to publish a book without a converted version', async () => {
    const { processing } = mock.debug.seedIds;
    const err = await expectCode(mock.publish(processing, { confirmRights: true }), 'not_allowed');
    expect(err.detail).toMatch(/no converted version/);
  });

  it('marks the copy behind when the cover changes', async () => {
    const { garden } = mock.debug.seedIds;
    await mock.publish(garden, { confirmRights: true });
    const d = await mock.uploadCover(garden, fakeCoverFiles());
    expect(d.publication?.isBehind).toBe(true);
  });

  it('limits publish and unpublish to 20 calls an hour, counting failures', async () => {
    let t = Date.parse('2026-12-17T10:00:00Z');
    const clocked = createMockBackend({ autoProcessSeed: false, now: () => t });
    try {
      await clocked.auth.signIn(MOCK_DEMO_USER.email, MOCK_DEMO_USER.password);
      const { garden } = clocked.debug.seedIds;
      for (let i = 0; i < 19; i++) await clocked.unpublish(garden);
      await expectCode(clocked.publish(clocked.debug.seedIds.processing, { confirmRights: true }), 'not_allowed'); // 20th, fails but counts
      await expectCode(clocked.publish(garden, { confirmRights: true }), 'rate_limited');
      t += 60 * 60_000 + 1;
      await expect(clocked.publish(garden, { confirmRights: true })).resolves.toMatchObject({ isBehind: false });
    } finally {
      clocked.debug.dispose();
    }
  });

  it('unpublishes before deleting, so no public files are left behind', async () => {
    const { garden } = mock.debug.seedIds;
    await mock.publish(garden, { confirmRights: true });
    expect(mock.debug.publicFiles().length).toBeGreaterThan(0);
    await mock.deleteBook(garden);
    expect(mock.debug.publicFiles()).toEqual([]);
  });

  it('removes the previous custom cover’s files on replace and reset', async () => {
    const { bread } = mock.debug.seedIds;
    const covers = () => mock.debug.filesOf(bread).filter((f) => f.includes('/covers/'));
    expect((await mock.getBook(bread)).coverSource).toBe('none');
    expect((await mock.getBook(bread)).coverUrl).toBeNull();
    await mock.uploadCover(bread, fakeCoverFiles());
    const first = covers();
    expect(first).toHaveLength(3);
    await mock.uploadCover(bread, fakeCoverFiles());
    expect(covers()).toHaveLength(3);
    expect(covers()).not.toEqual(first);
    const reset = await mock.resetCover(bread);
    expect(covers()).toEqual([]);
    expect(reset.coverSource).toBe('none');
  });

  it('uses the parsed first page as the cover after a conversion', async () => {
    const book = await mock.uploadPdf(tinyPdf());
    await vi.waitFor(async () => expect((await mock.getBook(book.id)).status).toBe('completed'));
    const d = await mock.getBook(book.id);
    expect(d.coverSource).toBe('parsed');
    expect(d.coverUrl).toBeTruthy();
  });
});

const env = (globalThis as { process?: { env: Record<string, string | undefined> } }).process?.env ?? {};
if (env.CODEX_CONTRACT_SUPABASE === '1') {
  runContract('supabase', async () => {
    const { createSupabaseBackend } = await import('./supabase');
    return {
      backend: createSupabaseBackend({
        url: env.CODEX_CONTRACT_URL ?? 'http://127.0.0.1:54321',
        anonKey: env.CODEX_CONTRACT_ANON_KEY ?? '',
        parseMode: env.CODEX_CONTRACT_PARSE_MODE === 'hosted' ? 'hosted' : 'local',
        siteUrl: 'http://localhost:5173',
      }),
      email: env.CODEX_CONTRACT_EMAIL ?? '',
      password: env.CODEX_CONTRACT_PASSWORD ?? '',
      bookId: env.CODEX_CONTRACT_BOOK_ID ?? '',
    };
  });
} else {
  describe.skip('CodexBackend contract: supabase (set CODEX_CONTRACT_SUPABASE=1 against a local stack)', () => {
    it('is skipped by default', () => undefined);
  });
}
