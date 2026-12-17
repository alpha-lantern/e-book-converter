# Phase 3 contracts: publishing, covers, offline reading

Binding for every agent working on Phase 3. `docs/phase-2/CONTRACTS.md` still applies; where this file
says otherwise, this file wins. Change a rule here first, through the orchestrator.

Decisions (confirmed 2026-12-17, plan: "Codex Phase 3 plan" doc):

1. **Frozen copy.** Publishing is intentional. Later edits stay private until the creator presses "Update published book".
2. **One hosted reader** serves every published book at `/b/<slug>`, rendered on request. Hosting on the author's own infrastructure is a later phase, so the static single-book build must keep working.
3. **Offline:** a reader installs a book from its page. A downloadable site comes later.
4. **noindex stays on** for published books until the owner says otherwise.
5. **Hosting:** the reader runs on Cloudflare Pages.

Branch: `revamp/phase-3` (from `revamp/phase-2`). One PR per piece against it. Agents never merge.

## 1. Conversions within the editor's limits

- **Same rules as saves:** the parser's output must pass phase-2 section 2 as `save_manifest` checks it, so every converted version can be saved and restored.
- **Long text:** a text block over 20 000 chars of `content` is split into consecutive blocks of the same type. Split at a paragraph break, else a sentence end, else whitespace, else hard at 20 000. Only the first part keeps the original `id`; the others get new ids.
- **Links:** a link whose URL breaks the link rule becomes its plain text.
- **Ids:** every block gets an id matching section 2.
- **Too large:** a book that still exceeds 20 000 blocks or 5 MB fails the parse. It gets error code `too_large`, and `error_log` reads "This PDF is too large for one book (<n> blocks / <size> MB; the limits are 20 000 blocks and 5 MB). Split it into smaller PDFs."
- **One rule set in Python:** `engine/codex_engine/manifest_rules.py` implements section 2 (`problems(manifest) -> list[str]`, `normalize(manifest) -> manifest`). It must agree with `codex_manifest_problem()` in SQL; tests share fixtures with the pgTAP cases where practical.
- **Checked before anything is uploaded:** `scripts/sync_manifest.py` normalizes and checks before uploading.
- **Database backstop:** `record_parse_version` also runs `codex_manifest_problem()` and rejects with `invalid_manifest`.

## 2. Storage layout

All in the private `book_images` bucket unless marked public.

| Path | Written by | Contents |
| --- | --- | --- |
| `<owner>/<book>/pN/<asset>.<ext>` | parser (service role) | images of parse version N (phase 2) |
| `<owner>/<book>/pN/cover.webp`, `cover-192.png`, `cover-512.png` | parser | parsed cover (section 4) |
| `<owner>/<book>/covers/<cover_id>.webp`, `<cover_id>-192.png`, `<cover_id>-512.png` | editor (owner, new INSERT policy limited to this folder) | custom cover |
| **public** bucket `published`: `<book>/<publication_id>/assets/<asset>.<ext>` | publish function (service role) | images the frozen copy uses |
| **public** bucket `published`: `<book>/<publication_id>/cover.webp`, `cover-192.png`, `cover-512.png` | publish function | the cover at publish time |

- **`published` bucket settings:** public read. MIME types limited to image/webp, image/png, image/jpeg. No INSERT, UPDATE or DELETE for anon or authenticated: only the service role writes.
- **Unguessable public paths:** they contain the publication id (uuid v4). An unpublished book has no files in `published`.
- **Custom cover uploads:** at most 5 MB a file, MIME as above. `cover_id` is a uuid. Only the book's owner can write to their own `<owner>/<book>/covers/`.

## 3. Database (owner: backend agent)

- **New migration(s)** with timestamps after `20261218000000`; never edit old ones.
- **`books` columns:**
    - `parsed_cover_prefix text null`: `'pN'` of the latest parse that produced a cover;
    - `custom_cover_id uuid null`;
    - `current_publication uuid null` (FK to publications, `ON DELETE SET NULL`).
- **`record_parse_version`:** gains `p_has_cover boolean DEFAULT false`. When true it sets `parsed_cover_prefix = 'pN'`. It also validates with `codex_manifest_problem()` (section 1).
- **`publications` table:** `id uuid pk`, `book_id uuid fk ON DELETE CASCADE`, `version int`, `manifest jsonb`, `cover boolean`, `published_at timestamptz`, `published_by uuid`.
    - At most one row per book; a new publish replaces the old row.
    - The frozen manifest has hidden blocks removed. Image srcs stay relative (`assets/x.webp`).
    - `meta` holds the book's public settings at publish time: title, author, description, SEO fields.
