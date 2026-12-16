// trigger-parser: dispatches the GitHub "parse-pdf" workflow for a book.
//
// Security model (see SECURITY.md):
//   1. The caller must present a valid Supabase user JWT (Authorization header).
//   2. book_id / storage_path are strictly validated (validation.ts).
//   3. The storage path must live under the caller's own user-id folder.
//   4. The book is read with the CALLER's auth context (RLS applies) and must
//      be owned by the caller and reference exactly that storage path.
//   5. books.enhancer_consent (read in step 4) is sent as a strict boolean
//      in the dispatch payload; the workflow decides whether to enhance.
//   6. public.request_parse() (caller's context) enforces the per-book
//      cooldown and per-user daily cap and requeues the book; rate-limited
//      calls get HTTP 429.
//   Only then is the repository_dispatch sent. Clients receive generic error
//   messages; details are logged server-side only.
//
// Environment variables:
//   SUPABASE_URL, SUPABASE_ANON_KEY  provided automatically by Supabase
//   GITHUB_PAT                       token allowed to send repository_dispatch
//   GITHUB_OWNER, GITHUB_REPO        target repository
//   ALLOWED_ORIGINS                  comma-separated browser origins allowed by
//                                    CORS, e.g. "https://admin.example.com".
//                                    Unset = local dev only (http://localhost:*,
//                                    http://127.0.0.1:*). "*" is ignored.
//
// The former "Database Webhook" payload ({ record: {...} }) is no longer
// accepted: nothing in this repository configures such a webhook.

import { createClient } from "npm:@supabase/supabase-js@2";
import {
  classifyRequestParseError,
  corsHeaders,
  enhancerConsentFromBook,
  isAuthorizedDispatch,
  isOriginAllowed,
  parseAllowedOrigins,
  parseDispatchRequest,
} from "./validation.ts";

const SUPABASE_URL = Deno.env.get("SUPABASE_URL");
const SUPABASE_ANON_KEY = Deno.env.get("SUPABASE_ANON_KEY");
const GITHUB_PAT = Deno.env.get("GITHUB_PAT");
const GITHUB_OWNER = Deno.env.get("GITHUB_OWNER");
const GITHUB_REPO = Deno.env.get("GITHUB_REPO");
const ALLOWED_ORIGINS = parseAllowedOrigins(Deno.env.get("ALLOWED_ORIGINS"));

const MAX_BODY_BYTES = 4096;

function json(
  status: number,
  body: Record<string, unknown>,
  cors: Record<string, string>,
): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { ...cors, "Content-Type": "application/json" },
  });
}

