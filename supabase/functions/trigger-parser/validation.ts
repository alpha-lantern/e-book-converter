// Pure validation helpers for the trigger-parser edge function.
// No Deno/Supabase APIs here so they can be unit-tested in isolation.
//
// Keep the patterns in sync with:
//   - editor/src/data/uploadRules.ts (storage path naming, sanitizeName)
//   - scripts/pipeline_security.py
//   - .github/workflows/parse.yml

const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const UUID_RE = new RegExp(`^${UUID}$`);
// "<owner uuid>/<sanitized-name>_<uuid>.pdf" (extension keeps original casing).
const STORAGE_PATH_RE = new RegExp(
  `^(${UUID})/[a-z0-9]+(?:-[a-z0-9]+)*_${UUID}\\.[pP][dD][fF]$`,
);
export const MAX_STORAGE_PATH_LENGTH = 512;
export const RAW_PDF_BUCKET = "raw_pdfs";

export function isUuid(value: unknown): value is string {
  return typeof value === "string" && UUID_RE.test(value);
}

export function isValidStoragePath(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.length <= MAX_STORAGE_PATH_LENGTH &&
    !value.includes("..") &&
    !value.startsWith("/") &&
    !value.includes("\\") &&
    STORAGE_PATH_RE.test(value)
  );
}

/** Owner UUID (first path segment) of a valid storage path, else null. */
export function storagePathOwner(value: unknown): string | null {
  if (!isValidStoragePath(value)) return null;
  const match = STORAGE_PATH_RE.exec(value);
  return match ? match[1] : null;
}

/**
 * True when books.original_pdf_url references exactly this raw_pdfs object.
 * The editor stores getPublicUrl(), i.e. ".../object/public/raw_pdfs/<path>".
 */
export function pdfUrlMatchesPath(
  originalPdfUrl: unknown,
  storagePath: string,
): boolean {
  if (typeof originalPdfUrl !== "string" || !isValidStoragePath(storagePath)) {
    return false;
  }
  const withoutQuery = originalPdfUrl.split("?", 1)[0].split("#", 1)[0];
  return withoutQuery.endsWith(`/${RAW_PDF_BUCKET}/${storagePath}`);
}

export interface DispatchRequest {
  bookId: string;
  storagePath: string;
}

/** Validate the JSON body; returns null for anything malformed. */
export function parseDispatchRequest(body: unknown): DispatchRequest | null {
  if (typeof body !== "object" || body === null || Array.isArray(body)) {
    return null;
  }
  const { book_id: bookId, storage_path: storagePath } = body as Record<
    string,
    unknown
  >;
  if (!isUuid(bookId) || !isValidStoragePath(storagePath)) return null;
  return { bookId, storagePath };
}

export interface BookRow {
  id?: unknown;
  owner_id?: unknown;
  original_pdf_url?: unknown;
  enhancer_consent?: unknown;
}

/**
 * books.enhancer_consent as a strict boolean for the dispatch payload: only a
 * real `true` enables the AI enhancer; anything else (null, "true", 1) is false.
 * The workflow also requires the repository variable CODEX_ENHANCER=gemini.
 */
export function enhancerConsentFromBook(
  book: BookRow | null | undefined,
): boolean {
  return book?.enhancer_consent === true;
}

/**
 * Ownership decision. RLS alone is not enough: the "Public can view published
 * books" policy lets any user SELECT other users' published books, so the
 * owner must be compared explicitly.
 */
export function isAuthorizedDispatch(
  userId: string,
  request: DispatchRequest,
  book: BookRow | null | undefined,
): boolean {
  if (!isUuid(userId) || !book) return false;
  return (
    storagePathOwner(request.storagePath) === userId &&
    book.id === request.bookId &&
    book.owner_id === userId &&
    pdfUrlMatchesPath(book.original_pdf_url, request.storagePath)
  );
}

// ------------------------------------------------------- request_parse ----

export type RequestParseOutcome =
  | "rate_limited"
  | "not_found"
  | "unauthorized"
  | "error";

/**
 * Map the SQLSTATE raised by public.request_parse() (see
 * supabase/migrations/20261215000000_security_hardening.sql) to an outcome.
 * PostgREST forwards "PTxxx" codes as the error code. 42501 (no EXECUTE
 * privilege) only happens for non-authenticated roles.
 */
export function classifyRequestParseError(
  code: string | null | undefined,
): RequestParseOutcome {
  switch (code) {
    case "PT429":
      return "rate_limited";
    case "PT404":
      return "not_found";
    case "PT401":
    case "42501":
      return "unauthorized";
    default:
      return "error";
  }
}

// ---------------------------------------------------------------- CORS ----

/**
 * Parse ALLOWED_ORIGINS (comma-separated exact origins, e.g.
 * "https://admin.example.com,https://app.example.com").
 * Unset/empty means local development only: http://localhost:<any port>
 * and http://127.0.0.1:<any port>.
 */
export function parseAllowedOrigins(raw: string | undefined | null): string[] {
  return (raw ?? "")
    .split(",")
    .map((o) => o.trim().replace(/\/+$/, ""))
    .filter((o) => o.length > 0 && o !== "*");
}

const LOCAL_DEV_ORIGIN_RE = /^http:\/\/(localhost|127\.0\.0\.1)(:\d{1,5})?$/;

export function isOriginAllowed(
  origin: string | null,
  allowed: string[],
): boolean {
  if (!origin) return false;
  if (allowed.length === 0) return LOCAL_DEV_ORIGIN_RE.test(origin);
  return allowed.includes(origin);
}

export function corsHeaders(
  origin: string | null,
  allowed: string[],
): Record<string, string> {
  const headers: Record<string, string> = { Vary: "Origin" };
  if (origin && isOriginAllowed(origin, allowed)) {
    headers["Access-Control-Allow-Origin"] = origin;
    headers["Access-Control-Allow-Headers"] =
      "authorization, x-client-info, apikey, content-type";
    headers["Access-Control-Allow-Methods"] = "POST, OPTIONS";
    headers["Access-Control-Max-Age"] = "600";
  }
  return headers;
}
