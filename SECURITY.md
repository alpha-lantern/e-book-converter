# Security Policy

## Reporting a vulnerability

Please **do not** open a public issue for security problems.

Report vulnerabilities privately by opening a
[GitHub security advisory](../../security/advisories/new) on this repository
(Security tab -> "Report a vulnerability"). Include the affected component, steps
to reproduce, and the impact you expect. We will acknowledge the report, keep you
updated while we investigate, and credit you in the advisory if you wish.

Never include real credentials, access tokens or other people's data in a report.

## Threat model: PDF parser pipeline

```
admin app --(user JWT)--> trigger-parser edge function --(GitHub token)-->
repository_dispatch "parse-pdf" --> .github/workflows/parse.yml
  -> scripts/download_pdf.py   (service-role key)
  -> codex_engine.main         (no secrets; parses the untrusted PDF, writes manifest + assets/)
  -> scripts/sync_manifest.py  (service-role key; uploads assets, stores the manifest)
```

Assets: the Supabase service-role key (bypasses Row Level Security), users' private
PDFs in the `raw_pdfs` bucket, and each user's books/manifests.

Assumptions and controls:

- **Every user is untrusted.** Sign-up is open, so any registered account can call
  the edge function. The function requires a valid user JWT, strictly validates
  `book_id` (UUID) and `storage_path` (`<user_id>/<name>_<uuid>.pdf`), requires the
  path to be inside the caller's own folder, and checks with the caller's own
  credentials (RLS applies) that the book exists, is owned by the caller and
  references exactly that file. Errors returned to clients are generic.
- **The dispatch payload is untrusted.** Anyone holding a GitHub token for this
  repository can send a `repository_dispatch`. The workflow never interpolates
  payload values into shell code (they are passed through `env:`), re-validates
  them, and `download_pdf.py` re-checks book ownership in the database before
  touching storage. Both scripts fail closed.
- **PDF contents are untrusted.** The parsing step runs without secrets. The
  manifest is validated against the `CodexManifest` schema before it is stored.
- **OCR runs on untrusted PDFs.** Pages without a usable text layer are rendered to
  images and read by Tesseract (built into PyMuPDF; the workflow installs only the
  `tesseract-ocr` and `tesseract-ocr-spa` packages, before the PDF is downloaded).
  A hostile PDF can make OCR expensive, so it is bounded: at most
  `CODEX_OCR_MAX_PAGES` pages (default 300) and `CODEX_OCR_MAX_SECONDS` of OCR time
  (default 600 s) per document, and each page is rendered at no more than 25
  megapixels (the DPI is lowered for oversized pages). PyMuPDF cannot interrupt one
  page in progress; that cost is bounded by the pixel cap, and the job's
  `timeout-minutes` is the last line of defence. OCR writes no files and gets no
  secrets. Tesseract and MuPDF are native code: keep PyMuPDF and the runner image
  up to date.
- **Parser output is untrusted, including image assets.** The v2 parser writes
  images to `assets/<id>.webp` next to the manifest. `sync_manifest.py` uploads only
  the files referenced by image blocks, and only if every `src` is exactly
  `assets/<name>.webp` with `<name>` matching `[A-Za-z0-9][A-Za-z0-9_-]{0,63}` (no `/`,
  `\`, `.` or `..`). Each file must be a regular file (symlinks are refused), start with
  the WebP signature, and stay within 10 MiB per file (the bucket limit), 200 MiB and
  1000 files per book. Files are uploaded with the service role as `image/webp` to
  `book_assets/<owner_id>/<book_id>/assets/<name>`, where `owner_id` is read from the
  `books` row (never from the dispatch payload or the manifest). Image `src` values are
  then rewritten to absolute public URLs before the manifest is stored; uploads happen
  first, so a stored manifest never points at a missing file. Any violation fails the
  whole sync with a generic message. The reader independently accepts only `https:`
  (or loopback `http:`), root-relative and manifest-relative image URLs.
- **Images in `book_assets` are public by URL, even for unpublished books.** The path
  contains two UUIDs, so it is unguessable but not secret: anyone who obtains the URL
  (e.g. from a shared preview or browser history) can fetch the image. Do not treat
  unpublished book images as confidential. Files of earlier parses of the same book that
  are no longer referenced are not deleted yet.
- **Scanned PDFs** (manifest warning `no_text_layer` and no text blocks) are not stored:
  the book is marked failed with a user-facing explanation.
- **Workflow logs are public** (public repository). Scripts print only generic
  messages and never echo payload values, file names, keys or upstream response
  bodies.
- **CORS** on the edge function is restricted to the origins listed in the
  `ALLOWED_ORIGINS` environment variable (local development origins only when it
  is unset). CORS is not an authentication mechanism; the JWT check is.
- Workflow permissions are read-only, runs are time-limited, and runs for the same
  book are serialized.
- **Parser dispatch is rate limited** in the database. The edge function calls
  `public.request_parse(book_id)` with the caller's JWT before dispatching. It
  re-checks ownership, enforces a per-book cooldown (2 minutes) and a per-user cap
  (20 requests per rolling 24 hours), records the request in `parse_requests` and
  sets the book back to `processing`. Rate-limited calls get HTTP 429. The limits
  are constants at the top of the function in
  `supabase/migrations/20261215000000_security_hardening.sql`; change them with a
  new migration. Actions in the workflows are pinned to commit SHAs.

## Threat model: database and storage

Clients (admin app, reader) talk to Postgres directly through PostgREST with the
anon key plus, for signed-in users, their JWT. Row Level Security and column
privileges are therefore the access control; the client code is not.

- **`books`**: owners can read, insert and delete their own books. A new book must
  have `status = 'processing'`, no `error_log`, not be published, a slug of the form
  `[a-z0-9]+(-[a-z0-9]+)*`, and an `original_pdf_url` that points into the caller's
  own `raw_pdfs/<user_id>/` folder (enforced by the `books_guard_insert` trigger).
  Owners can update only editorial columns: `title`, `description`, `author`,
  `seo_title`, `seo_description`, `seo_tags`, `is_published` (column privileges,
  plus the `books_guard_update` trigger as a second layer). `status` and
  `error_log` are written by the parser (service role) or by `request_parse()`;
  `slug`, `owner_id`, `original_pdf_url` and timestamps are immutable for users.
- **`codex_manifests`** are read-only for clients: owners read their own, anyone
  reads manifests of published books. Only the parser (service role, after
  validating against the `CodexManifest` schema) and the `sync_books_to_manifest`
  trigger write them. **The future React editor must save manifests through a
  validated server-side path (an RPC or edge function that re-validates the
  manifest), never by direct table writes**: published manifests are public, so an
  unvalidated write would publish arbitrary content.
- **`widgets`**: owners can write widgets for their own books only (checked on the
  parent book for both old and new rows); size limits apply. The reader must keep
  treating widget `config` as untrusted (render through typed components only).
- **`profiles`**: owners read their own profile and may update only `full_name`,
  `organization_name` and `avatar_url`. `plan_level` (feature access) and `id` are
  writable by trusted roles only; profiles are created by the sign-up trigger, and
  clients cannot insert or delete them.
- **`parse_requests`**: no client access.
- **Storage**: `raw_pdfs` is private, PDF only, 50 MB per file (the Supabase free
  tier's global upload cap); owners can upload, read and delete objects in their
  own `<user_id>/` folder and cannot overwrite them. `book_assets` is public for
  reads by URL, accepts PNG/JPEG/WebP/GIF/AVIF and WOFF/WOFF2 up to 10 MB (no SVG,
  which can carry script), and only the owner of a `<user_id>/` folder can write or
  list it.
