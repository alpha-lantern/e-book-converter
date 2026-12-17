# Phase 3 editor: publishing, covers, web addresses

This file covers the editor part of [CONTRACTS.md](CONTRACTS.md) section 6 (and the custom cover in
section 4). It builds on [../phase-2/DEVELOPING.md](../phase-2/DEVELOPING.md), which still applies.
The backend side is in [BACKEND.md](BACKEND.md).

## Configuration

| Variable | Used for |
| --- | --- |
| `VITE_READER_URL` | Origin of the hosted reader, e.g. `https://read.example.org` (no path; a trailing `/` is dropped). The publishing panel shows and copies `VITE_READER_URL + /b/<slug>`. |

`VITE_READER_URL` is optional. Without it the panel shows only the path (`/b/<slug>`), a short hint that the
reader's address is not set up, and a "Copy address" button that copies the path. Set it in the editor's
build environment (Cloudflare Pages / Vercel project settings, or your local env file) like the other `VITE_*`
variables. It is public: it ends up in the JavaScript bundle.

## Publish flow

The publishing panel sits at the top of the book settings column on the book page.

1. **Status:** "Not published", or "Published on <date>". When the private book changed after publishing,
   the panel adds "Changes not yet published". That is `publication.isBehind`:
    - the current version is not the frozen one, or
    - `books.updated_at` is later than `published_at` (settings and cover changes bump `updated_at`).

   The backend never coalesces a save into the frozen version, so the first edit after publishing always
   makes a new version. Timestamps are compared to the microsecond (`publishRules.timestampMicros`),
   because `record_publication` writes `updated_at` and `published_at` in the same transaction.
2. **Rights:** "I have the rights to publish this book" must be ticked for every publish and update. It is
   cleared after each successful publish.
3. **Publish / Update published book:**
    - pending edits are saved first, and publishing stops when they cannot be;
    - then `backend.publish(bookId, { confirmRights: true })` calls the `publish-book` edge function;
    - the panel reloads the book to show the new state.
4. **Unpublish:** behind a confirmation dialog. It calls `publish-book` with `action: "unpublish"`.
5. **Copy link** as above, and one line saying published books are hidden from search engines for now.

Errors shown to the user:

| Code | Panel text |
| --- | --- |
| `rate_limited` | too many publish/unpublish calls in the last hour (20 per user per hour, every attempt counts) |
| `invalid_manifest` | the book breaks a reader rule, with the function's detail |
| `version_conflict` | the book changed while publishing; try again |
| `not_allowed` | the function's message, e.g. no converted version yet |
| `network`, `not_authenticated`, `not_found` | the usual texts |

**Deleting a published book** unpublishes it first, so its public files are removed. If that fails, the book
is kept and the library shows why.

## Web address (slug)

The address is in Settings → Details, below the book details.

- While unpublished it is editable. The format is checked in the browser with the server's rule
  (`^[a-z0-9]+(-[a-z0-9]+)*$`, at most 200 characters).
- Server errors show inline:
    - `slug_taken`, which includes `23505` on `books_slug_key` from a concurrent rename;
    - `not_allowed`.
- While published the field is read-only. A note explains that changing the address requires unpublishing,
  and that the current link would stop working.

## Covers

Settings → Cover shows the effective cover (custom, else the parsed first page, else a placeholder).

- **Upload cover:**
    - PNG, JPEG or WebP up to 10 MB;
    - `data/coverFiles.ts` decodes it with `createImageBitmap` and redraws it on a canvas, which strips all
      metadata;
    - it writes a WebP (longest side ≤ 1600 px, never upscaled) and 192 / 512 px square PNGs, centred on
      white;
    - images over 50 megapixels are refused before drawing, to protect low-memory devices;
    - browsers that cannot encode WebP get a clear error instead of a PNG the server would refuse.
- **Storing:** `uploadCover` uploads the three files to `book_images/<uid>/<book>/covers/<uuid>…` and calls
  `set_custom_cover`. Then it removes the previous custom files. If anything fails, it removes the new files.
- **Use first page:** `resetCover` calls `set_custom_cover(null)`, then removes the old files.
- **Library cards** show `coverUrl`, a signed URL valid for one hour, else a neutral placeholder. Signed cover
  URLs are cached per path inside the backend instance and reused until 10 minutes before they expire. A
  cover that fails to load falls back to the placeholder.

A published book keeps the cover it was published with until "Update published book".

## Mock mode

`?mock=1` implements all of this in memory:

- the rights check, the rate limit and the slug rules;
- `isBehind` and the no-coalescing rule;
- the public files and the frozen manifest, inspectable through `debug.publicFiles()` and
  `debug.publishedManifest()`.

The demo "Quiet Gardens" book has a parsed cover; "Bread Notes" has none.

## Tests

- `src/data/backend.contract.test.ts`:
    - the Phase 3 contract cases (publishing, slugs, covers) run against the mock;
    - they also run against Supabase with `CODEX_CONTRACT_SUPABASE=1`, which also needs the Phase 3
      migration and `supabase functions serve`;
    - the mock-only cases cover public files, the rate limit and delete-while-published.
- `src/data/coverFiles.test.ts`: validation, size maths, encoding with a fake canvas, slug and `isBehind`
  rules.
- `src/data/phase3Mapping.test.ts`: Postgres and edge-function error mapping, cover paths.
- `src/editor/PublishPanel.test.tsx`, `src/editor/BookSettings.test.tsx`, `src/screens/Library.test.tsx`: UI.

## Not verified against a live stack

These were type-checked and tested with fakes only:

- `functions.invoke('publish-book')` error bodies;
- Storage uploads under the cover INSERT policy;
- `set_custom_cover`'s metadata check, which needs Storage to record `mimetype` from the upload's
  `contentType`;
- the owner SELECT on `publications`.

Run the Supabase contract suite against a local stack before deploying.
