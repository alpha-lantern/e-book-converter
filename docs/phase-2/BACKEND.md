# Phase 2 backend: manifest versions and editor saves

This file covers the backend part of [CONTRACTS.md](CONTRACTS.md) sections 2 and 3. It is implemented in
`supabase/migrations/20261216000000_manifest_versions.sql`, with follow-ups in `20261217000000` and
`20261218000000_save_rate_limit_and_restore_validation.sql` (save rate limit, restore re-validation).

## What exists

| Object | Purpose |
| --- | --- |
| `manifest_versions` | Stores every `parse`, `edit` and `revert` of a book's manifest. Owners can SELECT their own rows. Clients have no write privileges. |
| `manifest_revision_seq` | Sequence for `revision`. A trigger gives each row a new value on every insert and every update. |
| `books.current_version`, `books.status_detail` | Written by the server only. Guard triggers and column grants block clients. |
| `books.enhancer_consent` | `boolean not null default false`. Owners can update it. |
| `save_manifest(p_book_id, p_base_revision, p_manifest)` | The editor's save path. `authenticated` only. At most 60 saves per user per minute (`20261218000000`). |
| `restore_version(p_book_id, p_version, p_base_revision)` | Copies an old version into a new `revert` version. `authenticated` only. Re-validates the version it restores (`20261218000000`). |
| `private.save_manifest_rate`, `private.take_save_slot(uuid)` | The save counters and the function that takes a slot. No client role (not even `service_role`) can reach the `private` schema. |
| `record_parse_version(p_book_id, p_version, p_manifest, p_parser_version)` | The parser's atomic commit. `service_role` only. |
| `codex_manifest_schema()` | Holds the embedded JSON Schema (see "Schema drift" below). |
| `codex_manifest_problem(jsonb)` | Runs the section 2 rules and the pg_jsonschema check. Returns NULL when the manifest is OK, otherwise a reason. |
| bucket `book_images` | Private, 10 MB per file, webp/png/jpeg only. Owners can SELECT and DELETE under `<owner_id>/` (DELETE since `20261217000000`). Only service_role uploads. |
| view `published_books` | Public columns of published books. anon and authenticated can SELECT it. anon no longer has SELECT on `books`. |
| `book_is_published(uuid)` | SECURITY DEFINER helper used by the public `codex_manifests` and `widgets` policies, since anon can no longer read `books`. |
| `private.backfill_manifest_versions()` | Backfills manifests into version 1. Idempotent, and no client role can execute it (`20261217000000`). |
| realtime | `books` is in `supabase_realtime`. RLS limits each owner to their own rows. |

## RPC errors

The RPCs raise SQLSTATE `P0001`. The **message is the error code**. The `DETAIL` holds a human-readable text, which PostgREST returns as `details`.

