// publish-book: request handling, independent of supabase-js so it can be
// tested with fake storage and database clients (handler_test.ts).
// Contract: docs/phase-3/CONTRACTS.md section 5. Notes: docs/phase-3/BACKEND.md.
//
// Security model:
//   * The caller's JWT is verified (getUserId) and the book is read with the
//     caller's credentials (RLS) and compared with the user id: anything else
//     is 404 not_found, so book ids cannot be probed.
//   * Every storage path is derived from database rows (owner_id, book id,
//     asset_prefix, cover columns) and re-validated here. The request body
//     carries only { action, book_id, confirm_rights }.
//   * The manifest frozen into the publication is the stored version, read
//     with the service role; record_publication re-reads it by revision, so
//     the copied files and the frozen copy always describe the same content.
//   * Hidden blocks are removed before the image list is built (and again by
//     record_publication), so neither their text nor their images go public.
//   * Error messages are fixed strings; details go to the function log only.

import {
  corsHeaders,
  isOriginAllowed,
  isUuid,
} from "../trigger-parser/validation.ts";

export const PRIVATE_BUCKET = "book_images";
export const PUBLIC_BUCKET = "published";
export const MAX_BODY_BYTES = 4096;
export const COPY_CONCURRENCY = 4;

const ASSET_SRC_RE = /^assets\/([A-Za-z0-9_-]{1,64}\.(?:webp|png|jpg|jpeg))$/;
const ASSET_PREFIX_RE = /^p[1-9][0-9]{0,8}$/;
const SLUG_RE = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;

export type PublishErrorCode =
  | "not_found"
  | "not_allowed"
  | "invalid_manifest"
  | "version_conflict"
  | "rate_limited"
  | "not_authenticated"
  | "unknown";

// ------------------------------------------------------------ dependencies ---

export interface DbError {
  code?: string;
  message?: string;
  details?: string;
}

export type DbResult<T> = { data: T; error: null } | { data: null; error: DbError };

export interface BookRow {
  id: string;
  owner_id: string;
  slug: string;
  current_version: number | null;
  custom_cover_id: string | null;
  parsed_cover_prefix: string | null;
  current_publication: string | null;
}

export interface VersionRow {
  version: number;
  revision: number;
  asset_prefix: string;
  manifest: unknown;
}

export interface RecordPublicationArgs {
  p_book_id: string;
  p_publication_id: string;
  p_user_id: string;
  p_version: number;
  p_revision: number;
  p_cover_key: string | null;
}

export interface RecordedPublication {
  id: string;
  version: number;
  published_at: string;
  slug: string;
  previous_id: string | null;
}

export interface ObjectRef {
  bucket: string;
  path: string;
}

export interface PublishDeps {
  /** Verifies the JWT with the Auth server; the user id, or null. */
  getUserId(token: string): Promise<string | null>;
  /** books row read with the caller's JWT (RLS applies). */
  readBookAsUser(token: string, bookId: string): Promise<DbResult<BookRow | null>>;
  // Service role from here on.
  takePublishSlot(userId: string): Promise<DbResult<unknown>>;
  loadVersion(bookId: string, version: number): Promise<DbResult<VersionRow | null>>;
  manifestProblem(manifest: unknown): Promise<DbResult<string | null>>;
  copyObject(from: ObjectRef, to: ObjectRef): Promise<{ error: unknown | null }>;
  removeObjects(bucket: string, paths: string[]): Promise<{ error: unknown | null }>;
  /** Names of the files (not folders) directly under prefix. */
  listFiles(bucket: string, prefix: string): Promise<{ data: string[] | null; error: unknown | null }>;
  recordPublication(args: RecordPublicationArgs): Promise<DbResult<RecordedPublication | null>>;
  publicationExists(id: string): Promise<DbResult<boolean>>;
  clearPublication(bookId: string, userId: string): Promise<DbResult<string | null>>;
  newId(): string;
  log: {
    error(message: string, extra?: Record<string, unknown>): void;
    warn(message: string, extra?: Record<string, unknown>): void;
  };
}

export interface HandlerConfig {
  allowedOrigins: string[];
}

// ------------------------------------------------------------ pure helpers ---

export interface PublishRequest {
  action: "publish" | "unpublish";
  bookId: string;
  confirmRights: boolean;
}

/** Parses the JSON body. "invalid" for malformed input, "bad_book" for a non-uuid id. */
export function parsePublishRequest(body: unknown): PublishRequest | "invalid" | "bad_book" {
  if (typeof body !== "object" || body === null || Array.isArray(body)) return "invalid";
  const { action, book_id: bookId, confirm_rights: confirmRights } = body as Record<string, unknown>;
  if (action !== "publish" && action !== "unpublish") return "invalid";
  if (!isUuid(bookId)) return "bad_book";
  // Only a real boolean true counts; "true", 1 or a missing value do not.
  return { action, bookId, confirmRights: confirmRights === true };
}

function isObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function isHidden(block: unknown): boolean {
  return isObject(block) && isObject(block.properties) && block.properties.hidden === true;
}

/** The manifest without blocks whose properties.hidden is true. */
export function stripHidden(manifest: Record<string, unknown>): Record<string, unknown> {
  if (!Array.isArray(manifest.blocks)) return manifest;
  return { ...manifest, blocks: manifest.blocks.filter((b) => !isHidden(b)) };
}

/**
 * File names ("x.webp") of the images the (already stripped) manifest uses,
 * de-duplicated. Throws on a src that is not "assets/<id>.<ext>": the
 * manifest passed codex_manifest_problem, so that would be a server bug.
 */
export function collectAssetNames(manifest: Record<string, unknown>): string[] {
  const names = new Set<string>();
  const blocks = Array.isArray(manifest.blocks) ? manifest.blocks : [];
  for (const block of blocks) {
    if (!isObject(block) || block.src === undefined || block.src === null) continue;
    const match = typeof block.src === "string" ? ASSET_SRC_RE.exec(block.src) : null;
    if (!match) throw new Error("unexpected image src in a validated manifest");
    names.add(match[1]);
  }
  return [...names];
}

export interface CoverPlan {
  /** Same value record_publication compares: "covers/<id>", "pN" or null. */
  key: string | null;
  /** [source path in book_images, file name in the publication folder] */
  files: Array<[string, string]>;
}

/** The effective cover (custom, else parsed, else none) of a books row. */
export function coverPlan(book: BookRow): CoverPlan {
  const base = `${book.owner_id}/${book.id}`;
  if (book.custom_cover_id !== null) {
    if (!isUuid(book.custom_cover_id)) throw new Error("invalid custom_cover_id");
    const p = `${base}/covers/${book.custom_cover_id}`;
    return {
      key: `covers/${book.custom_cover_id}`,
      files: [[`${p}.webp`, "cover.webp"], [`${p}-192.png`, "cover-192.png"], [`${p}-512.png`, "cover-512.png"]],
    };
  }
  if (book.parsed_cover_prefix !== null) {
    if (!ASSET_PREFIX_RE.test(book.parsed_cover_prefix)) throw new Error("invalid parsed_cover_prefix");
    const p = `${base}/${book.parsed_cover_prefix}`;
    return {
      key: book.parsed_cover_prefix,
      files: [[`${p}/cover.webp`, "cover.webp"], [`${p}/cover-192.png`, "cover-192.png"], [`${p}/cover-512.png`, "cover-512.png"]],
    };
  }
  return { key: null, files: [] };
}

/** Every copy of one publish: private source -> public destination. */
export function copyPlan(
  book: BookRow,
  version: VersionRow,
  assetNames: string[],
  cover: CoverPlan,
  publicationId: string,
): Array<{ from: ObjectRef; to: ObjectRef }> {
  if (!isUuid(book.owner_id) || !isUuid(book.id) || !isUuid(publicationId)) {
    throw new Error("invalid ids for storage paths");
  }
  if (!ASSET_PREFIX_RE.test(version.asset_prefix)) throw new Error("invalid asset_prefix");
  const target = `${book.id}/${publicationId}`;
  const copies = assetNames.map((name) => ({
    from: { bucket: PRIVATE_BUCKET, path: `${book.owner_id}/${book.id}/${version.asset_prefix}/${name}` },
    to: { bucket: PUBLIC_BUCKET, path: `${target}/assets/${name}` },
  }));
  for (const [source, name] of cover.files) {
    copies.push({ from: { bucket: PRIVATE_BUCKET, path: source }, to: { bucket: PUBLIC_BUCKET, path: `${target}/${name}` } });
  }
  return copies;
}

/** Runs fn over items with at most `limit` in flight; stops starting new ones after the first failure. */
export async function runLimited<T>(
  items: T[],
  limit: number,
  fn: (item: T) => Promise<boolean>,
): Promise<boolean> {
  let next = 0;
  let ok = true;
  async function worker() {
    while (ok && next < items.length) {
      const item = items[next++];
      if (!(await fn(item))) ok = false;
    }
  }
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
  return ok;
}

// ---------------------------------------------------------------- handler ---

const MESSAGES: Record<PublishErrorCode, string> = {
  not_found: "Book not found.",
  not_allowed: "Not allowed.",
  invalid_manifest: "The book cannot be published in its current state.",
  version_conflict: "The book changed while it was being published. Try again.",
  rate_limited: "Too many publish requests. Try again later.",
  not_authenticated: "Sign in again.",
  unknown: "Publishing failed. Try again.",
};

