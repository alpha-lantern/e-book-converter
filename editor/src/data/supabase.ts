/**
 * CodexBackend on Supabase. Table, RPC and bucket names follow
 * docs/phase-2/CONTRACTS.md section 3; upload naming satisfies
 * books_guard_insert() and the raw_pdfs storage policies
 * (supabase/migrations/20261215000000_security_hardening.sql).
 */
import { createClient, type RealtimeChannel, type SupabaseClient } from '@supabase/supabase-js';
import type { CodexManifest } from '@codex/ui/types';
import type { ParseMode } from '../config';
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
import { ASSET_PREFIX_RE, IMAGE_SRC_RE } from './manifestRules';
import { safeErrorLog } from './messages';
import { coverFilesProblem, invalidSlugError, isPublicationBehind, slugProblem } from './publishRules';
import { fromAuthError, fromFunctionError, fromHttpStatus, fromPostgrestError, isNetworkError } from './supabaseErrors';
import { fileProblemMessage, findFileProblem, sanitizeName, titleFromFileName } from './uploadRules';

export interface SupabaseBackendOptions {
  url: string;
  anonKey: string;
  /** hosted: trigger-parser edge function; local: request_parse() RPC for `./dev worker`. */
  parseMode: ParseMode;
  /** Absolute URL of the app's root, for email links (default: window.location.origin). */
  siteUrl?: string;
}

const RAW_PDFS = 'raw_pdfs';
const BOOK_IMAGES = 'book_images';
const SIGNED_URL_TTL_S = 3600;

const SUMMARY_COLS =
  'id, owner_id, title, slug, status, status_detail, error_log, is_published, current_version, updated_at, parsed_cover_prefix, custom_cover_id, current_publication';
const DETAIL_COLS = `${SUMMARY_COLS}, description, author, seo_title, seo_description, seo_tags, enhancer_consent`;

interface BookRow {
  id: string;
  owner_id?: string | null;
  title: string;
  slug: string;
  status: BookStatus;
  status_detail?: string | null;
  error_log: string | null;
  is_published: boolean | null;
  current_version?: number | null;
  updated_at: string;
  description?: string | null;
  author?: string | null;
  seo_title?: string | null;
  seo_description?: string | null;
  seo_tags?: string[] | null;
  enhancer_consent?: boolean | null;
  parsed_cover_prefix?: string | null;
  custom_cover_id?: string | null;
  current_publication?: string | null;
}

export function toSummary(r: BookRow, coverUrl: string | null = null): BookSummary {
  return {
    id: r.id,
    title: r.title,
    slug: r.slug,
    status: r.status,
    statusDetail: r.status === 'processing' ? (r.status_detail ?? null) : null,
    errorMessage: r.status === 'failed' ? safeErrorLog(r.error_log) : null,
    isPublished: Boolean(r.is_published),
    currentVersion: r.current_version ?? null,
    updatedAt: r.updated_at,
    coverUrl,
  };
}

export function coverSourceOf(r: Pick<BookRow, 'custom_cover_id' | 'parsed_cover_prefix'>): CoverSource {
  if (r.custom_cover_id) return 'custom';
  if (r.parsed_cover_prefix) return 'parsed';
  return 'none';
}

/**
 * book_images path of the book's effective cover (CONTRACTS section 4): the
 * custom one if set, else the parsed first page, else null. Every part is
 * re-checked, so a row can never point a signed URL outside its own folder.
 */
export function coverPathOf(r: Pick<BookRow, 'id' | 'owner_id' | 'custom_cover_id' | 'parsed_cover_prefix'>): string | null {
  const owner = r.owner_id;
  if (!owner || !UUID_RE.test(owner) || !UUID_RE.test(r.id)) return null;
  if (r.custom_cover_id) {
    return UUID_RE.test(r.custom_cover_id) ? `${owner}/${r.id}/covers/${r.custom_cover_id}.webp` : null;
  }
  if (r.parsed_cover_prefix && ASSET_PREFIX_RE.test(r.parsed_cover_prefix)) {
    return `${owner}/${r.id}/${r.parsed_cover_prefix}/cover.webp`;
  }
  return null;
}

/** The three files of a custom cover (book_images, owner INSERT policy). */
export function customCoverPaths(owner: string, bookId: string, coverId: string): [string, string, string] {
  const base = `${owner}/${bookId}/covers/${coverId}`;
  return [`${base}.webp`, `${base}-192.png`, `${base}-512.png`];
}