Deno.serve(async (req) => {
  const origin = req.headers.get("Origin");
  const cors = corsHeaders(origin, ALLOWED_ORIGINS);

  // Browsers always send Origin on cross-origin requests; reject unknown ones
  // before doing any work. Native clients (no Origin) rely on JWT auth below.
  if (origin && !isOriginAllowed(origin, ALLOWED_ORIGINS)) {
    return json(403, { error: "Origin not allowed" }, cors);
  }
  if (req.method === "OPTIONS") {
    return new Response(null, { status: 204, headers: cors });
  }
  if (req.method !== "POST") {
    return json(405, { error: "Method not allowed" }, cors);
  }

  if (
    !SUPABASE_URL || !SUPABASE_ANON_KEY || !GITHUB_PAT || !GITHUB_OWNER ||
    !GITHUB_REPO
  ) {
    console.error(
      "trigger-parser misconfigured: one of SUPABASE_URL, SUPABASE_ANON_KEY, GITHUB_PAT, GITHUB_OWNER, GITHUB_REPO is missing",
    );
    return json(500, { error: "Internal error" }, cors);
  }

  try {
    // --- 1. Authenticate the caller -------------------------------------
    const authHeader = req.headers.get("Authorization") ?? "";
    const token = authHeader.match(/^Bearer\s+(\S+)$/i)?.[1];
    if (!token) {
      return json(401, { error: "Unauthorized" }, cors);
    }
    const supabase = createClient(SUPABASE_URL, SUPABASE_ANON_KEY, {
      global: { headers: { Authorization: `Bearer ${token}` } },
      auth: { persistSession: false, autoRefreshToken: false },
    });
    // getUser() validates the JWT against the Auth server (an anon-key JWT
    // passes the gateway's verify_jwt check but has no user, so it fails here).
    const { data: userData, error: userError } = await supabase.auth.getUser(
      token,
    );
    const userId = userData?.user?.id;
    if (userError || !userId) {
      return json(401, { error: "Unauthorized" }, cors);
    }

    // --- 2. Validate input ----------------------------------------------
    const raw = await req.text();
    if (raw.length > MAX_BODY_BYTES) {
      return json(413, { error: "Request too large" }, cors);
    }
    let body: unknown;
    try {
      body = JSON.parse(raw);
    } catch {
      return json(400, { error: "Invalid request" }, cors);
    }
    const request = parseDispatchRequest(body);
    if (!request) {
      return json(400, { error: "Invalid request" }, cors);
    }

    // --- 3. Authorize via the DB with the caller's context (RLS applies) --
    const { data: book, error: bookError } = await supabase
      .from("books")
      .select("id, owner_id, original_pdf_url, enhancer_consent")
      .eq("id", request.bookId)
      .maybeSingle();
    if (bookError) {
      console.error("trigger-parser: book lookup failed", bookError.message);
      return json(500, { error: "Internal error" }, cors);
    }
    if (!isAuthorizedDispatch(userId, request, book)) {
      console.warn("trigger-parser: authorization denied", {
        user: userId,
        book: request.bookId,
      });
      // Same response for "missing" and "not yours" to avoid ID probing.
      return json(404, { error: "Not found" }, cors);
    }

    // --- 4. Rate limit + requeue (DB, caller's context) ------------------
    // request_parse() re-checks ownership, enforces the per-book cooldown and
    // per-user daily cap, records the request and sets status=processing.
    // It is the only way a user can (re)queue a book.
    const { data: allowed, error: rpcError } = await supabase.rpc(
      "request_parse",
      { p_book_id: request.bookId },
    );
    if (rpcError) {
      const outcome = classifyRequestParseError(rpcError.code);
      if (outcome === "rate_limited") {
        return json(429, { error: "Too many requests, try again later" }, cors);
      }
      if (outcome === "not_found") {
        return json(404, { error: "Not found" }, cors);
      }
      if (outcome === "unauthorized") {
        return json(401, { error: "Unauthorized" }, cors);
      }
      console.error("trigger-parser: request_parse failed", rpcError.code);
      return json(500, { error: "Internal error" }, cors);
    }
    if (allowed !== true) {
      console.error("trigger-parser: request_parse returned a non-true value");
      return json(500, { error: "Internal error" }, cors);
    }

    // --- 5. Dispatch the workflow ----------------------------------------
    const dispatchUrl =
      `https://api.github.com/repos/${encodeURIComponent(GITHUB_OWNER)}/${
        encodeURIComponent(GITHUB_REPO)
      }/dispatches`;
    const ghResponse = await fetch(dispatchUrl, {
      method: "POST",
      headers: {
        "Authorization": `Bearer ${GITHUB_PAT}`,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        event_type: "parse-pdf",
        client_payload: {
          book_id: request.bookId,
          storage_path: request.storagePath,
          // Strict boolean; parse.yml re-validates it (only "true" / "false").
          enhancer_consent: enhancerConsentFromBook(book),
        },
      }),
    });

    if (!ghResponse.ok) {
      const errorText = await ghResponse.text();
      console.error(
        `trigger-parser: GitHub dispatch failed: ${ghResponse.status} - ${errorText}`,
      );
      return json(502, { error: "Failed to start parser" }, cors);
    }

    return json(200, { success: true, message: "Parser workflow dispatched" }, cors);
  } catch (error) {
    console.error("trigger-parser: unexpected error", error);
    return json(500, { error: "Internal error" }, cors);
  }
});