export function makeHandler(deps: PublishDeps, config: HandlerConfig) {
  return async function handle(req: Request): Promise<Response> {
    const origin = req.headers.get("Origin");
    const cors = corsHeaders(origin, config.allowedOrigins);
    const json = (status: number, body: unknown) =>
      new Response(JSON.stringify(body), { status, headers: { ...cors, "Content-Type": "application/json" } });
    const fail = (status: number, code: PublishErrorCode, message = MESSAGES[code]) =>
      json(status, { error: code, message });

    if (origin && !isOriginAllowed(origin, config.allowedOrigins)) {
      return fail(403, "not_allowed", "Origin not allowed.");
    }
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
    if (req.method !== "POST") return fail(405, "unknown", "Method not allowed.");

    try {
      // --- authenticate --------------------------------------------------
      const token = (req.headers.get("Authorization") ?? "").match(/^Bearer\s+(\S+)$/i)?.[1];
      const userId = token ? await deps.getUserId(token) : null;
      if (!token || !userId || !isUuid(userId)) return fail(401, "not_authenticated");

      // --- validate the body ---------------------------------------------
      const raw = await req.text();
      if (raw.length > MAX_BODY_BYTES) return fail(413, "unknown", "Request too large.");
      let body: unknown;
      try {
        body = JSON.parse(raw);
      } catch {
        return fail(400, "unknown", "Invalid request.");
      }
      const parsed = parsePublishRequest(body);
      if (parsed === "invalid") return fail(400, "unknown", "Invalid request.");
      if (parsed === "bad_book") return fail(404, "not_found");
      if (parsed.action === "publish" && !parsed.confirmRights) {
        return fail(400, "not_allowed", "Confirm that you have the rights to publish this book.");
      }

      // --- ownership (caller's JWT, RLS) -----------------------------------
      const bookRes = await deps.readBookAsUser(token, parsed.bookId);
      if (bookRes.error) {
        deps.log.error("publish-book: book lookup failed", { code: bookRes.error.code });
        return fail(500, "unknown");
      }
      const book = bookRes.data;
      // RLS is not the only guard: compare the owner explicitly.
      if (!book || book.id !== parsed.bookId || book.owner_id !== userId) {
        deps.log.warn("publish-book: not found or not owner", { user: userId, book: parsed.bookId });
        return fail(404, "not_found");
      }

      // --- rate limit (publish + unpublish, 20 per user per hour) -----------
      const slot = await deps.takePublishSlot(userId);
      if (slot.error) {
        if (slot.error.code === "P0001" && slot.error.message === "rate_limited") return fail(429, "rate_limited");
        deps.log.error("publish-book: take_publish_slot failed", { code: slot.error.code });
        return fail(500, "unknown");
      }

      return parsed.action === "publish"
        ? await publish(deps, book, userId, json, fail)
        : await unpublish(deps, book, userId, json, fail);
    } catch (error) {
      deps.log.error("publish-book: unexpected error", { error: String(error) });
      return fail(500, "unknown");
    }
  };
}

type Json = (status: number, body: unknown) => Response;
type Fail = (status: number, code: PublishErrorCode, message?: string) => Response;

