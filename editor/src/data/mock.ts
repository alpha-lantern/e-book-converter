/**
 * In-memory CodexBackend for component tests, canvas work and `?mock=1` demo
 * mode. Mirrors the server rules in docs/phase-2/CONTRACTS.md: owner checks,
 * revision-based conflicts, save coalescing and pruning, manifest validation,
 * upload limits and the parse cooldown. Nothing leaves the browser.
 */
import type { CodexManifest } from '@codex/ui/types';
import {
  BackendError,
  type AuthApi,
  type BookDetails,
  type BookStatus,
  type BookSummary,
  type CodexBackend,
  type CoverSource,
  type EditableBookFields,
  type LoadedManifest,
  type PublicationInfo,
  type SaveResult,
  type Session,
  type UploadProgress,
  type VersionInfo,
  type VersionSource,
} from './backend';
import { ASSET_PREFIX_RE, findManifestProblem, IMAGE_SRC_RE } from './manifestRules';
import {
  coverFilesProblem,
  invalidSlugError,
  isPublicationBehind,
  PUBLISH_RATE_LIMIT,
  PUBLISH_RATE_WINDOW_MS,
  slugProblem,
} from './publishRules';
import { breadNotes, convertedManifest, gardenGuide } from './sampleBooks';
import { fileProblemMessage, findFileProblem, sanitizeName, titleFromFileName } from './uploadRules';

import { MOCK_DEMO_USER } from './mockUser';

export { MOCK_DEMO_USER };

export interface MockOptions {
  /** Seed the demo user's sample books (default true). */
  seed?: boolean;
  /** Start signed in as the demo user (default false). */
  signedIn?: boolean;
  /** Delay between simulated parser progress steps (default 1200 ms). */
  parseStepMs?: number;
  /** Delay between simulated upload progress events (default 120 ms). */
  uploadStepMs?: number;
  /** Simulated network latency for every call (default 0). */
  latencyMs?: number;
  /** Per-book re-parse cooldown (default 2 min, as request_parse()). */
  parseCooldownMs?: number;
  /** Save coalescing window (default 15 min, as save_manifest). */
  coalesceMs?: number;
  /** Start the seeded "processing" book's simulated parse (default true). */
  autoProcessSeed?: boolean;
  /** New accounts must confirm their email before signing in (default true). */
  requireEmailConfirmation?: boolean;
  now?: () => number;
}

interface UserRec {
  id: string;
  email: string;
  password: string | null;
  confirmed: boolean;
}

interface BookRec {
  id: string;
  ownerId: string;
  title: string;
  slug: string;
  status: BookStatus;
  statusDetail: string | null;
  errorLog: string | null;
  isPublished: boolean;
  description: string | null;
  author: string | null;
  seoTitle: string | null;
  seoDescription: string | null;
  seoTags: string[];
  enhancerConsent: boolean;
  currentVersion: number | null;
  createdAt: number;
  updatedAt: number;
  /** Simulated parser outcome for this book's next parse. */
  parseOutcome: 'ok' | 'scanned';
  /** 'pN' of the latest parse that produced a cover. */
  parsedCoverPrefix: string | null;
  customCoverId: string | null;
  /** Display URL of the custom cover (object URL in browsers). */
  customCoverUrl: string | null;
  publication: { id: string; version: number; publishedAt: number; path: string } | null;
}

interface VersionRec {
  version: number;
  source: VersionSource;
  baseVersion: number | null;
  assetPrefix: string;
  manifest: CodexManifest;
  revision: number;
  createdBy: string | null;
  createdAt: number;
  updatedAt: number;
}