- **Publication RPCs (service role only):**
    - `record_publication(...)`;
    - `clear_publication(book)`.

  Both run in one transaction with the `books` update: `is_published`, `current_publication`.
- **Publishing only through the function:** `authenticated` loses UPDATE on `books.is_published`.
- **Slugs:** `authenticated` gains UPDATE on `books.slug`.
    - A guard refuses a slug change while the book is published, with `not_allowed`.
    - The existing slug format check stays. The unique index gives `slug_taken`; map 23505 on slug to that code.
- **Custom covers:** `set_custom_cover(p_book uuid, p_cover_id uuid null)`, owner only. It checks that the three files exist under the owner's `covers/` folder before setting the column. On clearing or replacing, the editor removes the old files through the Storage API.
- **Public reads:**
    - **Drop the live leak:** drop the policy "Public can view manifests for published books" on `codex_manifests`, and the matching widgets policy. Live data must never be public.
    - **`get_published_book(p_slug text)`:** callable by anon. Returns null for unknown or unpublished slugs (same answer for both). Otherwise it returns:
        - `book_id`, `publication_id`, `slug`, `published_at`;
        - the frozen `manifest`;
        - `has_cover`;
        - `asset_base`, the public path prefix `published/<book>/<publication_id>/`.
    - **`published_books` view:** add `publication_id`, `published_at` and `has_cover`. Since `20261221000000` it is service_role only: a published book is reachable only through its link, never by listing.
- **Rate limit:** publish and unpublish together, at most 20 calls per user per hour. Counters go in `private`, like `save_manifest_rate`.
- **pgTAP:** every new rule gets a test. Include anon trying to:
    - read `codex_manifests`, `publications` and `books` of a published book;
    - read `get_published_book` for an unpublished slug;
    - write to `published`.

## 4. Covers

- **Parsed cover (parser agent):**
    - Render PDF page 1.
    - `cover.webp`: longest side 1600 px, quality 80.
    - `cover-192.png` and `cover-512.png`: the page centred on a square, padded with the page's dominant edge colour, or white when unsure.
    - Upload them with the version's images and call `record_parse_version(..., p_has_cover => true)`.
    - A failure to render the cover must not fail the parse: log a warning and pass false.
- **Custom cover (editor agent):**
    - The browser re-encodes the chosen file with a canvas, which strips metadata. It writes `.webp` (longest side 1600) and the two square PNGs.
    - It uploads them under `covers/<new uuid>`, calls `set_custom_cover`, then removes the previous custom files.
    - Accept image/png, image/jpeg and image/webp up to 10 MB before re-encoding.
- **Effective cover:** custom if set, else parsed, else none. The library, settings and title page use it. On publish the function copies the effective cover's three files into the publication.

## 5. Publish function (owner: backend agent)

Supabase edge function `publish-book`. POST with JSON `{ "action": "publish" | "unpublish", "book_id": uuid, "confirm_rights"?: true }`. It requires the user's JWT and uses the same CORS handling as `trigger-parser` (`ALLOWED_ORIGINS`).

- **Ownership:** a user-JWT client reads `books`, so RLS proves ownership. Anything else returns 404 `not_found`.
- **Publish:**
    1. `confirm_rights !== true` → 400 `not_allowed`.
    2. Load the current version.
    3. Run `codex_manifest_problem`; a problem → 422 `invalid_manifest`.
    4. Remove hidden blocks.
    5. Collect the image srcs still referenced.
    6. Copy each from `book_images/<owner>/<book>/<asset_prefix>/` to `published/<book>/<new id>/assets/`, and copy the effective cover.
    7. `record_publication`.
    8. Delete the previous publication's files.

    Any failure before step 7 removes the files it copied and leaves the old publication untouched.
- **Unpublish:** `clear_publication`, then delete the files. A failed file delete is logged and retried by the sweep (below), never shown as a failure: the book is already private.
- **Responses:**
    - success: `{ publication: { id, version, published_at, path: "/b/<slug>" } }`;
    - errors: `{ error: <BackendErrorCode>, message }` with a safe message.