| `error.message` | When | Editor action |
| --- | --- | --- |
| `not_found` | Not signed in, the book does not exist, the book belongs to someone else (same answer, so book ids can't be probed), or the version to restore does not exist or was pruned. | Show "not found". |
| `version_conflict` | `p_base_revision` is not the revision of the current version. This includes NULL, a book that has no current version yet, and a new parse or another tab having saved since the book was loaded. | Reload the current version, then let the user re-apply their changes. |
| `invalid_manifest` | The manifest breaks a section 2 rule or the schema. `details` names the first problem, e.g. `Block 3: image src must be assets/<id>.<webp\|png\|jpg\|jpeg>.` For `restore_version`, the version to restore breaks one. | Show `details`. |
| `rate_limited` | `save_manifest` only: the user made more than 60 successful saves in the current one-minute window. | Autosave retries with backoff. |

Calls without the right privilege (anon calling `save_manifest`, or a client calling `record_parse_version`) fail with `42501`.

## Rules worth knowing

- **Coalescing:** a save updates the current version in place, with a new revision and the same number, when all three hold:
    - the current version is an `edit`;
    - it was created by the same user;
    - it was last updated less than 15 minutes ago.

  Otherwise the save inserts a new `edit` version with `base_version` = the current version, and copies `asset_prefix` from it. A save right after a restore therefore always creates a new version.
- **Pruning:**
    - After every save or restore, only the newest 20 `edit`/`revert` versions are kept.
    - `parse` versions and the current version are never pruned.
    - Restoring a pruned version gives `not_found`.
- **Books columns win** for `meta.title`, `meta.description`, `meta.author` and `meta.seo.{title,description,keywords}`:
    - `save_manifest`, `restore_version` and `record_parse_version` overwrite these fields from the books row before they store anything. `author` falls back to the manifest's value when the books column is NULL.
    - When a book is renamed, the hybrid-sync trigger updates `codex_manifests` only. It does not touch the current version, so the editor's revision does not change and its next autosave does not conflict.
    - **Known drift:** after a rename, those meta fields differ between `codex_manifests` and the current version until the next save. Nothing else differs.
- **Rate limit (`save_manifest`):**
    - 60 successful saves per user in a fixed one-minute window that starts with the first save. Autosave waits about 1.5 s after the last change, so typing produces at most about 40 saves a minute.
    - The slot is taken before the owner check, so saves to books the user does not own count too.
    - A save that fails (`version_conflict`, `invalid_manifest`, `not_found`, or `rate_limited` itself) does not count: the error rolls back the whole call, including its counter update. See "Known gaps".
- **Validation (`save_manifest` and, since `20261218000000`, `restore_version`):**
    - Explicit checks run first, so the error messages are precise:
        - ids;
        - duplicate ids;
        - content length;
        - image `src` and `alt`;
        - the `hidden` flag;
        - YouTube-only widgets;
        - links (`[text](url)` with `https:`, `http:` or `mailto:`, at most 2 000 chars, no whitespace or `<>"`);
        - 20 000 blocks;
        - 5 MB.
    - Then `extensions.jsonb_matches_schema()` runs against the embedded schema.
    - Parser output is now checked against the section 2 rules too (Phase 3): `sync_manifest.py` normalizes it and checks it with `engine/codex_engine/manifest_rules.py` before uploading anything, and `record_parse_version` rejects a manifest that fails `codex_manifest_problem()` with `invalid_manifest`. Too-large books fail with `too_large`. See [../phase-3/CONTRACTS.md](../phase-3/CONTRACTS.md) section 1.
    - Text in a PDF that happens to look like `[x](y)` with a non-http target is treated as an invalid link on save.
- **Parse commits:** `scripts/sync_manifest.py` does the following:
    1. It reads `max(version)+1` as N.
    2. It uploads the images to `book_images/<owner>/<book>/pN/`.
    3. It calls `record_parse_version(N)`, which inserts the version, sets `current_version`, refreshes `codex_manifests`, sets `status=completed`, and clears `error_log` and `status_detail`.
    4. If an editor save took N in the meantime, the call fails with `version_conflict`. The script then re-uploads under the next number and retries, up to 3 times.
    5. If the book was deleted in the meantime: when the books row is already gone before the upload, nothing is uploaded; when `record_parse_version` fails with `not_found`, the script removes every image it uploaded in this run (all attempted `pN/` folders). It then prints a notice and exits 0. If that removal fails, it exits 1 and the files stay until the sweep below removes them.

  Image srcs stay relative (`assets/<name>.webp`).
- **Progress (`status_detail`):**

  | Text | Set by | When |
  | --- | --- | --- |
  | `Queued` | `request_parse` | The book is queued. |
  | `Downloading the PDF` | the workflow | The download starts. |
  | `Converting the PDF (scanned pages are read with OCR, which takes longer)` | the workflow | Conversion starts. |
  | `Saving the book` | `sync_manifest.py` | Saving starts. |
  | NULL | completion or failure | The parse ends. |

    - The workflow passes only fixed stage keys and never free text.
    - It writes only while `status = processing`.
    - It is best effort and never fails the run.
- **Enhancer consent:**
    - `trigger-parser` reads `enhancer_consent` from the book with the caller's credentials. It sends `enhancer_consent: true|false` (strict boolean) in the dispatch payload.
    - `parse.yml` accepts only `true` or `false`; a missing value counts as false.
    - It runs `--enhance gemini` only when consent is true AND the repo variable `CODEX_ENHANCER` is `gemini`.
    - When `CODEX_REQUIRE_PAID_ENHANCER` is `true` and `CODEX_GEMINI_TIER` is not `paid`, the enhancer is skipped with a warning. The book still converts without it.
    - `GEMINI_API_KEY` (repo secret) is given only to the "Run Parser with AI enhancer" step, which runs only when enhancing.

- **Deleting a book** (`deleteBook` in `editor/src/data/supabase.ts`, mirrored by the mock):
    1. Owner check: the books row must belong to the signed-in user (`not_found` otherwise).
    2. Images: every object under `book_images/<owner>/<book>/` is listed through the Storage API (all `p<N>/` folders, nested folders, paginated by 1 000) and removed with `supabase.storage.from('book_images').remove([...paths])`, in batches of 1 000. The folder is listed again afterwards, because `remove()` skips objects it may not delete without reporting an error.
    3. PDF: the object in `raw_pdfs` named by `books.original_pdf_url` is removed, if it lies in the owner's folder.
    4. Only then is the books row deleted. `manifest_versions`, `codex_manifests` and the other child rows cascade.
    - **Partial failure:** if listing or removing any file fails, or anything is left, the row is **not** deleted. The editor shows a retryable error ("Codex could not remove all of this book's files, so the book was kept. Try deleting it again."). Some images may already be gone, so the book can show missing images until it is deleted for good. A retry picks up what is left.
    - Always delete through the Storage API. Supabase Storage refuses plain SQL deletes on `storage.objects` (trigger `protect_objects_delete`, unless `storage.allow_delete_query` is set). Removing the rows that way would also leave the files behind in the underlying object store.
    - **A book deleted while its parse is still running:** the parser can upload images after the editor listed the folder. `record_parse_version` then fails with `not_found` (it locks the books row, so it never writes for a deleted book), and `sync_manifest.py` removes its own uploads (step 5 of "Parse commits"). What a crash or a failed removal leaves behind is found by `supabase/scripts/sweep_orphaned_images.py` (below).

## Orphaned images sweep

`supabase/scripts/sweep_orphaned_images.py` lists every `book_images/<owner>/<book>/` folder with the service role, checks which books still exist, and reports the folders of books that don't.

```
NEXT_PUBLIC_SUPABASE_URL=… SUPABASE_SERVICE_ROLE_KEY=… python supabase/scripts/sweep_orphaned_images.py          # dry run (default)
… python supabase/scripts/sweep_orphaned_images.py --apply                                                        # delete
```

- A non-local URL needs `--i-know-this-is-production` as well.
- Only folders whose owner and book names are UUIDs are considered, and each book is checked again right before its folder is removed.
- It is not scheduled anywhere; run it by hand when needed.

## Known gaps (accepted)

- **Orphaned images are only cleaned up by hand.** `sync_manifest.py` removes its own uploads when the book was deleted during the parse. If it crashes, or that removal fails, the files stay until someone runs the sweep script above.
- **Failed saves are not rate-limited.** A failing `save_manifest` call rolls back its counter update, so a client that keeps sending invalid or conflicting saves is never limited by it. Each such call still costs a validation run (bounded by the 5 MB limit). Counting failures needs a write that survives the rollback (for example a separate connection), or a limit in front of PostgREST. `restore_version` has no rate limit.

- **Published books lose their images in the dynamic reader until Phase 3.**
    - `codex_manifests` now holds relative srcs, and the files live in the private `book_images` bucket.
    - Phase 3's publish step closes this gap before anything ships. Nothing is public yet.
    - **Closed in Phase 3** (`20261219000000`): the public reads a frozen copy through `get_published_book`, and the live `codex_manifests` / `widgets` policies are gone. See [../phase-3/BACKEND.md](../phase-3/BACKEND.md).
- **OCR progress is not reported live.** OCR runs inside the conversion step, and that step has no Supabase secrets by design. The "Converting" text mentions OCR instead.
- **`published_books` runs with the view owner's rights** (`security_invoker = false`). This is on purpose, because anon has no SELECT on `books`. The Supabase linter flags it as a "security definer view".
- **The backfill leaves some image srcs alone.** It rewrites only srcs that are this book's own public `book_assets` URLs.
    - `private.backfill_manifest_versions()` returns `unmatched_srcs = true` for the books whose srcs did not match, and lists them in a NOTICE.
    - Those books can't be saved until the block is fixed or the book is re-parsed.
    - `20261216000000` runs the backfill inline. `20261217000000` calls the function again, which is a no-op once everything is backfilled.
    - Its behaviour on real rows is covered by `supabase/tests/database/book_images_and_backfill.test.sql`.

## Schema drift check

The schema embedded in SQL is the generated `codex.schema.json` tightened by a fixed transform (`supabase/scripts/sql_manifest_schema.py`). The transform:
- makes `id` required, using the section 2 pattern;
- adds the content, alt and src rules;
- adds `hidden`;
- adds the YouTube-only widget rules;
- adds `maxItems`.

The generated schema is looked up in this order:
1. `$CODEX_SCHEMA_PATH`;
2. `packages/codex-ui/src/types/`;
3. `reader/src/types/`.

```
python supabase/scripts/sql_manifest_schema.py --check   # exit 1 on drift
python supabase/scripts/sql_manifest_schema.py           # print the schema to embed
```

When the models change, put the printed schema in a **new** migration. That migration should `CREATE OR REPLACE FUNCTION public.codex_manifest_schema()` with the same `$codex_schema$` quoting. The check reads the newest migration that defines the function. `engine/tests/test_sql_manifest_schema.py` runs the check in pytest, together with behaviour tests of the tightened schema. Those behaviour tests are skipped when the Python `jsonschema` package is missing.

## Running the tests

These commands use the local stack only. Never use `--linked`.

```
supabase start                 # needs Docker
supabase db reset              # applies all migrations to the LOCAL database
supabase test db               # pgTAP: supabase/tests/database/*.test.sql

cd engine && python -m pytest  # Python: sync_manifest, run_parser, backfill script, workflow, drift check
deno test supabase/functions/trigger-parser/validation_test.ts
```

## Deploy order (owner)

Run these from your own linked checkout.

1. **pg_jsonschema:** check that it is available (Dashboard → Database → Extensions). The migration enables it in schema `extensions`.
2. **Migrations:** `supabase db push` applies `20261216000000`, `20261217000000` and `20261218000000`. Save the output and look for the backfill NOTICE. Run this right before step 3. Once the migration is applied, anon can no longer read `books`, so the reader's public paths must already use `published_books` (agent A's reader change).
3. **Reader:** deploy the reader change at the same time as step 2.
4. **Image backfill:**
    - Dry run first: `NEXT_PUBLIC_SUPABASE_URL=… SUPABASE_SERVICE_ROLE_KEY=… python supabase/scripts/backfill_book_images.py --i-know-this-is-production`.
    - Then repeat with `--apply`.
    - The script is idempotent. Skip this step if nobody has parsed books with images.
5. **Edge function:** `supabase functions deploy trigger-parser`. It now sends `enhancer_consent`.
6. **Workflow and scripts:** merge `parse.yml` and `scripts/` to the default branch, because `repository_dispatch` runs the default branch's workflow.
    - Do this right after step 2.
    - The old `sync_manifest.py` still works against the new schema, but it writes `codex_manifests` without creating a version.
    - Avoid parsing books between steps 2 and 6.
7. **Repo settings:**
    - Variables: `CODEX_ENHANCER` (unset means off; `gemini` turns it on), `CODEX_REQUIRE_PAID_ENHANCER=false` for now, `CODEX_GEMINI_TIER=free|paid`.
    - Secret: `GEMINI_API_KEY`, only if you turn the enhancer on.