export interface MockBackend extends CodexBackend {
  /** Test and demo helpers; not part of CodexBackend. */
  debug: {
    /** Simulates a save from another tab: bumps the current revision. */
    touchRevision(bookId: string): void;
    /** Simulates opening the confirmation link a sign-up email contains. */
    confirmEmail(email: string): void;
    /** Simulates landing from a password-reset link: signed in, about to set a password. */
    openResetLink(email: string): void;
    /** Makes the next backend call fail with this code. */
    failNext(code: BackendError['code']): void;
    /**
     * Simulated storage objects of a book ("book_images/<owner>/<book>/pN/x.webp",
     * "raw_pdfs/<owner>/<name>.pdf"), as the Supabase backend would remove them.
     */
    filesOf(bookId: string): string[];
    /** The next deleteBook cannot remove the book's files (Storage error). */
    failFileRemoval(): void;
    /**
     * Simulated objects of the public `published` bucket
     * ("published/<book>/<publication>/assets/x.webp", ".../cover.webp").
     */
    publicFiles(): string[];
    /** The frozen manifest of the book's publication, or null. */
    publishedManifest(bookId: string): CodexManifest | null;
    /**
     * Stores `manifest` as a new parse version without validation (it becomes
     * current), as an older parser could have produced it. Returns its number.
     */
    addParseVersion(bookId: string, manifest: CodexManifest): number;
    /** Ids of the demo user's seeded books. */
    seedIds: { garden: string; bread: string; scanned: string; processing: string };
    /** Stops all timers. */
    dispose(): void;
  };
}

const PARSE_STEPS = ['Queued', 'Downloading the PDF', 'Reading pages', 'Running OCR', 'Building the book layout', 'Saving'];
const DAILY_PARSE_CAP = 20;
const KEEP_EDIT_VERSIONS = 20;

const clone = <T,>(v: T): T => structuredClone(v);