async function publish(deps: PublishDeps, book: BookRow, userId: string, json: Json, fail: Fail): Promise<Response> {
  if (book.current_version === null) {
    return fail(409, "not_allowed", "This book has no converted version to publish yet.");
  }
  if (!SLUG_RE.test(book.slug)) {
    deps.log.error("publish-book: book has an invalid slug", { book: book.id });
    return fail(500, "unknown");
  }

  // 2. the current version (service role)
  const versionRes = await deps.loadVersion(book.id, book.current_version);
  if (versionRes.error) {
    deps.log.error("publish-book: version lookup failed", { code: versionRes.error.code });
    return fail(500, "unknown");
  }
  const version = versionRes.data;
  if (!version || !isObject(version.manifest)) return fail(409, "version_conflict");

  // 3. the same checks as saves
  const problemRes = await deps.manifestProblem(version.manifest);
  if (problemRes.error) {
    deps.log.error("publish-book: codex_manifest_problem failed", { code: problemRes.error.code });
    return fail(500, "unknown");
  }
  if (problemRes.data) {
    return fail(422, "invalid_manifest", `The book cannot be published: ${problemRes.data}`);
  }

  // 4.-6. strip hidden blocks, collect images, copy images and cover
  const assets = collectAssetNames(stripHidden(version.manifest));
  const cover = coverPlan(book);
  const publicationId = deps.newId();
  const copies = copyPlan(book, version, assets, cover, publicationId);

  const copied: string[] = [];
  const rollback = async (reason: string) => {
    if (copied.length === 0) return;
    const { error } = await deps.removeObjects(PUBLIC_BUCKET, [...copied]);
    if (error) {
      // The sweep removes published/<book>/<id>/ folders without a publication row.
      deps.log.error("publish-book: rollback failed, files left for the sweep", {
        book: book.id,
        publication: publicationId,
        reason,
      });
    }
  };

  const allCopied = await runLimited(copies, COPY_CONCURRENCY, async (c) => {
    // Tracked before the call: a failed copy may still have written the object.
    copied.push(c.to.path);
    const { error } = await deps.copyObject(c.from, c.to);
    if (error) {
      deps.log.error("publish-book: copy failed", { book: book.id, error: String((error as Error)?.message ?? error) });
      return false;
    }
    return true;
  });
  if (!allCopied) {
    await rollback("copy failed");
    return fail(500, "unknown", "Could not copy the book's images. Try again.");
  }

  // 7. commit (one transaction: publications row + books columns)
  const recordRes = await deps.recordPublication({
    p_book_id: book.id,
    p_publication_id: publicationId,
    p_user_id: userId,
    p_version: version.version,
    p_revision: version.revision,
    p_cover_key: cover.key,
  });
  let recorded = recordRes.data;
  if (recordRes.error || !recorded) {
    const err = recordRes.error;
    if (err?.code === "P0001") {
      await rollback(`record_publication: ${err.message}`);
      if (err.message === "version_conflict") return fail(409, "version_conflict");
      if (err.message === "invalid_manifest") {
        return fail(422, "invalid_manifest", `The book cannot be published: ${err.details ?? "invalid manifest"}`);
      }
      if (err.message === "not_found") return fail(404, "not_found");
      return fail(500, "unknown");
    }
    // Transport error or an unexpected answer: the commit may still have
    // happened. Removing the files of a live publication would break it, so
    // look before rolling back.
    const exists = await deps.publicationExists(publicationId);
    if (exists.error || exists.data !== true) {
      deps.log.error("publish-book: record_publication failed", { code: err?.code });
      if (!exists.error) await rollback("record_publication failed");
      return fail(500, "unknown");
    }
    deps.log.warn("publish-book: record_publication answer lost, but the publication exists", {
      publication: publicationId,
    });
    recorded = {
      id: publicationId,
      version: version.version,
      published_at: new Date().toISOString(),
      slug: book.slug,
      previous_id: null, // unknown: the sweep removes the old files
    };
  }

  // 8. the previous publication's files (best effort; the sweep retries)
  if (recorded.previous_id && recorded.previous_id !== recorded.id) {
    await deletePublicationFiles(deps, book.id, recorded.previous_id);
  }

  return json(200, {
    publication: {
      id: recorded.id,
      version: recorded.version,
      published_at: recorded.published_at,
      path: `/b/${recorded.slug}`,
    },
  });
}

async function unpublish(deps: PublishDeps, book: BookRow, userId: string, json: Json, fail: Fail): Promise<Response> {
  const res = await deps.clearPublication(book.id, userId);
  if (res.error) {
    if (res.error.code === "P0001" && res.error.message === "not_found") return fail(404, "not_found");
    deps.log.error("publish-book: clear_publication failed", { code: res.error.code });
    return fail(500, "unknown");
  }
  // The book is private now; a failed delete is logged, never reported.
  if (res.data) await deletePublicationFiles(deps, book.id, res.data);
  return json(200, { publication: null });
}

/** Removes published/<book>/<publication>/ (cover files and assets/). Never throws. */
export async function deletePublicationFiles(deps: PublishDeps, bookId: string, publicationId: string): Promise<boolean> {
  if (!isUuid(bookId) || !isUuid(publicationId)) {
    deps.log.error("publish-book: refusing to delete files for invalid ids");
    return false;
  }
  try {
    const base = `${bookId}/${publicationId}`;
    const paths: string[] = [];
    for (const prefix of [base, `${base}/assets`]) {
      const listed = await deps.listFiles(PUBLIC_BUCKET, prefix);
      if (listed.error || !listed.data) throw new Error("list failed");
      paths.push(...listed.data.map((name) => `${prefix}/${name}`));
    }
    if (paths.length === 0) return true;
    const { error } = await deps.removeObjects(PUBLIC_BUCKET, paths);
    if (error) throw new Error("remove failed");
    return true;
  } catch (error) {
    deps.log.error("publish-book: could not delete publication files; the sweep will retry", {
      book: bookId,
      publication: publicationId,
      error: String(error),
    });
    return false;
  }
}
