// Run with: deno test supabase/functions/
// The storage and database clients are faked; no network, no Supabase.

import {
  type BookRow,
  collectAssetNames,
  coverPlan,
  type DbResult,
  makeHandler,
  type ObjectRef,
  parsePublishRequest,
  type PublishDeps,
  type RecordPublicationArgs,
  stripHidden,
  type VersionRow,
} from "./handler.ts";

function assert(cond: unknown, msg = "assertion failed"): asserts cond {
  if (!cond) throw new Error(msg);
}
function assertEquals(actual: unknown, expected: unknown, msg = "") {
  const a = JSON.stringify(actual);
  const e = JSON.stringify(expected);
  if (a !== e) throw new Error(`${msg}\n  actual:   ${a}\n  expected: ${e}`);
}

const USER = "11111111-1111-4111-8111-111111111111";
const OTHER = "22222222-2222-4222-8222-222222222222";
const BOOK = "aaaaaaaa-0000-4000-8000-000000000001";
const OLD_PUB = "b0000000-0000-4000-8000-000000000001";
const NEW_PUB = "c0000000-0000-4000-8000-000000000001";
const ORIGIN = "https://editor.example.test";

const block = (id: string, extra: Record<string, unknown> = {}) => ({
  id,
  type: "p",
  content: "text",
  bbox: { x0: 0, y0: 0, x1: 0, y1: 0 },
  ...extra,
});

const MANIFEST = {
  meta: { title: "T", author: "A", base_size: 12 },
  blocks: [
    block("p1"),
    block("i1", { type: "image", content: "", src: "assets/img1.webp" }),
    block("i1b", { type: "image", content: "", src: "assets/img1.webp" }),
    block("h1", { content: "secret", properties: { hidden: true } }),
    block("h2", { type: "image", content: "", src: "assets/hidden.webp", properties: { hidden: true } }),
    block("i3", { type: "image", content: "", src: "assets/img3.png", properties: { hidden: false } }),
  ],
};

function baseBook(overrides: Partial<BookRow> = {}): BookRow {
  return {
    id: BOOK,
    owner_id: USER,
    slug: "my-book",
    current_version: 3,
    custom_cover_id: null,
    parsed_cover_prefix: "p1",
    current_publication: OLD_PUB,
    ...overrides,
  };
}

interface FakeOptions {
  book?: BookRow | null;
  bookError?: boolean;
  user?: string | null;
  version?: VersionRow | null;
  problem?: string | null;
  slotError?: { code: string; message: string } | null;
  failCopyOn?: (to: ObjectRef) => boolean;
  record?: DbResult<unknown>;
  publicationExists?: boolean;
  clear?: DbResult<string | null>;
  removeFails?: boolean;
  files?: Record<string, string[]>; // listFiles: prefix -> names
}

function fake(opts: FakeOptions = {}) {
  const calls = {
    readBook: [] as string[],
    slot: [] as string[],
    loadVersion: 0,
    copies: [] as Array<{ from: ObjectRef; to: ObjectRef }>,
    removed: [] as Array<{ bucket: string; paths: string[] }>,
    record: [] as RecordPublicationArgs[],
    clear: [] as Array<[string, string]>,
    errors: [] as string[],
  };
  const deps: PublishDeps = {
    getUserId: (token) => Promise.resolve(token === "good" ? (opts.user === undefined ? USER : opts.user) : null),
    readBookAsUser: (_token, bookId) => {
      calls.readBook.push(bookId);
      if (opts.bookError) return Promise.resolve({ data: null, error: { code: "XX000", message: "boom" } });
      return Promise.resolve({ data: opts.book === undefined ? baseBook() : opts.book, error: null });
    },
    takePublishSlot: (userId) => {
      calls.slot.push(userId);
      return Promise.resolve(opts.slotError ? { data: null, error: opts.slotError } : { data: null, error: null });
    },
    loadVersion: () => {
      calls.loadVersion++;
      const v = opts.version === undefined
        ? { version: 3, revision: 42, asset_prefix: "p1", manifest: structuredClone(MANIFEST) }
        : opts.version;
      return Promise.resolve({ data: v, error: null });
    },
    manifestProblem: () => Promise.resolve({ data: opts.problem ?? null, error: null }),
    copyObject: (from, to) => {
      calls.copies.push({ from, to });
      return Promise.resolve({ error: opts.failCopyOn?.(to) ? new Error("copy failed") : null });
    },
    removeObjects: (bucket, paths) => {
      calls.removed.push({ bucket, paths });
      return Promise.resolve({ error: opts.removeFails ? new Error("remove failed") : null });
    },
    listFiles: (_bucket, prefix) => Promise.resolve({ data: opts.files?.[prefix] ?? [], error: null }),
    recordPublication: (args) => {
      calls.record.push(args);
      return Promise.resolve(
        (opts.record ?? {
          data: { id: args.p_publication_id, version: args.p_version, published_at: "2026-12-17T10:00:00Z", slug: "my-book", previous_id: OLD_PUB },
          error: null,
        }) as DbResult<never>,
      );
    },
    publicationExists: () => Promise.resolve({ data: opts.publicationExists ?? false, error: null }),
    clearPublication: (bookId, userId) => {
      calls.clear.push([bookId, userId]);
      return Promise.resolve(opts.clear ?? { data: OLD_PUB, error: null });
    },
    newId: () => NEW_PUB,
    log: { error: (m) => calls.errors.push(m), warn: () => {} },
  };
  return { deps, calls, handle: makeHandler(deps, { allowedOrigins: [ORIGIN] }) };
}