function toDetails(r: BookRow, extras: { coverUrl: string | null; publication: PublicationInfo | null }): BookDetails {
  return {
    ...toSummary(r, extras.coverUrl),
    description: r.description ?? null,
    author: r.author ?? null,
    seoTitle: r.seo_title ?? null,
    seoDescription: r.seo_description ?? null,
    seoTags: r.seo_tags ?? [],
    enhancerConsent: Boolean(r.enhancer_consent),
    coverSource: coverSourceOf(r),
    publication: extras.publication,
  };
}

/** Object path of a book's PDF from books.original_pdf_url (getPublicUrl() form). */
export function storagePathFromPdfUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  const marker = `/storage/v1/object/public/${RAW_PDFS}/`;
  const i = url.indexOf(marker);
  if (i < 0) return null;
  let path: string;
  try {
    path = decodeURIComponent(url.slice(i + marker.length).split(/[?#]/, 1)[0]);
  } catch {
    return null;
  }
  // Checked after decoding, so "%2e%2e" cannot smuggle a parent segment in.
  if (!path || path.startsWith('/') || path.split('/').some((seg) => seg === '..' || seg === '.' || seg === '')) return null;
  return path;
}

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
/** Signed cover URLs are reused until this long before they expire. */
const COVER_URL_REUSE_MARGIN_MS = 10 * 60_000;

/** The subset of a supabase-js storage bucket that removeFolder needs. */
export interface StorageBucketLike {
  list(
    path: string,
    options: { limit: number; offset: number; sortBy: { column: string; order: string } },
  ): PromiseLike<{ data: Array<{ name: string; id: string | null }> | null; error: unknown }>;
  remove(paths: string[]): PromiseLike<{ data: unknown; error: unknown }>;
}

const LIST_PAGE = 1000;
const REMOVE_BATCH = 1000;
const MAX_FOLDER_DEPTH = 4;

/** Every object path under `prefix` (no trailing slash), nested folders included. */
export async function listFolder(bucket: StorageBucketLike, prefix: string, depth = 0): Promise<string[]> {
  const out: string[] = [];
  for (let offset = 0; ; offset += LIST_PAGE) {
    const { data, error } = await bucket.list(prefix, { limit: LIST_PAGE, offset, sortBy: { column: 'name', order: 'asc' } });
    if (error) throw error;
    const items = data ?? [];
    for (const item of items) {
      if (!item.name || item.name === '.' || item.name === '..' || item.name.includes('/')) continue;
      const path = `${prefix}/${item.name}`;
      // Storage lists folders as entries without an id.
      if (item.id == null) {
        if (depth < MAX_FOLDER_DEPTH) out.push(...(await listFolder(bucket, path, depth + 1)));
      } else {
        out.push(path);
      }
    }
    if (items.length < LIST_PAGE) return out;
  }
}

/**
 * Removes every object under `prefix` through the Storage API (SQL deletes on
 * storage.objects are refused). Throws when anything is left afterwards, so
 * the caller can keep the database row and let the user retry: a later call
 * picks up where this one stopped.
 */
export async function removeFolder(bucket: StorageBucketLike, prefix: string): Promise<void> {
  const paths = await listFolder(bucket, prefix);
  for (let i = 0; i < paths.length; i += REMOVE_BATCH) {
    const { error } = await bucket.remove(paths.slice(i, i + REMOVE_BATCH));
    if (error) throw error;
  }
  // remove() skips objects the caller may not delete without an error, so check.
  if (paths.length > 0 && (await listFolder(bucket, prefix)).length > 0) {
    throw new Error('storage objects left after remove');
  }
}

function fileRemovalError(err: unknown): BackendError {
  return new BackendError(
    isNetworkError(err) ? 'network' : 'unknown',
    'delete_files_failed',
    'Codex could not remove all of this book’s files, so the book was kept. Try deleting it again.',
  );
}

export function createSupabaseBackend(opts: SupabaseBackendOptions): CodexBackend {
  const client: SupabaseClient = createClient(opts.url, opts.anonKey, {
    auth: { persistSession: true, autoRefreshToken: true, detectSessionInUrl: true },
  });
  const siteUrl = (opts.siteUrl ?? window.location.origin).replace(/\/$/, '');

  async function currentSession() {
    const { data, error } = await client.auth.getSession();
    if (error) throw fromAuthError(error);
    if (!data.session) throw new BackendError('not_authenticated', 'Sign in to continue.');
    return data.session;
  }

  /** Runs a query, mapping thrown and returned errors. */
  async function q<T>(run: () => PromiseLike<{ data: T; error: unknown }>): Promise<T> {
    let res: { data: T; error: unknown };
    try {
      res = await run();
    } catch (err) {
      throw fromPostgrestError(err);
    }
    if (res.error) throw fromPostgrestError(res.error);
    return res.data;
  }

  async function ownBookRow(bookId: string, cols: string): Promise<BookRow & { original_pdf_url?: string | null }> {
    const session = await currentSession();
    const row = await q(() =>
      client.from('books').select(cols).eq('id', bookId).eq('owner_id', session.user.id).maybeSingle(),
    );
    if (!row) throw new BackendError('not_found', 'Book not found.');
    return row as unknown as BookRow & { original_pdf_url?: string | null };
  }

  // Cover paths are unique per parse version or custom upload, so a signed URL
  // stays right for its path; reusing it saves a Storage call per refresh.
  const coverUrlCache = new Map<string, { url: string; expires: number }>();

  /** Signed URLs for cover paths, batched. Covers are optional: failures give no URL. */
  async function signCovers(paths: Array<string | null>): Promise<Map<string, string>> {
    const out = new Map<string, string>();
    const t = Date.now();
    const missing: string[] = [];
    for (const p of new Set(paths)) {
      if (!p) continue;
      const hit = coverUrlCache.get(p);
      if (hit && hit.expires - COVER_URL_REUSE_MARGIN_MS > t) out.set(p, hit.url);
      else missing.push(p);
    }
    if (missing.length === 0) return out;
    try {
      const { data, error } = await client.storage.from(BOOK_IMAGES).createSignedUrls(missing, SIGNED_URL_TTL_S);
      if (error) return out;
      for (const item of data ?? []) {
        if (!item.path || !item.signedUrl || item.error) continue;
        out.set(item.path, item.signedUrl);
        coverUrlCache.set(item.path, { url: item.signedUrl, expires: t + SIGNED_URL_TTL_S * 1000 });
      }
    } catch {
      // A missing cover must never stop the library from loading.
    }
    return out;
  }

  async function summariesOf(rows: BookRow[]): Promise<BookSummary[]> {
    const paths = rows.map(coverPathOf);
    const urls = await signCovers(paths);
    return rows.map((r, i) => toSummary(r, (paths[i] && urls.get(paths[i])) || null));
  }

  /** The owner's publications row (owner SELECT policy), with isBehind. */
  async function publicationOf(r: BookRow): Promise<PublicationInfo | null> {
    if (!r.is_published || !r.current_publication) return null;
    const row = await q(() =>
      client
        .from('publications')
        .select('id, version, published_at')
        .eq('id', r.current_publication!)
        .eq('book_id', r.id)
        .maybeSingle(),
    );
    if (!row) return null;
    const p = row as unknown as { id: string; version: number; published_at: string };
    const info = { id: p.id, version: p.version, publishedAt: p.published_at, path: `/b/${r.slug}` };
    return {
      ...info,
      isBehind: isPublicationBehind(info, { currentVersion: r.current_version ?? null, updatedAt: r.updated_at }),
    };
  }

  async function detailsOf(r: BookRow): Promise<BookDetails> {
    const path = coverPathOf(r);
    const [urls, publication] = await Promise.all([signCovers([path]), publicationOf(r)]);
    return toDetails(r, { coverUrl: (path && urls.get(path)) || null, publication });
  }

  /** Calls the publish-book edge function (docs/phase-3/BACKEND.md). */
  async function invokePublishBook(body: Record<string, unknown>, fallback: string): Promise<unknown> {
    let res: { data: unknown; error: unknown };
    try {
      res = await client.functions.invoke('publish-book', { body });
    } catch (err) {
      throw await fromFunctionError(err, fallback);
    }
    if (res.error) throw await fromFunctionError(res.error, fallback);
    return res.data;
  }

  /** Best effort: files of a replaced or cleared custom cover. The sweep is the backstop. */
  async function removeCoverFiles(paths: string[]): Promise<void> {
    if (paths.length === 0) return;
    try {
      await client.storage.from(BOOK_IMAGES).remove(paths);
    } catch {
      // Ignored: the book already points at the right cover.
    }
  }

  async function dispatchParse(bookId: string, storagePath: string): Promise<void> {
    if (opts.parseMode === 'local') {
      await q(() => client.rpc('request_parse', { p_book_id: bookId }));
      return;
    }
    const { error } = await client.functions.invoke('trigger-parser', {
      body: { book_id: bookId, storage_path: storagePath },
    });
    if (!error) return;
    if (isNetworkError(error)) throw new BackendError('network', 'Could not reach the server.');
    const status = (error as { context?: { status?: unknown } }).context?.status;
    throw fromHttpStatus(typeof status === 'number' ? status : 500, 'parse');
  }

  function uploadWithProgress(
    path: string,
    file: File,
    token: string,
    onProgress?: (p: UploadProgress) => void,
  ): Promise<void> {
    // XHR rather than supabase-js storage.upload: fetch has no upload progress.
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      const encoded = path.split('/').map(encodeURIComponent).join('/');
      xhr.open('POST', `${opts.url.replace(/\/$/, '')}/storage/v1/object/${RAW_PDFS}/${encoded}`);
      xhr.setRequestHeader('Authorization', `Bearer ${token}`);
      xhr.setRequestHeader('apikey', opts.anonKey);
      xhr.setRequestHeader('Content-Type', 'application/pdf');
      xhr.setRequestHeader('x-upsert', 'false');
      xhr.setRequestHeader('Cache-Control', 'max-age=3600');
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) onProgress?.({ loaded: e.loaded, total: e.total });
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          onProgress?.({ loaded: file.size, total: file.size });
          resolve();
        } else {
          reject(fromHttpStatus(xhr.status, 'upload'));
        }
      };
      xhr.onerror = () => reject(new BackendError('network', 'The upload was interrupted.'));
      xhr.send(file);
    });
  }

  const toSession = (s: { user: { id: string; email?: string | null } } | null): Session | null =>
    s ? { userId: s.user.id, email: s.user.email ?? '' } : null;

  const auth: AuthApi = {
    async getSession() {
      const { data, error } = await client.auth.getSession();
      if (error) throw fromAuthError(error);
      return toSession(data.session);
    },
    onSessionChange(cb) {
      const { data } = client.auth.onAuthStateChange((_event, session) => cb(toSession(session)));
      return () => data.subscription.unsubscribe();
    },
    async signIn(email, password) {
      const { data, error } = await client.auth.signInWithPassword({ email: email.trim(), password });
      if (error || !data.session) throw fromAuthError(error);
      return toSession(data.session)!;
    },
    async signUp(email, password) {
      const { data, error } = await client.auth.signUp({
        email: email.trim(),
        password,
        options: { emailRedirectTo: `${siteUrl}/sign-in?confirmed=1` },
      });
      if (error) throw fromAuthError(error);
      return data.session ? toSession(data.session)! : 'confirm_email';
    },
    async signOut() {
      const { error } = await client.auth.signOut();
      if (error) throw fromAuthError(error);
    },
    async sendPasswordReset(email) {
      const { error } = await client.auth.resetPasswordForEmail(email.trim(), {
        redirectTo: `${siteUrl}/set-password`,
      });
      // Only transport and rate errors surface; "no such user" never does.
      if (error && (isNetworkError(error) || error.status === 429)) throw fromAuthError(error);
    },
    async setPassword(newPassword) {
      const { error } = await client.auth.updateUser({ password: newPassword });
      if (error) throw fromAuthError(error);
    },
  };

  const backend: CodexBackend = {
    auth,

    async listBooks() {
      const session = await currentSession();
      const rows = await q(() =>
        client.from('books').select(SUMMARY_COLS).eq('owner_id', session.user.id).order('created_at', { ascending: false }),
      );
      return summariesOf(rows as unknown as BookRow[]);
    },

    subscribeBooks(cb) {
      let channel: RealtimeChannel | null = null;
      let closed = false;
      let queue: Promise<void> = Promise.resolve();
      void client.auth.getSession().then(({ data }) => {
        const uid = data.session?.user.id;
        if (closed || !uid) return;
        channel = client
          .channel(`books:${uid}`)
          .on(
            'postgres_changes',
            { event: '*', schema: 'public', table: 'books', filter: `owner_id=eq.${uid}` },
            (payload) => {
              const row = payload.new as Partial<BookRow>;
              if (!row || typeof row.id !== 'string' || !row.status) return;
              // In order, even when one update needs a new signed cover URL.
              queue = queue
                .then(async () => {
                  const [summary] = await summariesOf([row as BookRow]);
                  if (!closed) cb(summary);
                })
                .catch(() => undefined);
            },
          )
          .subscribe();
      });
      return () => {
        closed = true;
        if (channel) void client.removeChannel(channel);
      };
    },

    async getBook(bookId) {
      return detailsOf(await ownBookRow(bookId, DETAIL_COLS));
    },

    async updateBook(bookId, fields: EditableBookFields) {
      const session = await currentSession();
      const patch: Record<string, unknown> = {};
      if (fields.title !== undefined) patch.title = fields.title;
      if (fields.description !== undefined) patch.description = fields.description;
      if (fields.author !== undefined) patch.author = fields.author;
      if (fields.seoTitle !== undefined) patch.seo_title = fields.seoTitle;
      if (fields.seoDescription !== undefined) patch.seo_description = fields.seoDescription;
      if (fields.seoTags !== undefined) patch.seo_tags = fields.seoTags;
      if (fields.enhancerConsent !== undefined) patch.enhancer_consent = fields.enhancerConsent;
      if (fields.slug !== undefined) {
        // Same rule as the books guard; its not_allowed / slug_taken map in supabaseErrors.
        const problem = slugProblem(fields.slug);
        if (problem) throw invalidSlugError(problem);
        patch.slug = fields.slug;
      }
      if (Object.keys(patch).length === 0) return backend.getBook(bookId);
      const row = await q(() =>
        client.from('books').update(patch).eq('id', bookId).eq('owner_id', session.user.id).select(DETAIL_COLS).maybeSingle(),
      );
      if (!row) throw new BackendError('not_found', 'Book not found.');
      return detailsOf(row as unknown as BookRow);
    },

    async deleteBook(bookId) {
      const session = await currentSession();
      const uid = session.user.id;
      // Owner check first: the row lookup also rejects ids that are not uuids.
      const row = await ownBookRow(bookId, 'id, original_pdf_url, is_published');
      if (!UUID_RE.test(bookId)) throw new BackendError('not_found', 'Book not found.');
      // The public copy's files are not under the book's folder and are not
      // removed with the row; unpublishing first deletes them (BACKEND.md).
      if (row.is_published) {
        try {
          await backend.unpublish(bookId);
        } catch (err) {
          const e = err as BackendError;
          throw new BackendError(
            e.code === 'network' || e.code === 'rate_limited' ? e.code : 'unknown',
            'unpublish_failed',
            e.code === 'rate_limited'
              ? 'This book is published, and Codex could not take it down: you published or unpublished too often in the last hour. The book was kept. Try again later.'
              : 'This book is published, and Codex could not take it down, so the book was kept. Try deleting it again.',
          );
        }
      }
      // Files first, row last: if a file cannot be removed the book stays,
      // so the user can retry and nothing is orphaned without a handle.
      try {
        await removeFolder(client.storage.from(BOOK_IMAGES), `${uid}/${bookId}`);
        const pdf = storagePathFromPdfUrl(row.original_pdf_url);
        if (pdf?.startsWith(`${uid}/`)) {
          const { error } = await client.storage.from(RAW_PDFS).remove([pdf]);
          if (error) throw error;
        }
      } catch (err) {
        throw fileRemovalError(err);
      }
      const deleted = await q(() => client.from('books').delete().eq('id', bookId).eq('owner_id', uid).select('id'));
      if (!deleted || (deleted as unknown[]).length === 0) throw new BackendError('not_found', 'Book not found.');
    },

    async uploadPdf(file, onProgress) {
      const problem = await findFileProblem(file);
      if (problem) throw new BackendError('invalid_file', problem, fileProblemMessage(problem));
      const session = await currentSession();
      const uid = session.user.id;
      const name = sanitizeName(file.name);
      const path = `${uid}/${name}_${crypto.randomUUID()}.pdf`;

      await uploadWithProgress(path, file, session.access_token, onProgress);
      const publicUrl = client.storage.from(RAW_PDFS).getPublicUrl(path).data.publicUrl;

      let row: BookRow;
      try {
        row = (await q(() =>
          client
            .from('books')
            .insert({
              owner_id: uid,
              title: titleFromFileName(file.name),
              slug: `${name}-${Date.now()}`,
              original_pdf_url: publicUrl,
              status: 'processing',
            })
            .select(SUMMARY_COLS)
            .single(),
        )) as unknown as BookRow;
      } catch (err) {
        await client.storage.from(RAW_PDFS).remove([path]).catch(() => undefined);
        throw err;
      }

      try {
        await dispatchParse(row.id, path);
      } catch (err) {
        const e = err as BackendError;
        throw new BackendError(
          e.code,
          e.message,
          'The PDF was uploaded, but its conversion could not be started. Use "Convert again" on the book in a few minutes.',
        );
      }
      return toSummary(row);
    },

    async requestParse(bookId) {
      const row = await ownBookRow(bookId, 'id, original_pdf_url');
      const path = storagePathFromPdfUrl(row.original_pdf_url);
      if (!path) throw new BackendError('not_found', 'The original PDF of this book is missing.');
      await dispatchParse(bookId, path);
    },

    async listVersions(bookId): Promise<VersionInfo[]> {
      const book = await ownBookRow(bookId, 'id, current_version');
      const rows = await q(() =>
        client
          .from('manifest_versions')
          .select('version, source, base_version, created_at, updated_at')
          .eq('book_id', bookId)
          .order('version', { ascending: false }),
      );
      return (rows as unknown as {
        version: number;
        source: VersionSource;
        base_version: number | null;
        created_at: string;
        updated_at: string;
      }[]).map((v) => ({
        version: v.version,
        source: v.source,
        baseVersion: v.base_version,
        createdAt: v.created_at,
        updatedAt: v.updated_at,
        isCurrent: v.version === book.current_version,
      }));
    },

    async getManifest(bookId, version): Promise<LoadedManifest> {
      const book = await ownBookRow(bookId, 'id, current_version');
      const wanted = version ?? book.current_version;
      if (wanted == null) throw new BackendError('not_found', 'This book has no converted version yet.');
      const row = await q(() =>
        client
          .from('manifest_versions')
          .select('version, revision, asset_prefix, manifest')
          .eq('book_id', bookId)
          .eq('version', wanted)
          .maybeSingle(),
      );
      if (!row) throw new BackendError('not_found', 'Version not found.');
      const r = row as unknown as { version: number; revision: number | string; asset_prefix: string; manifest: CodexManifest };
      return { version: r.version, revision: Number(r.revision), assetPrefix: r.asset_prefix, manifest: r.manifest };
    },

    async saveManifest(bookId, baseRevision, manifest): Promise<SaveResult> {
      const data = await q(() =>
        client.rpc('save_manifest', { p_book_id: bookId, p_base_revision: baseRevision, p_manifest: manifest }),
      );
      return firstResult(data);
    },

    async restoreVersion(bookId, version, baseRevision): Promise<SaveResult> {
      const data = await q(() =>
        client.rpc('restore_version', { p_book_id: bookId, p_version: version, p_base_revision: baseRevision }),
      );
      return firstResult(data);
    },

    async resolveImageUrls(bookId, assetPrefix, srcs) {
      const session = await currentSession();
      // Both come from the URL or the server; keep the signed paths inside
      // <owner>/<book>/<prefix>/ whatever they contain.
      if (!UUID_RE.test(bookId) || !ASSET_PREFIX_RE.test(assetPrefix)) return {};
      const byPath = new Map<string, string>();
      for (const src of new Set(srcs)) {
        const m = IMAGE_SRC_RE.exec(src);
        if (m) byPath.set(`${session.user.id}/${bookId}/${assetPrefix}/${m[1]}.${m[2]}`, src);
      }
      if (byPath.size === 0) return {};
      const { data, error } = await client.storage.from(BOOK_IMAGES).createSignedUrls([...byPath.keys()], SIGNED_URL_TTL_S);
      if (error) throw isNetworkError(error) ? new BackendError('network', 'Could not reach the server.') : new BackendError('unknown', 'Images could not be loaded.');
      const out: Record<string, string> = {};
      for (const item of data ?? []) {
        const src = item.path ? byPath.get(item.path) : undefined;
        if (src && item.signedUrl && !item.error) out[src] = item.signedUrl;
      }
      return out;
    },

    async publish(bookId, publishOpts): Promise<PublicationInfo> {
      if (publishOpts?.confirmRights !== true) {
        throw new BackendError('not_allowed', 'not_allowed', 'Confirm that you have the rights to publish this book.');
      }
      await currentSession();
      if (!UUID_RE.test(bookId)) throw new BackendError('not_found', 'Book not found.');
      const data = (await invokePublishBook(
        { action: 'publish', book_id: bookId.toLowerCase(), confirm_rights: true },
        'The book could not be published. Try again.',
      )) as { publication?: { id?: unknown; version?: unknown; published_at?: unknown; path?: unknown } | null } | null;
      const p = data?.publication;
      if (!p || typeof p.id !== 'string' || typeof p.version !== 'number' || typeof p.published_at !== 'string' || typeof p.path !== 'string') {
        throw new BackendError('unknown', 'Unexpected response from the server.');
      }
      return { id: p.id, version: p.version, publishedAt: p.published_at, path: p.path, isBehind: false };
    },

    async unpublish(bookId) {
      await currentSession();
      if (!UUID_RE.test(bookId)) throw new BackendError('not_found', 'Book not found.');
      await invokePublishBook(
        { action: 'unpublish', book_id: bookId.toLowerCase() },
        'The book could not be unpublished. Try again.',
      );
    },

    async uploadCover(bookId, files) {
      const problem = coverFilesProblem(files);
      if (problem) throw new BackendError('invalid_file', 'invalid_cover', problem);
      const session = await currentSession();
      const uid = session.user.id;
      const row = await ownBookRow(bookId, 'id, custom_cover_id');
      if (!UUID_RE.test(bookId)) throw new BackendError('not_found', 'Book not found.');
      const book = bookId.toLowerCase();
      const coverId = crypto.randomUUID();
      const paths = customCoverPaths(uid, book, coverId);
      const parts: Array<[string, Blob, string]> = [
        [paths[0], files.image, 'image/webp'],
        [paths[1], files.icon192, 'image/png'],
        [paths[2], files.icon512, 'image/png'],
      ];
      const bucket = client.storage.from(BOOK_IMAGES);
      const uploaded: string[] = [];
      try {
        for (const [path, blob, contentType] of parts) {
          let result: { error: unknown };
          try {
            result = await bucket.upload(path, blob, { contentType, upsert: false, cacheControl: '3600' });
          } catch (err) {
            result = { error: err };
          }
          if (result.error) throw coverUploadError(result.error);
          uploaded.push(path);
        }
        try {
          await q(() => client.rpc('set_custom_cover', { p_book_id: book, p_cover_id: coverId }));
        } catch (err) {
          // A lost answer may hide a success: keep the files if the book points at them.
          if (!(err instanceof BackendError && err.code === 'network')) throw err;
          const now = await ownBookRow(bookId, 'id, custom_cover_id').catch(() => null);
          if (now?.custom_cover_id !== coverId) throw err;
        }
      } catch (err) {
        await removeCoverFiles(uploaded);
        throw err;
      }
      const old = row.custom_cover_id;
      if (old && old !== coverId && UUID_RE.test(old)) await removeCoverFiles(customCoverPaths(uid, book, old));
      return backend.getBook(bookId);
    },

    async resetCover(bookId) {
      const session = await currentSession();
      const row = await ownBookRow(bookId, 'id, custom_cover_id');
      const old = row.custom_cover_id;
      if (old) {
        await q(() => client.rpc('set_custom_cover', { p_book_id: bookId, p_cover_id: null }));
        if (UUID_RE.test(old) && UUID_RE.test(bookId)) {
          await removeCoverFiles(customCoverPaths(session.user.id, bookId.toLowerCase(), old));
        }
      }
      return backend.getBook(bookId);
    },
  };
  return backend;
}

function coverUploadError(err: unknown): BackendError {
  if (err instanceof BackendError) return err;
  if (isNetworkError(err)) return new BackendError('network', 'Could not reach the server.');
  const e = err as { status?: unknown; statusCode?: unknown } | null;
  const status = Number(e?.status ?? e?.statusCode ?? 0);
  if (status === 413) return new BackendError('invalid_file', 'too_large', 'The prepared cover is larger than 5 MB.');
  if (status === 401) return new BackendError('not_authenticated', 'Your session has ended. Sign in again.');
  return new BackendError('unknown', 'cover_upload_failed', 'The cover could not be uploaded. Try again.');
}

function firstResult(data: unknown): SaveResult {
  const row = (Array.isArray(data) ? data[0] : data) as { version?: number; revision?: number | string } | null;
  if (!row || typeof row.version !== 'number' || row.revision == null) {
    throw new BackendError('unknown', 'Unexpected response from the server.');
  }
  return { version: row.version, revision: Number(row.revision) };
}
