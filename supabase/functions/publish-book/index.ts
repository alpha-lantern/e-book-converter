// publish-book: publishes (freezes a public copy of) or unpublishes a book.
// POST { "action": "publish" | "unpublish", "book_id": "<uuid>", "confirm_rights"?: true }
// Contract: docs/phase-3/CONTRACTS.md section 5. Logic: handler.ts.
//
// Environment variables:
//   SUPABASE_URL, SUPABASE_ANON_KEY, SUPABASE_SERVICE_ROLE_KEY
//                     provided automatically by Supabase
//   ALLOWED_ORIGINS   comma-separated browser origins allowed by CORS (the
//                     editor's origin). Unset = local dev only
//                     (http://localhost:*, http://127.0.0.1:*). "*" is ignored.
//
// Two clients:
//   * a user client (anon key + the caller's JWT): verifies the user and reads
//     the books row under RLS, which proves ownership;
//   * a service-role client: everything else (manifest version, storage
//     copies and deletes, the record_publication / clear_publication /
//     take_publish_slot RPCs). It never receives anything from the request
//     body except the validated book id.

import { createClient, type SupabaseClient } from "npm:@supabase/supabase-js@2";
import { parseAllowedOrigins } from "../trigger-parser/validation.ts";
import {
  type BookRow,
  type DbResult,
  makeHandler,
  type PublishDeps,
  type RecordedPublication,
  type VersionRow,
} from "./handler.ts";

const SUPABASE_URL = Deno.env.get("SUPABASE_URL");
const SUPABASE_ANON_KEY = Deno.env.get("SUPABASE_ANON_KEY");
const SUPABASE_SERVICE_ROLE_KEY = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
const ALLOWED_ORIGINS = parseAllowedOrigins(Deno.env.get("ALLOWED_ORIGINS"));

// One day: paths are unique per publication, but after unpublishing, browsers and the
// Storage CDN may keep serving cached copies until this expires (takedown bound).
const PUBLISHED_CACHE_CONTROL = "public, max-age=86400";
const LIST_PAGE = 1000;
const REMOVE_BATCH = 1000;
const BOOK_COLUMNS = "id, owner_id, slug, current_version, custom_cover_id, parsed_cover_prefix, current_publication";

const clientOptions = { auth: { persistSession: false, autoRefreshToken: false } };

function userClient(token: string): SupabaseClient {
  return createClient(SUPABASE_URL!, SUPABASE_ANON_KEY!, {
    ...clientOptions,
    global: { headers: { Authorization: `Bearer ${token}` } },
  });
}

function asResult<T>(res: { data: unknown; error: unknown }): DbResult<T> {
  if (res.error) {
    const e = res.error as { code?: string; message?: string; details?: string };
    return { data: null, error: { code: e.code, message: e.message, details: e.details } };
  }
  return { data: res.data as T, error: null };
}

function makeDeps(admin: SupabaseClient): PublishDeps {
  return {
    async getUserId(token) {
      // getUser() checks the JWT with the Auth server (an anon-key JWT passes
      // the gateway's verify_jwt but has no user).
      const { data, error } = await userClient(token).auth.getUser(token);
      return error ? null : data?.user?.id ?? null;
    },
    async readBookAsUser(token, bookId) {
      return asResult<BookRow | null>(
        await userClient(token).from("books").select(BOOK_COLUMNS).eq("id", bookId).maybeSingle(),
      );
    },
    async takePublishSlot(userId) {
      return asResult(await admin.rpc("take_publish_slot", { p_user_id: userId }));
    },
    async loadVersion(bookId, version) {
      return asResult<VersionRow | null>(
        await admin.from("manifest_versions")
          .select("version, revision, asset_prefix, manifest")
          .eq("book_id", bookId).eq("version", version).maybeSingle(),
      );
    },
    async manifestProblem(manifest) {
      return asResult<string | null>(await admin.rpc("codex_manifest_problem", { p_manifest: manifest }));
    },
    async copyObject(from, to) {
      // A publication's files never change under its path (a new publish gets
      // a new uuid folder), so browsers and the CDN may keep them for a year.
      // copyMetadata: false applies the override; the MIME type is kept.
      const { error } = await admin.storage.from(from.bucket).copy(from.path, to.path, {
        destinationBucket: to.bucket,
        copyMetadata: false,
        metadata: { cacheControl: PUBLISHED_CACHE_CONTROL },
      });
      return { error };
    },
    async removeObjects(bucket, paths) {
      for (let i = 0; i < paths.length; i += REMOVE_BATCH) {
        const { error } = await admin.storage.from(bucket).remove(paths.slice(i, i + REMOVE_BATCH));
        if (error) return { error };
      }
      return { error: null };
    },
    async listFiles(bucket, prefix) {
      const names: string[] = [];
      for (let offset = 0;; offset += LIST_PAGE) {
        const { data, error } = await admin.storage.from(bucket).list(prefix, { limit: LIST_PAGE, offset });
        if (error || !data) return { data: null, error: error ?? new Error("no data") };
        // Folders come back with id null.
        names.push(...data.filter((e) => e.id !== null && typeof e.name === "string").map((e) => e.name));
        if (data.length < LIST_PAGE) return { data: names, error: null };
      }
    },
    async recordPublication(args) {
      return asResult<RecordedPublication | null>(await admin.rpc("record_publication", args).maybeSingle());
    },
    async publicationExists(id) {
      const res = asResult<{ id: string } | null>(
        await admin.from("publications").select("id").eq("id", id).maybeSingle(),
      );
      return res.error ? res : { data: res.data !== null, error: null };
    },
    async clearPublication(bookId, userId) {
      return asResult<string | null>(
        await admin.rpc("clear_publication", { p_book_id: bookId, p_user_id: userId }),
      );
    },
    newId: () => crypto.randomUUID(),
    log: {
      error: (message, extra) => console.error(message, extra ?? {}),
      warn: (message, extra) => console.warn(message, extra ?? {}),
    },
  };
}

let handler: ((req: Request) => Promise<Response>) | null = null;

Deno.serve((req) => {
  if (!SUPABASE_URL || !SUPABASE_ANON_KEY || !SUPABASE_SERVICE_ROLE_KEY) {
    console.error("publish-book misconfigured: SUPABASE_URL, SUPABASE_ANON_KEY or SUPABASE_SERVICE_ROLE_KEY is missing");
    return new Response(JSON.stringify({ error: "unknown", message: "Publishing failed. Try again." }), {
      status: 500,
      headers: { "Content-Type": "application/json" },
    });
  }
  handler ??= makeHandler(makeDeps(createClient(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, clientOptions)), {
    allowedOrigins: ALLOWED_ORIGINS,
  });
  return handler(req);
});