function post(body: unknown, headers: Record<string, string> = {}): Request {
  return new Request("http://localhost/publish-book", {
    method: "POST",
    headers: { Authorization: "Bearer good", Origin: ORIGIN, "Content-Type": "application/json", ...headers },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });
}

const PUBLISH = { action: "publish", book_id: BOOK, confirm_rights: true };

// ------------------------------------------------------------ validation ---

Deno.test("parsePublishRequest accepts only the documented shape", () => {
  assertEquals(parsePublishRequest(PUBLISH), { action: "publish", bookId: BOOK, confirmRights: true });
  assertEquals(parsePublishRequest({ action: "unpublish", book_id: BOOK }), {
    action: "unpublish",
    bookId: BOOK,
    confirmRights: false,
  });
  assertEquals(parsePublishRequest({ ...PUBLISH, confirm_rights: "true" }).valueOf(), {
    action: "publish",
    bookId: BOOK,
    confirmRights: false,
  });
  assertEquals(parsePublishRequest({ action: "delete", book_id: BOOK }), "invalid");
  assertEquals(parsePublishRequest([PUBLISH]), "invalid");
  assertEquals(parsePublishRequest(null), "invalid");
  assertEquals(parsePublishRequest({ action: "publish", book_id: "../../etc" }), "bad_book");
  assertEquals(parsePublishRequest({ action: "publish", book_id: BOOK.toUpperCase() }), "bad_book");
});

Deno.test("CORS: preflight from an allowed origin, refusal for others", async () => {
  const { handle } = fake();
  const pre = await handle(new Request("http://localhost/", { method: "OPTIONS", headers: { Origin: ORIGIN } }));
  assertEquals(pre.status, 204);
  assertEquals(pre.headers.get("Access-Control-Allow-Origin"), ORIGIN);
  const bad = await handle(post(PUBLISH, { Origin: "https://evil.example" }));
  assertEquals(bad.status, 403);
  assertEquals(bad.headers.get("Access-Control-Allow-Origin"), null);
  assertEquals((await bad.json()).error, "not_allowed");
});

Deno.test("rejects other methods, missing or invalid tokens", async () => {
  const { handle, calls } = fake();
  assertEquals((await handle(new Request("http://localhost/", { method: "GET" }))).status, 405);
  const noAuth = await handle(post(PUBLISH, { Authorization: "" }));
  assertEquals(noAuth.status, 401);
  assertEquals((await noAuth.json()).error, "not_authenticated");
  assertEquals((await handle(post(PUBLISH, { Authorization: "Bearer bad" }))).status, 401);
  assertEquals(calls.readBook.length, 0, "no database access without a valid user");
});

Deno.test("rejects malformed bodies before touching the database", async () => {
  const { handle, calls } = fake();
  assertEquals((await handle(post("{not json"))).status, 400);
  assertEquals((await handle(post({ action: "nope", book_id: BOOK }))).status, 400);
  assertEquals((await handle(post({ action: "publish", book_id: "x" }))).status, 404);
  assertEquals((await handle(post("x".repeat(5000)))).status, 413);
  const noRights = await handle(post({ action: "publish", book_id: BOOK }));
  assertEquals(noRights.status, 400);
  assertEquals((await noRights.json()).error, "not_allowed");
  const stringRights = await handle(post({ ...PUBLISH, confirm_rights: "true" }));
  assertEquals(stringRights.status, 400);
  assertEquals(calls.readBook.length, 0);
  assertEquals(calls.slot.length, 0);
});

// ------------------------------------------------------------- ownership ---

Deno.test("ownership: an invisible book is 404 and nothing else happens", async () => {
  const { handle, calls } = fake({ book: null });
  const res = await handle(post(PUBLISH));
  assertEquals(res.status, 404);
  assertEquals(await res.json(), { error: "not_found", message: "Book not found." });
  assertEquals(calls.slot.length, 0);
  assertEquals(calls.loadVersion, 0);
  assertEquals(calls.copies.length, 0);
  assertEquals(calls.record.length, 0);
});