- **Rate limit** comes from section 3.
- **Sweep:** `supabase/scripts/sweep_orphaned_images.py` also removes `published/<book>/<id>/` folders whose publication row is gone. Dry run stays the default.
- **Deno tests** for validation, ownership failure and the copy rollback.

## 6. Editor (owner: editor agent; interface: `editor/src/data/backend.ts`, orchestrator)

- **New interface parts:** `PublicationInfo`, `CoverSource`, `CoverFiles`, `BookSummary.coverUrl`, `BookDetails.coverSource` and `.publication`, `slug` in `EditableBookFields`, the error codes `not_allowed` and `slug_taken`, and the methods `publish`, `unpublish`, `uploadCover` and `resetCover`. Implement all of them in `mock.ts` and `supabase.ts`, and add them to the contract tests.
- **`isBehind`:** true when `publication.version !== currentVersion`, or `books.updated_at > published_at`, or the cover changed after `published_at`.
- **Publishing panel:** on the book page, showing:
    - status: unpublished, or published at a time with "Changes not yet published" when `isBehind`;
    - **Publish** / **Update published book**, behind a checkbox "I have the rights to publish this book" that must be ticked each time;
    - **Unpublish**, with a confirmation;
    - **Copy link**: `VITE_READER_URL` + `path`;
    - one line saying published books are hidden from search engines for now.
- **Cover:** in settings, shown with Upload and Use first page (`resetCover`). The library cards show `coverUrl`.
- **Slug:** editable in settings while unpublished; read-only with a note while published.

## 7. Hosted reader (owner: reader agent)

- **SSR:** Astro in server mode for `/b/[slug]` with the Cloudflare adapter. The static single-book build (`PUBLIC_MANIFEST_URL`) must still build and work; keep it as a separate build mode or keep the existing pages prerendered.
- **Data:** `/b/[slug]` calls `get_published_book` with the anon key over REST.
    - Unknown → 404 page, the same for unpublished.
    - Image srcs resolve against `<SUPABASE_URL>/storage/v1/object/public/<asset_base>`.
- **Head:**
    - `<title>`: `seo.title || title`;
    - description;
    - Open Graph: `og:title`, `og:description`, `og:type=book`, `og:image` = the absolute public `cover.webp` when `has_cover`;
    - canonical = the page URL;
    - noindex as in phase 2 (`PUBLIC_NOINDEX`).
- **Title page:** the cover, when there is one, above the title and author.
- **Install per book:**
    - `/b/[slug]/manifest.webmanifest`:
        - `name` = title, `short_name` ≤ 12 chars;
        - `start_url` and `scope` = `/b/<slug>/`;
        - icons = the cover PNGs, else the default Codex icons.
    - A service worker served at `/b/[slug]/sw.js`, scope `/b/<slug>/`, caches the page, its JS and CSS, and every image of the publication in a cache named `codex-<publication_id>`. When a newer publication id is seen online, it deletes the old caches for that slug.
    - An "Available offline" indicator, plus a short help line that some browsers (Safari) may clear offline books after weeks without use.
    - The global reader-wide PWA must not conflict: scope it to the static build only.
- **Caching:** HTML `Cache-Control: public, max-age=0, s-maxage=60`. Images get `Cache-Control: public, max-age=86400`: paths are unique per publication, and one day bounds how long a takedown takes.
- **Live preview page:** `preview.astro` reads `codex_manifests` as anon, which section 3 removes. Delete it; the editor has its own preview.
- **CSP:**
    - `img-src` self, the Supabase origin and YouTube thumbnails;
    - `frame-src` `https://www.youtube-nocookie.com`;
    - `script-src` self;
    - delivered through `_headers` or middleware.

## 8. Ownership while agents run in parallel

| Area | Owner |
| --- | --- |
| `engine/`, `scripts/sync_manifest.py`, `scripts/run_parser.py`, `.github/workflows/parse.yml` | parser agent |
| `supabase/` (migrations, tests, functions, scripts) | backend agent |
| `reader/`, `packages/codex-ui/` | reader agent |
| `editor/` (except `backend.ts`) | editor agent |
| `e2e/`, `.github/workflows/ci.yml` | integration (orchestrator) |
| this file, `editor/src/data/backend.ts`, root lockfile | orchestrator |

Merge order: backend, then parser (it calls the new `record_parse_version` parameter), then reader and editor.