export function createMockBackend(options: MockOptions = {}): MockBackend {
  const opts = {
    seed: true,
    signedIn: false,
    parseStepMs: 1200,
    uploadStepMs: 120,
    latencyMs: 0,
    parseCooldownMs: 120_000,
    coalesceMs: 15 * 60_000,
    autoProcessSeed: true,
    requireEmailConfirmation: true,
    now: () => Date.now(),
    ...options,
  };
  const now = opts.now;
  const iso = (t: number) => new Date(t).toISOString();

  const users = new Map<string, UserRec>();
  const books = new Map<string, BookRec>();
  const versions = new Map<string, VersionRec[]>();
  const parseLog: { userId: string; bookId: string; at: number }[] = [];
  const timers = new Set<ReturnType<typeof setTimeout>>();
  const bookListeners = new Set<(b: BookSummary) => void>();
  const sessionListeners = new Set<(s: Session | null) => void>();
  let session: Session | null = null;
  let revisionSeq = 1000;
  let pendingFailure: BackendError['code'] | null = null;
  let failFileRemoval = false;
  const files = new Map<string, Set<string>>();
  const publicFiles = new Set<string>();
  const publishedManifests = new Map<string, CodexManifest>();
  const publishLog: { userId: string; at: number }[] = [];
  const removeFiles = (bookId: string, paths: string[]) => {
    const set = files.get(bookId);
    if (set) for (const p of paths) set.delete(p);
  };
  const addFiles = (b: BookRec, paths: string[]) => {
    const set = files.get(b.id) ?? new Set<string>();
    for (const p of paths) set.add(p);
    files.set(b.id, set);
  };
  /** Stands in for the parser's image upload to book_images/<owner>/<book>/<prefix>/. */
  const addImages = (b: BookRec, prefix: string, manifest: CodexManifest) =>
    addFiles(
      b,
      (manifest.blocks ?? []).flatMap((x) => {
        const m = typeof x.src === 'string' ? IMAGE_SRC_RE.exec(x.src) : null;
        return m ? [`book_images/${b.ownerId}/${b.id}/${prefix}/${m[1]}.${m[2]}`] : [];
      }),
    );

  const later = (ms: number, fn: () => void) => {
    const t = setTimeout(() => {
      timers.delete(t);
      fn();
    }, ms);
    timers.add(t);
  };

  async function enter(): Promise<void> {
    if (opts.latencyMs > 0) await new Promise((r) => later(opts.latencyMs, () => r(undefined)));
    else await Promise.resolve();
    if (pendingFailure) {
      const code = pendingFailure;
      pendingFailure = null;
      throw new BackendError(code, `Simulated ${code}`);
    }
  }

  function requireUser(): Session {
    if (!session) throw new BackendError('not_authenticated', 'Sign in to continue.');
    return session;
  }

  function ownBook(bookId: string): BookRec {
    const user = requireUser();
    const book = books.get(bookId);
    if (!book || book.ownerId !== user.userId) throw new BackendError('not_found', 'Book not found.');
    return book;
  }

  /** Changes to the book row always move updated_at forward (as the DB trigger does). */
  function touch(b: BookRec) {
    b.updatedAt = Math.max(now(), b.updatedAt + 1);
  }

  function coverSourceOf(b: BookRec): CoverSource {
    return b.customCoverId ? 'custom' : b.parsedCoverPrefix ? 'parsed' : 'none';
  }

  function coverUrlOf(b: BookRec): string | null {
    if (b.customCoverId) return b.customCoverUrl ?? coverImage('Custom cover');
    if (b.parsedCoverPrefix) return coverImage(b.title);
    return null;
  }

  function publicationOf(b: BookRec): PublicationInfo | null {
    const p = b.publication;
    if (!p || !b.isPublished) return null;
    const info = { id: p.id, version: p.version, publishedAt: iso(p.publishedAt), path: p.path };
    return { ...info, isBehind: isPublicationBehind(info, { currentVersion: b.currentVersion, updatedAt: iso(b.updatedAt) }) };
  }

  function summary(b: BookRec): BookSummary {
    return {
      id: b.id,
      title: b.title,
      slug: b.slug,
      status: b.status,
      statusDetail: b.statusDetail,
      errorMessage: b.status === 'failed' ? b.errorLog : null,
      isPublished: b.isPublished,
      currentVersion: b.currentVersion,
      updatedAt: iso(b.updatedAt),
      coverUrl: coverUrlOf(b),
    };
  }

  function details(b: BookRec): BookDetails {
    return {
      ...summary(b),
      description: b.description,
      author: b.author,
      seoTitle: b.seoTitle,
      seoDescription: b.seoDescription,
      seoTags: [...b.seoTags],
      enhancerConsent: b.enhancerConsent,
      coverSource: coverSourceOf(b),
      publication: publicationOf(b),
    };
  }

  function emit(b: BookRec) {
    if (!session || session.userId !== b.ownerId) return;
    const s = summary(b);
    for (const cb of bookListeners) cb(s);
  }

  function setSession(next: Session | null) {
    session = next;
    for (const cb of sessionListeners) cb(next);
  }

  function currentOf(b: BookRec): VersionRec {
    const v = (versions.get(b.id) ?? []).find((x) => x.version === b.currentVersion);
    if (!v) throw new BackendError('not_found', 'This book has no converted version yet.');
    return v;
  }

  function addVersion(b: BookRec, rec: Omit<VersionRec, 'version' | 'revision' | 'createdAt' | 'updatedAt'>): VersionRec {
    const list = versions.get(b.id) ?? [];
    const version = list.reduce((m, v) => Math.max(m, v.version), 0) + 1;
    const t = now();
    const full: VersionRec = { ...rec, version, revision: ++revisionSeq, createdAt: t, updatedAt: t };
    list.push(full);
    versions.set(b.id, list);
    b.currentVersion = version;
    b.updatedAt = t;
    return full;
  }

  function prune(bookId: string) {
    const list = versions.get(bookId) ?? [];
    const edits = list.filter((v) => v.source !== 'parse').sort((a, b) => b.version - a.version);
    const drop = new Set(edits.slice(KEEP_EDIT_VERSIONS).map((v) => v.version));
    if (drop.size) versions.set(bookId, list.filter((v) => !drop.has(v.version)));
  }

  function createBook(ownerId: string, init: Partial<BookRec> & { title: string }): BookRec {
    const t = now();
    const rec: BookRec = {
      id: crypto.randomUUID(),
      ownerId,
      slug: `${sanitizeName(init.title)}-${t}`,
      status: 'processing',
      statusDetail: null,
      errorLog: null,
      isPublished: false,
      description: null,
      author: null,
      seoTitle: null,
      seoDescription: null,
      seoTags: [],
      enhancerConsent: false,
      currentVersion: null,
      createdAt: t,
      updatedAt: t,
      parseOutcome: 'ok',
      parsedCoverPrefix: null,
      customCoverId: null,
      customCoverUrl: null,
      publication: null,
      ...init,
    };
    books.set(rec.id, rec);
    return rec;
  }

  function runParse(b: BookRec) {
    b.status = 'processing';
    b.errorLog = null;
    let step = 0;
    const next = () => {
      if (!books.has(b.id)) return; // deleted meanwhile
      if (step < PARSE_STEPS.length) {
        b.statusDetail = PARSE_STEPS[step++];
        b.updatedAt = now();
        emit(b);
        later(opts.parseStepMs, next);
        return;
      }
      b.statusDetail = null;
      if (b.parseOutcome === 'scanned') {
        b.status = 'failed';
        b.errorLog = 'ocr_no_text: OCR found no text on pages 1-4';
      } else {
        const list = versions.get(b.id) ?? [];
        const n = list.reduce((m, v) => Math.max(m, v.version), 0) + 1;
        const manifest = convertedManifest(b.title);
        addImages(b, `p${n}`, manifest);
        // The parser renders page 1 as the cover (CONTRACTS section 4).
        addFiles(b, coverFileNames(`book_images/${b.ownerId}/${b.id}/p${n}/cover`));
        b.parsedCoverPrefix = `p${n}`;
        addVersion(b, {
          source: 'parse',
          baseVersion: null,
          assetPrefix: `p${n}`,
          manifest,
          createdBy: null,
        });
        b.status = 'completed';
      }
      b.updatedAt = now();
      emit(b);
    };
    next();
  }

  /** take_publish_slot: every attempt counts, successful or not. */
  function takePublishSlot(userId: string) {
    const t = now();
    const recent = publishLog.filter((x) => x.userId === userId && x.at > t - PUBLISH_RATE_WINDOW_MS).length;
    if (recent >= PUBLISH_RATE_LIMIT) {
      throw new BackendError('rate_limited', 'rate_limited', 'You published or unpublished too often in the last hour. Try again later.');
    }
    publishLog.push({ userId, at: t });
  }

  function dropPublicFiles(bookId: string, publicationId: string) {
    const prefix = `published/${bookId}/${publicationId}/`;
    for (const f of [...publicFiles]) if (f.startsWith(prefix)) publicFiles.delete(f);
  }

  /** clear_publication, then the public files (publish-book, unpublish). */
  function clearPublication(b: BookRec) {
    const prev = b.publication;
    b.publication = null;
    b.isPublished = false;
    publishedManifests.delete(b.id);
    touch(b);
    if (prev) dropPublicFiles(b.id, prev.id);
  }

  // ---- seed ---------------------------------------------------------------
  const demo: UserRec = { id: '00000000-0000-4000-8000-00000000d3a0', email: MOCK_DEMO_USER.email, password: MOCK_DEMO_USER.password, confirmed: true };
  users.set(demo.email, demo);
  const seedIds = { garden: '', bread: '', scanned: '', processing: '' };
  if (opts.seed) {
    const day = 86_400_000;
    const garden = createBook(demo.id, {
      title: 'A Field Guide to Quiet Gardens',
      status: 'completed',
      author: 'Mara Ellison',
      description: 'Small, low-effort gardens for balconies, yards and shared courtyards.',
      seoTags: ['gardening', 'balcony'],
      createdAt: now() - 3 * day,
    });
    addVersion(garden, { source: 'parse', baseVersion: null, assetPrefix: 'p1', manifest: gardenGuide(), createdBy: null });
    addImages(garden, 'p1', gardenGuide());
    addFiles(garden, coverFileNames(`book_images/${demo.id}/${garden.id}/p1/cover`));
    garden.parsedCoverPrefix = 'p1';
    const firstEdit = gardenGuide();
    firstEdit.blocks![1] = { ...firstEdit.blocks![1], content: 'A quiet garden asks for **very little** and gives back a place to *slow down*.' };
    const v2 = addVersion(garden, { source: 'edit', baseVersion: 1, assetPrefix: 'p1', manifest: firstEdit, createdBy: demo.id });
    v2.createdAt = v2.updatedAt = now() - 2 * day;
    garden.updatedAt = now() - 2 * day;

    const bread = createBook(demo.id, { title: 'Weeknight Bread Notes', status: 'completed', author: 'Tomas Reyes' });
    addVersion(bread, { source: 'parse', baseVersion: null, assetPrefix: 'p1', manifest: breadNotes(), createdBy: null });
    addImages(bread, 'p1', breadNotes());
    bread.updatedAt = now() - day;

    const scanned = createBook(demo.id, {
      title: 'Scanned Parish Newsletter',
      status: 'failed',
      errorLog: 'ocr_no_text: OCR found no text on pages 1-4',
      parseOutcome: 'scanned',
    });
    const processing = createBook(demo.id, { title: 'Harbour Lights (draft)', status: 'processing', statusDetail: 'Queued' });
    Object.assign(seedIds, { garden: garden.id, bread: bread.id, scanned: scanned.id, processing: processing.id });
    if (opts.autoProcessSeed) later(opts.parseStepMs, () => runParse(processing));
  }
  if (opts.signedIn) session = { userId: demo.id, email: demo.email };

  // ---- auth ---------------------------------------------------------------
  const auth: AuthApi = {
    async getSession() {
      await enter();
      return session ? { ...session } : null;
    },
    onSessionChange(cb) {
      sessionListeners.add(cb);
      return () => sessionListeners.delete(cb);
    },
    async signIn(email, password) {
      await enter();
      const u = users.get(email.trim().toLowerCase());
      if (!u || u.password === null || u.password !== password) {
        throw new BackendError('not_authenticated', 'Invalid email or password.');
      }
      if (!u.confirmed) {
        throw new BackendError('not_authenticated', 'Email not confirmed.', 'Confirm your email address first: open the link we sent you.');
      }
      const s = { userId: u.id, email: u.email };
      setSession(s);
      return { ...s };
    },
    async signUp(email, password) {
      await enter();
      const key = email.trim().toLowerCase();
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(key)) {
        throw new BackendError('unknown', 'Invalid email', 'Enter a valid email address.');
      }
      if (password.length < 10) throw new BackendError('unknown', 'Weak password', 'Use at least 10 characters.');
      // An existing address gets the same answer as a new one (no account probing).
      if (users.has(key)) return 'confirm_email';
      const u: UserRec = { id: crypto.randomUUID(), email: key, password, confirmed: !opts.requireEmailConfirmation };
      users.set(key, u);
      if (!u.confirmed) return 'confirm_email';
      const s = { userId: u.id, email: u.email };
      setSession(s);
      return { ...s };
    },
    async signOut() {
      await enter();
      setSession(null);
    },
    async sendPasswordReset() {
      // Same answer whether or not the address exists (no account probing).
      await enter();
    },
    async setPassword(newPassword) {
      await enter();
      const s = requireUser();
      if (newPassword.length < 10) throw new BackendError('unknown', 'Password too short', 'Use at least 10 characters.');
      const u = [...users.values()].find((x) => x.id === s.userId);
      if (u) u.password = newPassword;
    },
  };

  // ---- backend --------------------------------------------------------------
  const backend: MockBackend = {
    auth,

    async listBooks() {
      await enter();
      const user = requireUser();
      return [...books.values()]
        .filter((b) => b.ownerId === user.userId)
        .sort((a, b) => b.createdAt - a.createdAt)
        .map(summary);
    },

    subscribeBooks(cb) {
      bookListeners.add(cb);
      return () => {
        bookListeners.delete(cb);
      };
    },

    async getBook(bookId) {
      await enter();
      return details(ownBook(bookId));
    },

    async updateBook(bookId, fields: EditableBookFields) {
      await enter();
      const b = ownBook(bookId);
      if (fields.slug !== undefined && fields.slug !== b.slug) {
        const problem = slugProblem(fields.slug);
        if (problem) throw invalidSlugError(problem);
        if (b.isPublished) {
          throw new BackendError('not_allowed', 'not_allowed', 'Unpublish the book before changing its address.');
        }
        if ([...books.values()].some((x) => x.id !== b.id && x.slug === fields.slug)) {
          throw new BackendError('slug_taken', 'slug_taken', 'Another book already uses this address.');
        }
      }
      if (fields.slug !== undefined) b.slug = fields.slug;
      if (fields.title !== undefined) b.title = fields.title;
      if (fields.description !== undefined) b.description = fields.description;
      if (fields.author !== undefined) b.author = fields.author;
      if (fields.seoTitle !== undefined) b.seoTitle = fields.seoTitle;
      if (fields.seoDescription !== undefined) b.seoDescription = fields.seoDescription;
      if (fields.seoTags !== undefined) b.seoTags = [...fields.seoTags];
      if (fields.enhancerConsent !== undefined) b.enhancerConsent = fields.enhancerConsent;
      touch(b);
      emit(b);
      return details(b);
    },

    async deleteBook(bookId) {
      await enter();
      const user = requireUser();
      const book = ownBook(bookId);
      // As supabase.ts: a published book is unpublished first, so its public
      // files go too (they are outside the book's folder).
      if (book.isPublished) {
        try {
          takePublishSlot(user.userId);
        } catch {
          throw new BackendError(
            'rate_limited',
            'unpublish_failed',
            'This book is published, and Codex could not take it down: you published or unpublished too often in the last hour. The book was kept. Try again later.',
          );
        }
        clearPublication(book);
      }
      // Then files, row last; on a storage failure the book stays so the user can retry.
      if (failFileRemoval) {
        failFileRemoval = false;
        throw new BackendError(
          'unknown',
          'delete_files_failed',
          'Codex could not remove all of this book’s files, so the book was kept. Try deleting it again.',
        );
      }
      files.delete(bookId);
      if (book.customCoverUrl) revokeUrl(book.customCoverUrl);
      books.delete(bookId);
      versions.delete(bookId);
    },

    async uploadPdf(file: File, onProgress?: (p: UploadProgress) => void) {
      await enter();
      const user = requireUser();
      const problem = await findFileProblem(file);
      if (problem) throw new BackendError('invalid_file', problem, fileProblemMessage(problem));
      const total = file.size;
      for (let i = 1; i <= 5; i++) {
        await new Promise((r) => later(opts.uploadStepMs, () => r(undefined)));
        onProgress?.({ loaded: Math.round((total * i) / 5), total });
      }
      const b = createBook(user.userId, {
        title: titleFromFileName(file.name),
        statusDetail: 'Queued',
        parseOutcome: /scan/i.test(file.name) ? 'scanned' : 'ok',
      });
      addFiles(b, [`raw_pdfs/${user.userId}/${sanitizeName(file.name)}_${b.id}.pdf`]);
      parseLog.push({ userId: user.userId, bookId: b.id, at: now() });
      emit(b);
      later(opts.parseStepMs, () => runParse(b));
      return summary(b);
    },

    async requestParse(bookId) {
      await enter();
      const user = requireUser();
      const b = ownBook(bookId);
      const t = now();
      const lastForBook = parseLog.filter((p) => p.bookId === bookId).reduce((m, p) => Math.max(m, p.at), -Infinity);
      const today = parseLog.filter((p) => p.userId === user.userId && p.at > t - 86_400_000).length;
      if (t - lastForBook < opts.parseCooldownMs || today >= DAILY_PARSE_CAP) {
        throw new BackendError('rate_limited', 'Too many requests, try again later.');
      }
      parseLog.push({ userId: user.userId, bookId, at: t });
      b.status = 'processing';
      b.errorLog = null;
      b.statusDetail = 'Queued';
      b.updatedAt = t;
      emit(b);
      later(opts.parseStepMs, () => runParse(b));
    },

    async listVersions(bookId): Promise<VersionInfo[]> {
      await enter();
      const b = ownBook(bookId);
      return (versions.get(bookId) ?? [])
        .slice()
        .sort((a, c) => c.version - a.version)
        .map((v) => ({
          version: v.version,
          source: v.source,
          baseVersion: v.baseVersion,
          createdAt: iso(v.createdAt),
          updatedAt: iso(v.updatedAt),
          isCurrent: v.version === b.currentVersion,
        }));
    },

    async getManifest(bookId, version): Promise<LoadedManifest> {
      await enter();
      const b = ownBook(bookId);
      const v =
        version === undefined ? currentOf(b) : (versions.get(bookId) ?? []).find((x) => x.version === version);
      if (!v) throw new BackendError('not_found', 'Version not found.');
      return { version: v.version, revision: v.revision, assetPrefix: v.assetPrefix, manifest: clone(v.manifest) };
    },

    async saveManifest(bookId, baseRevision, manifest): Promise<SaveResult> {
      await enter();
      const user = requireUser();
      const b = ownBook(bookId);
      const cur = currentOf(b);
      if (cur.revision !== baseRevision) {
        throw new BackendError('version_conflict', 'This book was changed somewhere else.');
      }
      const problem = findManifestProblem(manifest);
      if (problem) throw new BackendError('invalid_manifest', 'The book could not be saved.', problem);
      const t = now();
      // Never coalesce into the version frozen in the publication (BACKEND.md).
      const frozen = b.publication?.version === cur.version;
      if (cur.source === 'edit' && cur.createdBy === user.userId && t - cur.updatedAt < opts.coalesceMs && !frozen) {
        cur.manifest = clone(manifest);
        cur.revision = ++revisionSeq;
        cur.updatedAt = t;
        touch(b);
        return { version: cur.version, revision: cur.revision };
      }
      const v = addVersion(b, {
        source: 'edit',
        baseVersion: cur.version,
        assetPrefix: cur.assetPrefix,
        manifest: clone(manifest),
        createdBy: user.userId,
      });
      prune(bookId);
      return { version: v.version, revision: v.revision };
    },

    async restoreVersion(bookId, version, baseRevision): Promise<SaveResult> {
      await enter();
      const user = requireUser();
      const b = ownBook(bookId);
      const cur = currentOf(b);
      const target = (versions.get(bookId) ?? []).find((x) => x.version === version);
      if (!target) throw new BackendError('not_found', 'Version not found.');
      if (cur.revision !== baseRevision) {
        throw new BackendError('version_conflict', 'This book was changed somewhere else.');
      }
      // Same checks as saveManifest (restore_version re-validates since 20261218000000).
      const problem = findManifestProblem(target.manifest);
      if (problem) throw new BackendError('invalid_manifest', 'The version could not be restored.', problem);
      const v = addVersion(b, {
        source: 'revert',
        baseVersion: cur.version,
        assetPrefix: target.assetPrefix,
        manifest: clone(target.manifest),
        createdBy: user.userId,
      });
      prune(bookId);
      return { version: v.version, revision: v.revision };
    },

    async resolveImageUrls(bookId, assetPrefix, srcs) {
      await enter();
      ownBook(bookId);
      if (!ASSET_PREFIX_RE.test(assetPrefix)) return {};
      const out: Record<string, string> = {};
      for (const src of srcs) {
        const m = IMAGE_SRC_RE.exec(src);
        if (m) out[src] = placeholderImage(m[1]);
      }
      return out;
    },

    // Publishing follows the publish-book function (docs/phase-3/BACKEND.md):
    // body checks, ownership, rate limit, then the frozen copy.
    async publish(bookId, publishOpts) {
      await enter();
      const user = requireUser();
      if (publishOpts?.confirmRights !== true) {
        throw new BackendError('not_allowed', 'not_allowed', 'Confirm that you have the rights to publish this book.');
      }
      const b = ownBook(bookId);
      takePublishSlot(user.userId);
      if (b.currentVersion === null) {
        throw new BackendError('not_allowed', 'not_allowed', 'This book has no converted version yet.');
      }
      const cur = currentOf(b);
      const problem = findManifestProblem(cur.manifest);
      if (problem) throw new BackendError('invalid_manifest', 'invalid_manifest', problem);

      const frozen = clone(cur.manifest);
      frozen.blocks = (frozen.blocks ?? []).filter((x) => x.properties?.hidden !== true);
      // record_publication merges the book's settings into meta.
      frozen.meta = { ...frozen.meta, title: b.title };
      if (b.author) frozen.meta.author = b.author;
      if (b.description) frozen.meta.description = b.description;
      const id = crypto.randomUUID();
      const target = `published/${b.id}/${id}`;
      for (const block of frozen.blocks) {
        const m = typeof block.src === 'string' ? IMAGE_SRC_RE.exec(block.src) : null;
        if (m) publicFiles.add(`${target}/assets/${m[1]}.${m[2]}`);
      }
      if (coverSourceOf(b) !== 'none') for (const f of coverFileNames(`${target}/cover`)) publicFiles.add(f);

      const prev = b.publication;
      const t = now();
      b.publication = { id, version: cur.version, publishedAt: t, path: `/b/${b.slug}` };
      b.isPublished = true;
      // record_publication updates the books row in the same transaction.
      b.updatedAt = t;
      publishedManifests.set(b.id, frozen);
      if (prev) dropPublicFiles(b.id, prev.id);
      emit(b);
      return publicationOf(b)!;
    },

    async unpublish(bookId) {
      await enter();
      const user = requireUser();
      const b = ownBook(bookId);
      takePublishSlot(user.userId);
      if (!b.publication) return;
      clearPublication(b);
      emit(b);
    },

    async uploadCover(bookId, coverFiles) {
      await enter();
      const problem = coverFilesProblem(coverFiles);
      if (problem) throw new BackendError('invalid_file', 'invalid_cover', problem);
      const b = ownBook(bookId);
      const id = crypto.randomUUID();
      const old = b.customCoverId;
      const oldUrl = b.customCoverUrl;
      addFiles(b, coverFileNames(`book_images/${b.ownerId}/${b.id}/covers/${id}`));
      b.customCoverId = id;
      b.customCoverUrl = objectUrl(coverFiles.image);
      if (old) removeFiles(b.id, coverFileNames(`book_images/${b.ownerId}/${b.id}/covers/${old}`));
      if (oldUrl) revokeUrl(oldUrl);
      touch(b);
      emit(b);
      return details(b);
    },

    async resetCover(bookId) {
      await enter();
      const b = ownBook(bookId);
      if (b.customCoverId) {
        removeFiles(b.id, coverFileNames(`book_images/${b.ownerId}/${b.id}/covers/${b.customCoverId}`));
        if (b.customCoverUrl) revokeUrl(b.customCoverUrl);
        b.customCoverId = null;
        b.customCoverUrl = null;
        touch(b);
        emit(b);
      }
      return details(b);
    },

    debug: {
      touchRevision(bookId) {
        const b = books.get(bookId);
        if (b) currentOf(b).revision = ++revisionSeq;
      },
      confirmEmail(email) {
        const u = users.get(email.trim().toLowerCase());
        if (u) u.confirmed = true;
      },
      openResetLink(email) {
        const u = users.get(email.trim().toLowerCase());
        if (u) setSession({ userId: u.id, email: u.email });
      },
      failNext(code) {
        pendingFailure = code;
      },
      addParseVersion(bookId, manifest) {
        const b = books.get(bookId);
        if (!b) throw new Error(`unknown book ${bookId}`);
        const version = (versions.get(bookId) ?? []).reduce((m, v) => Math.max(m, v.version), 0) + 1;
        return addVersion(b, {
          source: 'parse',
          baseVersion: null,
          assetPrefix: `p${version}`,
          manifest: clone(manifest),
          createdBy: null,
        }).version;
      },
      filesOf(bookId) {
        return [...(files.get(bookId) ?? [])].sort();
      },
      failFileRemoval() {
        failFileRemoval = true;
      },
      publicFiles() {
        return [...publicFiles].sort();
      },
      publishedManifest(bookId) {
        const m = publishedManifests.get(bookId);
        return m ? clone(m) : null;
      },
      seedIds,
      dispose() {
        for (const t of timers) clearTimeout(t);
        timers.clear();
        bookListeners.clear();
        sessionListeners.clear();
      },
    },
  };
  return backend;
}