Deno.test("ownership: a visible book of another owner is 404 too (RLS is not trusted alone)", async () => {
  for (const action of ["publish", "unpublish"]) {
    const { handle, calls } = fake({ book: baseBook({ owner_id: OTHER }) });
    const res = await handle(post({ ...PUBLISH, action }));
    assertEquals(res.status, 404, action);
    assertEquals(calls.copies.length + calls.record.length + calls.clear.length, 0, action);
  }
});

Deno.test("ownership: a lookup error is a generic 500", async () => {
  const { handle } = fake({ bookError: true });
  const res = await handle(post(PUBLISH));
  assertEquals(res.status, 500);
  assertEquals((await res.json()).message, "Publishing failed. Try again.");
});

Deno.test("rate limit maps to 429", async () => {
  const { handle, calls } = fake({ slotError: { code: "P0001", message: "rate_limited" } });
  const res = await handle(post(PUBLISH));
  assertEquals(res.status, 429);
  assertEquals((await res.json()).error, "rate_limited");
  assertEquals(calls.slot, [USER]);
  assertEquals(calls.copies.length, 0);
});

// --------------------------------------------------------------- publish ---

Deno.test("stripHidden / collectAssetNames: hidden images never get copied", () => {
  const names = collectAssetNames(stripHidden(structuredClone(MANIFEST)));
  assertEquals(names, ["img1.webp", "img3.png"]);
  assertEquals((stripHidden(structuredClone(MANIFEST)).blocks as unknown[]).length, 4);
});

Deno.test("coverPlan: custom first, then parsed, else none", () => {
  const custom = coverPlan(baseBook({ custom_cover_id: "d0000000-0000-4000-8000-000000000001" }));
  assertEquals(custom.key, "covers/d0000000-0000-4000-8000-000000000001");
  assertEquals(custom.files[1], [`${USER}/${BOOK}/covers/d0000000-0000-4000-8000-000000000001-192.png`, "cover-192.png"]);
  assertEquals(coverPlan(baseBook()).key, "p1");
  assertEquals(coverPlan(baseBook({ parsed_cover_prefix: null })), { key: null, files: [] });
  let threw = false;
  try {
    coverPlan(baseBook({ parsed_cover_prefix: "../x" }));
  } catch {
    threw = true;
  }
  assert(threw, "an invalid prefix from the database is refused");
});

Deno.test("publish: copies referenced images and the cover, records, deletes the old files", async () => {
  const { handle, calls } = fake({
    files: {
      [`${BOOK}/${OLD_PUB}`]: ["cover.webp", "cover-192.png", "cover-512.png"],
      [`${BOOK}/${OLD_PUB}/assets`]: ["old.webp"],
    },
  });
  // Extra body fields (owner, paths) are ignored: paths come from the books row.
  const res = await handle(post({ ...PUBLISH, owner_id: OTHER, paths: ["x/y"] }));
  assertEquals(res.status, 200);
  assertEquals(await res.json(), {
    publication: { id: NEW_PUB, version: 3, published_at: "2026-12-17T10:00:00Z", path: "/b/my-book" },
  });
  assertEquals(calls.copies.map((c) => `${c.from.bucket}:${c.from.path} -> ${c.to.bucket}:${c.to.path}`).sort(), [
    `book_images:${USER}/${BOOK}/p1/cover-192.png -> published:${BOOK}/${NEW_PUB}/cover-192.png`,
    `book_images:${USER}/${BOOK}/p1/cover-512.png -> published:${BOOK}/${NEW_PUB}/cover-512.png`,
    `book_images:${USER}/${BOOK}/p1/cover.webp -> published:${BOOK}/${NEW_PUB}/cover.webp`,
    `book_images:${USER}/${BOOK}/p1/img1.webp -> published:${BOOK}/${NEW_PUB}/assets/img1.webp`,
    `book_images:${USER}/${BOOK}/p1/img3.png -> published:${BOOK}/${NEW_PUB}/assets/img3.png`,
  ]);
  assertEquals(calls.record, [{
    p_book_id: BOOK,
    p_publication_id: NEW_PUB,
    p_user_id: USER,
    p_version: 3,
    p_revision: 42,
    p_cover_key: "p1",
  }]);
  assertEquals(calls.removed, [{
    bucket: "published",
    paths: [
      `${BOOK}/${OLD_PUB}/cover.webp`,
      `${BOOK}/${OLD_PUB}/cover-192.png`,
      `${BOOK}/${OLD_PUB}/cover-512.png`,
      `${BOOK}/${OLD_PUB}/assets/old.webp`,
    ],
  }]);
});

