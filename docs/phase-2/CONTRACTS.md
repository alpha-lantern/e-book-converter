# Phase 2 contracts

Shared agreements for the Phase 2 work (React editor). Every Phase 2 branch
builds against this file. Change it only through the orchestrator.

Plan and decisions: the "Codex Phase 2 plan: the React editor" doc.
All Phase 2 decisions were confirmed on 2026-12-16 (section 6).

## 1. Repo layout

```
package.json            npm workspaces root: ["packages/*", "reader", "editor"]
packages/codex-ui/      shared React: block renderers, list/figure layout, inline
                        text rendering, safe URL helpers, manifest types
reader/                 Astro public reader + PWA export (consumes codex-ui)
editor/                 React 19 + Vite + TypeScript web app (consumes codex-ui)
supabase/               migrations, pgTAP tests, edge functions
```

- **Package name:** `@codex/ui`, version `0.0.0`, private, license AGPL-3.0-only.
- **Entry point:** codex-ui exports ESM TypeScript source. There is no build step, so consumers compile it with their own Vite/Astro.
- **Styling:** Tailwind 4 classes. Consumers must include codex-ui's sources in their Tailwind `@source`.
- **Manifest types:** the generated types move to `packages/codex-ui/src/types/`. `scripts/gen_types.py` writes there and `--check` checks there. `reader/src/types/` re-exports them, so existing imports keep working.
- **Lockfile:** one `package-lock.json` at the root.
- **CI commands:** each workspace exposes `npm run -w <name> check`, `test` and `build`. The CI workflow file is owned by agent E. The other agents list the commands they need in their PR description.

## 2. Manifest rules the editor relies on

- **Block ids:**
    - Parser output may omit `id`.
    - The editor gives every block a stable id when it loads a manifest: the existing one, otherwise `b-<random 10 chars>`.
    - Saved manifests must have a unique, non-empty `id` on every block, at most 64 chars matching `[A-Za-z0-9_-]`.
- **`bbox` and `page`:** `bbox` is required by the schema. Blocks the editor creates use `{"x0":0,"y0":0,"x1":0,"y1":0}` and no `page`.
- **Inline text:** `content` supports `***bold italic***`, `**bold**`, `*italic*` and links `[text](url)`. It is HTML-escaped before rendering.
    - **Links:** the URL must be `https:`, `http:` or `mailto:`, at most 2 000 chars, with no whitespace or `<>"` characters.
    - **Rendering:** links render as `<a href rel="nofollow noopener noreferrer" target="_blank">`.
    - **Invalid links:** the reader renders them as plain text, and `save_manifest` rejects them.
- **Images:**
    - `src` is relative: `assets/<asset_id>.<webp|png|jpg|jpeg>`, with `asset_id` matching `[A-Za-z0-9_-]{1,64}`.
    - The editor never writes absolute URLs into a manifest.
    - `alt` is a string of at most 500 chars.
- **Widgets:** `type: "widget"`, `content: ""`, `properties: {"kind": "youtube", "video_id": "<11 chars [A-Za-z0-9_-]>", "title"?: "<≤200 chars>"}`. No other widget kinds or properties are accepted in Phase 2. The reader renders this with `YouTubeEmbed`, which loads the video only on click.
- **Hidden blocks:** `properties.hidden: true` on any block. The reader skips it; the editor shows it dimmed.
- **Limits:**
    - 20 000 blocks per manifest;
    - 20 000 chars of `content` per block;
    - 5 MB serialized manifest.

## 3. Database: versions and saves

New migration(s) after `20261215000000_security_hardening.sql`.

```
manifest_versions
  id            uuid pk default gen_random_uuid()
  book_id       uuid not null references books(id) on delete cascade
  version       int  not null                -- 1, 2, 3... per book
  source        text not null check (source in ('parse','edit','revert'))
  base_version  int  null                    -- version an edit/revert started from
  asset_prefix  text not null                -- storage folder of the images, e.g. 'p1'
  manifest      jsonb not null
  parser_version text null
  revision      bigint not null              -- concurrency token, from a sequence; changes on every write
  created_by    uuid null references profiles(id) on delete set null
  created_at    timestamptz not null default now()
  updated_at    timestamptz not null default now()
  unique (book_id, version)

books: + current_version int null, + status_detail text null (worker progress text)
```

- **RLS:**
    - Owners can SELECT their books' versions. Nobody else can.
    - Clients have no INSERT/UPDATE/DELETE. All writes go through the RPCs below, or through service_role (the parser).