/** The three files of a cover: `<base>.webp`, `<base>-192.png`, `<base>-512.png` (CONTRACTS section 2). */
function coverFileNames(base: string): string[] {
  return [`${base}.webp`, `${base}-192.png`, `${base}-512.png`];
}

function objectUrl(blob: Blob): string | null {
  try {
    return typeof URL.createObjectURL === 'function' ? URL.createObjectURL(blob) : null;
  } catch {
    return null;
  }
}

function revokeUrl(url: string) {
  try {
    if (url.startsWith('blob:')) URL.revokeObjectURL(url);
  } catch {
    // Not available (tests).
  }
}

/** A plain portrait cover with the label, for demo mode. */
function coverImage(label: string): string {
  const safe = label.replace(/[^A-Za-z0-9 ,.'’()-]/g, '').slice(0, 40);
  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" width="480" height="640" viewBox="0 0 480 640">` +
    `<rect width="480" height="640" fill="#1e293b"/><rect x="32" y="32" width="416" height="576" fill="none" stroke="#cbd5e1" stroke-width="2"/>` +
    `<text x="240" y="320" font-family="serif" font-size="28" text-anchor="middle" fill="#f8fafc">${safe}</text></svg>`;
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}

function placeholderImage(label: string): string {
  const safe = label.replace(/[^A-Za-z0-9_-]/g, '');
  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" width="600" height="400" viewBox="0 0 600 400">` +
    `<rect width="600" height="400" fill="#e2e8f0"/>` +
    `<text x="300" y="210" font-family="sans-serif" font-size="28" text-anchor="middle" fill="#334155">${safe}</text></svg>`;
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}
