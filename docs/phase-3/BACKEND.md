# Phase 3 backend: publishing, covers, public reads

This file covers the backend part of [CONTRACTS.md](CONTRACTS.md) sections 2, 3 and 5. It builds on
[../phase-2/BACKEND.md](../phase-2/BACKEND.md), which still applies.

- Migration: `supabase/migrations/20261219000000_publishing_and_covers.sql`
- pgTAP: `supabase/tests/database/publishing.test.sql` (older test files were updated for the new rules)
- Edge function: `supabase/functions/publish-book/` (`handler.ts` logic, `index.ts` wiring, `handler_test.ts`)
- Sweep: `supabase/scripts/sweep_orphaned_images.py --scope published|all`

## What exists

| Object | Purpose |
| --- | --- |
| `books.parsed_cover_prefix` | `'pN'` of the latest parse that produced a cover. Set by `record_parse_version(..., p_has_cover => true)`. |
| `books.custom_cover_id` | uuid of the custom cover under `book_images/<owner>/<book>/covers/`. Set by `set_custom_cover` only. |
| `books.current_publication` | FK to `publications(id)`, `ON DELETE SET NULL`. Set by the publication RPCs only. |
| CHECK `books_published_has_publication` | `is_published` true implies `current_publication` is set. The migration unpublished every book that was marked published without a frozen copy. |
| `publications` | One row per published book: `id, book_id, version, manifest, cover, published_at, published_by`. The manifest has hidden blocks removed and `meta` merged from the books row at publish time. Owners can SELECT their own row; nobody else, anon included. Writes: service_role only. |
| `record_publication(...)` | Freezes the current version. service_role only (the function). |
| `clear_publication(...)` | Unpublishes. service_role only. |
| `take_publish_slot(p_user_id)` | Publish/unpublish rate limit, 20 calls per user per hour. service_role only. Counters in `private.publish_rate`. |
| `set_custom_cover(p_book_id, p_cover_id)` | Owner sets or clears the custom cover. `authenticated` only. |
| `get_published_book(p_slug)` | The hosted reader's data source. `anon`, `authenticated`, `service_role`. |
| view `published_books` | Now from the publication: `id, slug, title, description, author, seo_title, seo_description, seo_tags, updated_at, publication_id, published_at, has_cover`. service_role only since `20261221000000`: nobody can list published books through the API; readers use `get_published_book(slug)`. |
| `books_slug_in_use(p_slug, p_book_id)` | Used by the books update guard (RLS hides other users' books). Executable by `authenticated`, so a client can also call it to check a slug before saving. |
| `codex_strip_hidden(jsonb)`, `codex_cover_key(books)` | Helpers for the RPCs. service_role only. |
| bucket `published` | **Public** read, 10 MB, webp/png/jpeg. No storage policies at all: anon and authenticated can neither write nor list. |
| policy "Owners can upload custom covers" | `book_images` INSERT for `authenticated`, only `<own uid>/<own book>/covers/<uuid>.webp`, `<uuid>-192.png`, `<uuid>-512.png`. No UPDATE policy, so no overwrites. |

**Removed:**

- the policies "Public can view manifests for published books" (`codex_manifests`) and "Public can view widgets for published books" (`widgets`), and anon's SELECT on both tables. Live data is never public.
- the core policy "Public can view published books" on `books`. It let any signed-in user read every column of other users' published books. Nothing used it: the editor filters by `owner_id`, and the public reads `get_published_book`.
- `authenticated`'s UPDATE on `books.is_published`.

**Changed:**

- `record_parse_version` has a fifth parameter, `p_has_cover boolean DEFAULT false`. It now rejects manifests that fail `codex_manifest_problem()` with `invalid_manifest` (the stored, meta-merged manifest is checked). The 4-argument function was dropped, not overloaded, so both old positional calls and PostgREST named-argument calls without `p_has_cover` keep working.
- `save_manifest` never coalesces into the version that is frozen in the publication. The first save after publishing always creates a new version, so `publication.version !== currentVersion` reliably means "changed since publishing".
- `authenticated` can UPDATE `books.slug`, through the guard below.
- `published_books` shows the **frozen** title, description, author and SEO fields (from the publication's `meta`), not the live books columns. `updated_at` is now the publication time. Only books with a publication are listed.

## RPC signatures

All errors: SQLSTATE `P0001`, `message` = the error code, `details` = a human-readable text (safe to show).
Missing privileges give `42501`.

```sql
-- service_role (publish-book function)
take_publish_slot(p_user_id uuid) RETURNS void
    -- rate_limited | not_found (unknown user)

record_publication(p_book_id uuid, p_publication_id uuid, p_user_id uuid,
                   p_version integer, p_revision bigint, p_cover_key text)
  RETURNS TABLE (id uuid, version integer, published_at timestamptz, slug text, previous_id uuid)
    -- not_found        book missing or not owned by p_user_id
    -- version_conflict p_version / p_revision is not the current version, or p_cover_key is not
    --                  the effective cover ('covers/<custom id>', 'pN' or NULL), or no current version
    -- invalid_manifest the frozen manifest fails codex_manifest_problem()

clear_publication(p_book_id uuid, p_user_id uuid) RETURNS uuid   -- the removed publication id, or NULL
    -- not_found

record_parse_version(p_book_id uuid, p_version integer, p_manifest jsonb, p_parser_version text,
                     p_has_cover boolean DEFAULT false)
  RETURNS TABLE (version integer, revision bigint)
    -- not_found | version_conflict | invalid_manifest (new)

-- authenticated (editor)
set_custom_cover(p_book_id uuid, p_cover_id uuid) RETURNS void   -- p_cover_id NULL clears
    -- not_found     not signed in, or not the owner
    -- invalid_file  one of <id>.webp, <id>-192.png, <id>-512.png is missing under
    --               <owner>/<book>/covers/, larger than 5 MB, or not image/webp (cover) / image/png (icons)

-- anon, authenticated (reader)
get_published_book(p_slug text) RETURNS jsonb
    -- NULL for unknown and unpublished slugs alike; otherwise
    -- { book_id, publication_id, slug, published_at, manifest, has_cover,
    --   asset_base: "published/<book>/<publication>/" }
```

Reader call: `GET <SUPABASE_URL>/rest/v1/rpc/get_published_book?p_slug=<slug>` (or POST with `{"p_slug": ...}`) with the anon key. The body is the JSON object, or `null`. Image URL: `<SUPABASE_URL>/storage/v1/object/public/<asset_base><src>`, e.g. `.../public/published/<book>/<pub>/assets/x.webp`; the cover is `<asset_base>cover.webp`, `cover-192.png`, `cover-512.png` when `has_cover`.

Editor reads for the publishing panel: `publications` (owner SELECT) gives `id, version, published_at`; `books.current_publication`, `books.updated_at`, `books.custom_cover_id`, `books.parsed_cover_prefix` give the rest. `set_custom_cover` and every settings change bump `books.updated_at`, so `books.updated_at > published_at` covers "settings or cover changed".

## Slug changes (editor `updateBook({ slug })`)

The editor updates `books.slug` directly (`.from('books').update({ slug })`). The guard trigger `books_guard_update` answers:

| Case | PostgREST error (HTTP 400 unless noted) | Map to |
| --- | --- | --- |
| book is published | `code: "P0001"`, `message: "not_allowed"`, `details: "Unpublish the book before changing its address."` | `not_allowed` |
| not `^[a-z0-9]+(-[a-z0-9]+)*$` or over 200 chars | `code: "P0001"`, `message: "invalid_slug"`, `details: "Use lowercase letters, digits and single hyphens (at most 200 characters)."` | not a `BackendErrorCode`; validate client-side with the same regex, else treat as `unknown` with `details` |
| another book has it | `code: "P0001"`, `message: "slug_taken"`, `details: "Another book already uses this address."` | `slug_taken` |
| two renames to the same slug at the same moment (race past the check) | **HTTP 409**, `code: "23505"`, `message: "duplicate key value violates unique constraint \"books_slug_key\""`, `details: "Key (slug)=(<slug>) already exists."` | `slug_taken` (match `code === '23505'` and `message` containing `books_slug_key`) |

`is_published`, `current_publication`, `custom_cover_id` and `parsed_cover_prefix` can't be written by clients (`42501`).

## Edge function `publish-book`

`POST /functions/v1/publish-book` with the user's JWT (`supabase.functions.invoke('publish-book', { body })`).

```json
{ "action": "publish" | "unpublish", "book_id": "<uuid>", "confirm_rights": true }
```

Steps:

1. Origin check (`ALLOWED_ORIGINS`, same handling as `trigger-parser`), JWT verified with `auth.getUser`.
2. The body is validated: `action`, a lowercase uuid `book_id`, and for publish `confirm_rights === true` (a real boolean). Any other field is ignored.
3. Ownership: the books row is read with the caller's JWT (RLS) and `owner_id` is compared with the user id. Anything else is 404.
4. `take_publish_slot` (every attempt counts, including ones that fail later).
5. Publish:
    1. the current version is loaded with the service role;
    2. `codex_manifest_problem` is checked;
    3. hidden blocks are stripped;
    4. the remaining image srcs are collected;
    5. images are copied from `book_images/<owner>/<book>/<asset_prefix>/` to `published/<book>/<new id>/assets/`, and the effective cover to `published/<book>/<new id>/cover.webp`, `cover-192.png`, `cover-512.png`. Four copies run at a time;
    6. `record_publication`;
    7. the previous publication's files are deleted.

    If anything fails before step 6 commits, the copied files are removed and the old publication stays. If the RPC's answer is lost (a network error), the function first checks whether the publication row exists: if it does, the publish succeeded, and nothing is removed.
6. Unpublish: `clear_publication`, then the files are deleted. A failed delete is only logged.

Every storage path comes from database rows (`books.owner_id`, `books.id`, `manifest_versions.asset_prefix`, the cover columns) and is re-validated against fixed patterns before use.

### Responses

| Status | Body `error` | When |
| --- | --- | --- |
| 200 | (none) | publish: `{ "publication": { "id", "version", "published_at", "path": "/b/<slug>" } }`; unpublish: `{ "publication": null }` (also when the book was not published) |
| 400 | `not_allowed` | publish without `confirm_rights: true` |
| 400 | `unknown` | malformed JSON or unknown `action` |
| 401 | `not_authenticated` | missing or invalid JWT |
| 403 | `not_allowed` | browser origin not in `ALLOWED_ORIGINS` |
| 404 | `not_found` | invalid `book_id`, unknown book, or another user's book |
| 405 / 413 | `unknown` | wrong method, body over 4 KB |
| 409 | `not_allowed` | the book has no converted version yet |
| 409 | `version_conflict` | the book (version, revision or cover) changed while publishing; retrying once is safe |
| 422 | `invalid_manifest` | the current version breaks a section 2 rule; `message` names the problem |
| 429 | `rate_limited` | more than 20 publish/unpublish calls in the hour |
| 500 | `unknown` | anything else, including a failed image copy ("Could not copy the book's images. Try again.") |

Every error body is `{ "error": <code>, "message": <safe text> }`. Details go to the function log only.

With `supabase.functions.invoke`, a non-2xx answer arrives as a `FunctionsHttpError`. Read the body with `await error.context.json()` to get `error` and `message`.

## Orphaned published files

`supabase/scripts/sweep_orphaned_images.py` now has `--scope images|published|all`. The default is `images`, the old behaviour.

```
NEXT_PUBLIC_SUPABASE_URL=… SUPABASE_SERVICE_ROLE_KEY=… python supabase/scripts/sweep_orphaned_images.py --scope all          # dry run
… python supabase/scripts/sweep_orphaned_images.py --scope all --apply [--i-know-this-is-production]
```

- A `published/<book>/<publication>/` folder is removed only when its publication row is missing. The row is checked again right before removal.
- None of the folder's files may have changed in the last `--min-age-minutes` (default 60). A publish that is still copying has no row yet, so this protects it. Files with unreadable timestamps count as recent.
- Orphans come from failed deletes after unpublish or republish, failed rollbacks, a lost RPC answer (the old files stay), and books deleted while published.

## Tests

| Suite | Count | Run |
| --- | --- | --- |
| `supabase/tests/database/publishing.test.sql` | 116 | `supabase test db` (CI job "Database (migrations + pgTAP)") |
| `supabase/functions/publish-book/handler_test.ts` | 17 | `deno test --no-lock supabase/functions/` (CI job "Edge functions (Deno tests)", which also runs trigger-parser's 10) |
| `supabase/tests/scripts/test_sweep_published.py` | 9 | `python -m pytest supabase/tests/scripts` (CI job "Engine tests") |

## Deploy steps (owner)

Run these from your own linked checkout, in this order.

1. **Migration:** `supabase db push` applies `20261219000000_publishing_and_covers.sql`.
    - Any book marked published before this has no frozen copy: the migration makes it private.
    - From this point anon can no longer read `codex_manifests`, so the old dynamic reader path stops working. Deploy the reader's `get_published_book` change (reader agent) together with this step.
2. **Function:** `supabase functions deploy publish-book`. Keep `verify_jwt` on (the default).
3. **CORS:** `ALLOWED_ORIGINS` is a project-wide secret shared with `trigger-parser`. If it is already set to the editor's origin, nothing to do. Otherwise: `supabase secrets set ALLOWED_ORIGINS=https://<editor origin>`. Unset means localhost only. `SUPABASE_URL`, `SUPABASE_ANON_KEY` and `SUPABASE_SERVICE_ROLE_KEY` are provided automatically.
4. **Parser:** merge the parser change that calls `record_parse_version(..., p_has_cover => true)` after this. Until then, parses work as before, without covers. Parses whose output breaks a section 2 rule now fail with `invalid_manifest` instead of producing an unsavable version. The parser agent's normalization closes that.
5. **Now and then:** run the sweep with `--scope all` (dry run first).

## Known gaps

- **Images that are missing from storage block publishing.** If a referenced `assets/x` file does not exist in `book_images/<owner>/<book>/pN/`, the copy fails and the publish returns 500. The book can be published again after the block is fixed or the book is re-parsed.
- **Deleting a published book leaves its public files** until the sweep runs (the publication row cascades away, the files don't). The URLs are unguessable, but anyone who had them can still load the images. The editor's `deleteBook` should call `unpublish` first.
- **Custom cover uploads:**
    - The INSERT policy checks size and MIME only when Storage passes the metadata with the insert. `set_custom_cover` always checks them.
    - Uploads that are never confirmed by `set_custom_cover`, or that it refuses, stay in `covers/` until the editor removes them or the book is deleted. The images sweep only covers deleted books.
- **The rate limit counts attempts**, not successes, because the slot is taken in its own transaction before any work. A user who hits errors 20 times in an hour waits until the window resets.
- **Large books:** copies run four at a time, one Storage API call per image. Books with many hundreds of images may come close to the edge-function time limit. This was not measured.
- **Not run against a live stack:** with no Docker here, the function was tested with fakes only. Cross-bucket `copy(..., { destinationBucket })` and `list` were not exercised against real Storage; `index.ts` was type-checked locally (Deno 2.5.6), not in CI.
- **`books_slug_in_use` is callable by signed-in users.** It reveals whether a slug exists. The unique index reveals the same thing through 23505.
- **`published_books.updated_at` changed meaning:** it is now the publication time, so it no longer changes when the private book is edited.