Deno.test("publish: a failed delete of the old files still succeeds (left for the sweep)", async () => {
  const { handle, calls } = fake({ removeFails: true, files: { [`${BOOK}/${OLD_PUB}/assets`]: ["old.webp"] } });
  const res = await handle(post(PUBLISH));
  assertEquals(res.status, 200);
  assert(calls.errors.some((e) => e.includes("sweep")), "the failure is logged");
});

Deno.test("publish: a book without a version or with an invalid manifest copies nothing", async () => {
  const noVersion = fake({ book: baseBook({ current_version: null }) });
  const r1 = await noVersion.handle(post(PUBLISH));
  assertEquals(r1.status, 409);
  assertEquals((await r1.json()).error, "not_allowed");
  const invalid = fake({ problem: "Block 3: id is missing or invalid." });
  const r2 = await invalid.handle(post(PUBLISH));
  assertEquals(r2.status, 422);
  const body = await r2.json();
  assertEquals(body.error, "invalid_manifest");
  assert(String(body.message).includes("Block 3"), "the problem is shown");
  assertEquals(invalid.calls.copies.length, 0);
  assertEquals(invalid.calls.record.length, 0);
});

Deno.test("rollback: a failed copy removes what was copied and keeps the old publication", async () => {
  const { handle, calls } = fake({ failCopyOn: (to) => to.path.endsWith("/assets/img3.png") });
  const res = await handle(post(PUBLISH));
  assertEquals(res.status, 500);
  assertEquals((await res.json()).error, "unknown");
  assertEquals(calls.record.length, 0, "record_publication is never called");
  assertEquals(calls.removed.length, 1);
  const removed = calls.removed[0];
  assertEquals(removed.bucket, "published");
  assert(removed.paths.length > 0, "copied files are removed");
  assert(removed.paths.every((p) => p.startsWith(`${BOOK}/${NEW_PUB}/`)), "only the new publication's files");
  assertEquals(
    [...removed.paths].sort(),
    calls.copies.map((c) => c.to.path).sort(),
    "every attempted copy is rolled back",
  );
});

Deno.test("rollback: a version_conflict from record_publication removes the copies", async () => {
  const { handle, calls } = fake({ record: { data: null, error: { code: "P0001", message: "version_conflict" } } });
  const res = await handle(post(PUBLISH));
  assertEquals(res.status, 409);
  assertEquals((await res.json()).error, "version_conflict");
  assertEquals(calls.removed.length, 1);
  assert(calls.removed[0].paths.every((p) => p.startsWith(`${BOOK}/${NEW_PUB}/`)), "old files untouched");
});

Deno.test("rollback: a lost answer is checked before removing anything", async () => {
  const lost = { data: null, error: { code: "", message: "fetch failed" } };
  const committed = fake({ record: lost, publicationExists: true });
  const r1 = await committed.handle(post(PUBLISH));
  assertEquals(r1.status, 200, "the publication exists: success");
  assertEquals(committed.calls.removed.length, 0, "nothing is removed (old files left for the sweep)");

  const notCommitted = fake({ record: lost, publicationExists: false });
  const r2 = await notCommitted.handle(post(PUBLISH));
  assertEquals(r2.status, 500);
  assertEquals(notCommitted.calls.removed.length, 1, "copies are rolled back");
});

// ------------------------------------------------------------- unpublish ---

Deno.test("unpublish: clears and deletes the files; a failed delete is not an error", async () => {
  const ok = fake({ files: { [`${BOOK}/${OLD_PUB}`]: ["cover.webp"] } });
  const r1 = await ok.handle(post({ action: "unpublish", book_id: BOOK }));
  assertEquals(r1.status, 200);
  assertEquals(await r1.json(), { publication: null });
  assertEquals(ok.calls.clear, [[BOOK, USER]]);
  assertEquals(ok.calls.removed, [{ bucket: "published", paths: [`${BOOK}/${OLD_PUB}/cover.webp`] }]);

  const failing = fake({ removeFails: true, files: { [`${BOOK}/${OLD_PUB}`]: ["cover.webp"] } });
  assertEquals((await failing.handle(post({ action: "unpublish", book_id: BOOK }))).status, 200);

  const notPublished = fake({ clear: { data: null, error: null } });
  assertEquals((await notPublished.handle(post({ action: "unpublish", book_id: BOOK }))).status, 200);
  assertEquals(notPublished.calls.removed.length, 0);

  const gone = fake({ clear: { data: null, error: { code: "P0001", message: "not_found" } } });
  assertEquals((await gone.handle(post({ action: "unpublish", book_id: BOOK }))).status, 404);
});