- **Current copy:** `codex_manifests` stays as a copy of the current version, kept in sync by the RPCs and the parser sync. This way the existing reader paths keep working.
- **`save_manifest(p_book_id uuid, p_base_revision bigint, p_manifest jsonb) returns table(version int, revision bigint)`:**
    - SECURITY DEFINER, `search_path = ''`, EXECUTE for `authenticated` only.
    - **Owner check:** the book must belong to `auth.uid()`, otherwise error `not_found`.
    - **Concurrency check:** `p_base_revision` must equal the current version's `revision`, otherwise error `version_conflict`.
    - **Validation:** the manifest must pass the schema check (pg_jsonschema `jsonb_matches_schema` with the generated schema) and every rule in section 2. Otherwise error `invalid_manifest`, with a `detail` the editor can show.
    - **Coalescing:** if the current version is `source='edit'`, was `created_by = auth.uid()`, and was last updated less than 15 minutes ago, it is updated in place: new revision, same version number. Otherwise a new `edit` version is inserted with `base_version` = the current version and `asset_prefix` copied from it, and it becomes current. This stops autosave from creating hundreds of versions.
    - **Pruning:** keep the newest 20 `edit`/`revert` versions per book. `parse` versions are never pruned.
    - **Errors:** raise with SQLSTATE `P0001` and the error code as the message, so the client can switch on `error.message`.
- **`restore_version(p_book_id uuid, p_version int, p_base_revision bigint) returns table(version int, revision bigint)`:** copies that version into a new `revert` version, which becomes current. Same owner and concurrency checks as `save_manifest`.
- **Parser sync (service_role):** every parse inserts a new `parse` version:
    - `asset_prefix = 'p' || version`;
    - images uploaded to the private bucket at `<owner_id>/<book_id>/<asset_prefix>/<asset_id>.<ext>`;
    - sets `books.current_version`, updates `codex_manifests`, and sets `status`.
    - The parser also writes `status_detail` progress text (for example "Running OCR") while it works.
- **Private bucket `book_images`:**
    - private, 10 MB per file, `image/webp`, `image/png` and `image/jpeg` only;
    - owners can SELECT objects under their own `<owner_id>/` folder;
    - clients cannot write (service_role only).
    - The editor shows images via `createSignedUrls` (TTL 1 h).
    - The existing public `book_assets` bucket is left for Phase 3 publishing.
- **Public columns:**
    - `anon` loses SELECT on `books`.
    - A view `public.published_books` exposes only `id, slug, title, description, author, seo_title, seo_description, seo_tags, updated_at` for `is_published` books. anon and authenticated have SELECT on it.
    - The reader's public paths switch to this view.
- **Realtime:** `books` is added to the `supabase_realtime` publication. RLS keeps each owner to their own rows.
- **Enhancer consent:**
    - `books.enhancer_consent boolean not null default false`, which owners can update.
    - `request_parse` passes it to the parse workflow in the dispatch payload, as a strict boolean.
    - The workflow runs `--enhance gemini` only when consent is true AND the repo variable `CODEX_ENHANCER` is `gemini`.
    - The workflow also refuses to run with the free tier when the variable `CODEX_REQUIRE_PAID_ENHANCER` is `true`. It defaults to `false` for the test phase.

## 4. Editor ↔ backend interface

`editor/src/data/backend.ts` defines `CodexBackend`. The editor UI talks only
to this interface:

- `editor/src/data/mock.ts` is an in-memory mock. It is used by component tests, the canvas work, and `?mock=1` dev mode.
- `editor/src/data/supabase.ts` is the real implementation.

Both must pass the same contract test suite (`editor/src/data/backend.contract.test.ts`).

## 5. Ownership while agents run in parallel

| Area | Owner |
| --- | --- |
| `packages/codex-ui/`, `reader/`, `scripts/gen_types.py` path change | A |
| `supabase/` (migrations, tests, functions), `scripts/sync_manifest.py`, `scripts/run_parser.py`, `.github/workflows/parse.yml` | B |
| `editor/` (except `editor/src/canvas/`) | C |
| `editor/src/canvas/` | D (starts after the prototype review) |
| `./dev`, `scripts/dev_worker.py`, `e2e/`, `.github/workflows/ci.yml` | E |
| root `package.json` / `package-lock.json` | A creates it; others add their workspace only; the orchestrator regenerates the lockfile at merge |
| this file, `editor/src/data/backend.ts` | orchestrator |

## 6. Decisions (2026-12-16)

- **Inline editing extras:** in scope.
    - find & replace across the book (undoable);
    - markdown shortcuts and a "/" menu;
    - links (rules in section 2);
    - multi-select with bulk actions, only if canvas time allows.
- **Sign-up:**
    - Open sign-up with email confirmation and a password-strength check.
    - There is no invite gate for now; more anti-abuse layers come later.
    - **noindex during the preview:** the editor always sends `<meta name="robots" content="noindex, nofollow">`, ships a `robots.txt` that disallows everything, and sets an `X-Robots-Tag: noindex` header via the Cloudflare Pages `_headers` file.
    - The reader does the same while `PUBLIC_NOINDEX` is not `false`. It defaults to noindex until launch.
- **Enhancer:** the hosted test deployment may use a free Gemini key. The paid-key requirement exists as a switch (`CODEX_REQUIRE_PAID_ENHANCER`) that is off now, and is turned on before real users arrive. Consent stays per book and off by default.
