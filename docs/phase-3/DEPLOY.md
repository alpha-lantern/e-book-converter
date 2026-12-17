# Deploying Phases 2 and 3 to the hosted test environment

One checklist for the owner. It replaces the deploy sections of
[../phase-2/BACKEND.md](../phase-2/BACKEND.md), [BACKEND.md](BACKEND.md) and [READER.md](READER.md), which
explain the details.

> **The owner runs every step below.** Agents never deploy, never run remote Supabase commands and never
> touch Cloudflare. Nothing here has been run against the hosted project yet.
>
> **Your local Supabase CLI is linked to the hosted project.** Every `supabase db push`,
> `supabase functions deploy` and `supabase secrets set` below changes the hosted project immediately. Run
> them from your own checkout, on the branch you mean to deploy, and read the output before going on.

Plan for about an hour. Pick a quiet time: between steps 2 and 5 the old reader and the old parser stop
working.

## 0. Before you start

- [ ] The code to deploy is merged and green in CI, including a manual run of the e2e job ("Run workflow" on
      the CI workflow). That job runs the publish flow against a local stack.
- [ ] Decide the branch you deploy from (today `revamp/phase-3`, or `revamp/main` after it merges there).
- [ ] Check out that branch in your linked checkout: `git status` clean, `git pull`.
- [ ] Back up the database: Dashboard → Database → Backups. On the free plan, download a dump with
      `supabase db dump --linked -f backup.sql` (and `--data-only -f data.sql`).
- [ ] Dashboard → Database → Extensions: `pg_jsonschema` is available. The migrations enable it in the
      `extensions` schema.
- [ ] Have these at hand (Dashboard → Project Settings → API): the project URL, the anon key, the
      service-role key. The service-role key only goes into your shell for step 3 and into GitHub secrets.
      Never put it in the editor's or the reader's settings.

## 1. Supabase: migrations

```bash
supabase migration list            # what the hosted project has, what is pending
supabase db push --dry-run         # must list exactly the migrations below
supabase db push
```

They apply in this order:

| Migration | What changes |
| --- | --- |
| `20261216000000_manifest_versions` | version history, private `book_images` bucket, `save_manifest`, anon loses `books` |
| `20261217000000_book_images_delete_and_backfill_fn` | owners can delete their images; backfill helper |
| `20261218000000_save_rate_limit_and_restore_validation` | save rate limit, restore checks |
| `20261219000000_publishing_and_covers` | publications, `publish-book` RPCs, covers, public `published` bucket, `get_published_book`; drops anon reads of `codex_manifests` |
| `20261220000000_strip_hidden_chapters` | hidden headings are also removed from the published table of contents |
| `20261221000000_unlist_published_books` | `published_books` is service_role only: readers reach a book only through its link |

- [ ] Save the output. Look for the backfill NOTICE of `20261216000000`.
- [ ] Any book that was marked published before is now private (it has no frozen copy). Republish it from
      the editor after step 5.

From here until step 5 the old reader shows nothing (anon can no longer read `books` or `codex_manifests`).

## 2. Supabase: image backfill (Phase 1 books with images)

Copies Phase 1 images into the private bucket. Skip it if nobody has parsed books with images.

```bash
NEXT_PUBLIC_SUPABASE_URL=https://<ref>.supabase.co SUPABASE_SERVICE_ROLE_KEY=<service key> \
  python supabase/scripts/backfill_book_images.py --i-know-this-is-production           # dry run
# read the list, then:
NEXT_PUBLIC_SUPABASE_URL=… SUPABASE_SERVICE_ROLE_KEY=… \
  python supabase/scripts/backfill_book_images.py --i-know-this-is-production --apply
```

- [ ] Dry run read and understood.
- [ ] `--apply` done (idempotent; safe to repeat).
- [ ] Close the terminal or `unset SUPABASE_SERVICE_ROLE_KEY`, so the key does not stay in your shell.

## 3. Supabase: edge functions and secrets

```bash
supabase functions deploy trigger-parser
supabase functions deploy publish-book
```

Keep `verify_jwt` on for both (the default; do not pass `--no-verify-jwt`).

Secrets (Dashboard → Edge Functions → Secrets, or `supabase secrets set NAME=value`):

| Secret | Value | Used by |
| --- | --- | --- |
| `ALLOWED_ORIGINS` | the editor's origin, e.g. `https://editor.example.org` (comma-separated if several; no `*`, no trailing `/`) | both functions (CORS). Unset means localhost only, so the hosted editor could not publish. |
| `GITHUB_PAT` | fine-grained token for this repo with "Contents: read and write" (needed for `repository_dispatch`) | `trigger-parser` |
| `GITHUB_OWNER`, `GITHUB_REPO` | `alpha-lantern`, `e-book-converter` | `trigger-parser` |

`SUPABASE_URL`, `SUPABASE_ANON_KEY` and `SUPABASE_SERVICE_ROLE_KEY` are provided automatically.

- [ ] `supabase secrets list` shows the names above (values are hidden).
- [ ] `curl -i -X OPTIONS -H "Origin: https://<editor origin>" https://<ref>.supabase.co/functions/v1/publish-book`
      answers 204 with `Access-Control-Allow-Origin: https://<editor origin>`.

## 4. Supabase: Auth URLs

Dashboard → Authentication → URL Configuration:

- [ ] **Site URL:** the editor's origin.
- [ ] **Redirect URLs:** `https://<editor origin>/**` (confirmation and password-reset links land in the
      editor). Remove old entries you no longer use.
- [ ] Sign-up stays open (Phase 2 decision); email confirmation on.

## 5. GitHub: parse workflow and settings

`trigger-parser` sends a `repository_dispatch`, and GitHub always runs **the default branch's** `parse.yml`
(today `main`). The Phase 2 and 3 parser (manifest versions, section 2 checks, covers) only runs once
`parse.yml` and `scripts/` with those changes are on the default branch.

- [ ] Merge the revamp into the default branch, or at least `.github/workflows/parse.yml`, `scripts/` and
      `engine/`, right after step 1. Until then, parses use the old scripts: they write `codex_manifests`
      without a version and without a cover. Avoid converting books between steps 1 and 5.
- [ ] Repository secrets (Settings → Secrets and variables → Actions → Secrets):
      `NEXT_PUBLIC_SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` (already used by `parse.yml`), and
      `GEMINI_API_KEY` only if you turn the AI enhancer on.
- [ ] Repository variables (same page → Variables). These are GitHub variables, not Supabase secrets:
    - `CODEX_ENHANCER`: unset (off) or `gemini`;
    - `CODEX_REQUIRE_PAID_ENHANCER`: `false` for now;
    - `CODEX_GEMINI_TIER`: `free` or `paid`;
    - `CODEX_PIPELINE`: unset (`v2`).

## 6. Editor hosting (Cloudflare Pages or similar static host)

Build: `npm ci && npm run -w editor build`, output `editor/dist`. Node 22 (22.23.4 or later).

| Variable (build time, all public) | Value |
| --- | --- |
| `VITE_SUPABASE_URL` | `https://<ref>.supabase.co` |
| `VITE_SUPABASE_ANON_KEY` | the anon key (never the service-role key) |
| `VITE_CODEX_PARSE_MODE` | `hosted` (or leave unset) |
| `VITE_CODEX_BACKEND` | unset |
| `VITE_READER_URL` | the reader's origin from step 7, e.g. `https://codex-reader.<account>.workers.dev` |

- [ ] The app uses client-side routes (`/books/<id>`, `/sign-in`): the host must serve `index.html` for
      unknown paths. Cloudflare Pages does this by default when there is no `404.html`.
- [ ] `editor/public/_headers` sends `X-Robots-Tag: noindex`; `index.html` has the robots meta. Keep both.
- [ ] The editor's origin matches `ALLOWED_ORIGINS` (step 3) and the Auth Site URL (step 4) exactly.
- [ ] `VITE_READER_URL` needs a rebuild of the editor whenever the reader's address changes.

## 7. Reader as a Cloudflare Worker

The hosted reader is a Worker with static assets (`reader/wrangler.jsonc`, name `codex-reader`); see
[READER.md](READER.md#deploying-to-cloudflare-owner). Choose one:

**A. Workers Builds (dashboard, Git-connected)**

1. Workers & Pages → Create → Import a repository → this repo.
2. Root directory `reader`. Build command `cd .. && npm ci && npm run -w reader build:hosted`. Deploy
   command `npx wrangler deploy`.
3. Build variables: `PUBLIC_SUPABASE_URL` = project URL, `PUBLIC_SUPABASE_ANON_KEY` = anon key,
   `NODE_VERSION=22` (Astro 7 needs Node 22.23.4 or later; `22` gives the latest 22.x). **Do not set `PUBLIC_NOINDEX`**: unset means noindex stays on (CONTRACTS decision 4).
4. Production branch: the branch you deploy from.

**B. From your machine**

```bash
PUBLIC_SUPABASE_URL=https://<ref>.supabase.co PUBLIC_SUPABASE_ANON_KEY=<anon key> npm run -w reader build:hosted
cd reader && npx wrangler login && npx wrangler deploy
```

- [ ] The `PUBLIC_*` values are inlined at build time: changing the Supabase project means rebuilding.
- [ ] Optional custom domain; then update `VITE_READER_URL` (step 6) and rebuild the editor.

## 8. Post-deploy smoke test

Use a throwaway account and a small PDF you own (not a private test file).

1. [ ] Editor: sign up, confirm the email, sign in. Upload the PDF. It goes "Ready" (the Actions tab shows a
       `parse` run), and the library card shows the first page as the cover.
2. [ ] Open the book, edit a paragraph, wait for "Saved". Reload: the edit is there.
3. [ ] Publishing panel: **Publish** without ticking the rights box is refused; tick it and publish. The
       panel shows "Published on …" and a link to `<reader>/b/<slug>`.
4. [ ] Open that link in a private window:
    - the text and images render;
    - `curl -sI <reader>/b/<slug>/` shows `X-Robots-Tag: noindex, nofollow`,
      `Cache-Control: public, max-age=0, s-maxage=60`, `Content-Security-Policy` and `X-Codex-Publication`;
    - an image URL (`…/storage/v1/object/public/published/<book>/<publication>/…`) answers 200;
    - the page source has `<meta name="robots" content="noindex, nofollow">` and `og:image`.
5. [ ] `<reader>/` shows the "Codex reader" page; `<reader>/b/does-not-exist/` gives 404.
6. [ ] Private data stays private (no key but the anon key):
    - `curl "https://<ref>.supabase.co/rest/v1/codex_manifests?select=book_id" -H "apikey: <anon>"` returns
      `[]` or a permission error;
    - the same for `publications`.
7. [ ] Edit again: the public page still shows the old text and the panel says "Changes not yet
       published". **Update published book**: the public page shows the new text.
8. [ ] **Unpublish**: `<reader>/b/<slug>/` gives 404, and the image URL from step 4 gives 400 or 404 (it may
       take a while; see the open risk on image caching below).
9. [ ] Delete the test book and the test account.

If a step fails: unpublishing and deleting books still work from the editor; nothing in Phase 3 needs a
rollback of the database to stop publishing. To take the reader down, disable the Worker's route in
Cloudflare.

## Open risks to check after deploying

- **Image caching after unpublish.** `publish-book` copies public images with
  `Cache-Control: public, max-age=86400` (one day, chosen to bound takedowns). Browsers that
  already loaded an image keep it for up to a day. Whether Supabase's CDN keeps serving a deleted file depends on the plan
  (cache purge on delete is a paid "Smart CDN" feature). If step 8 shows images staying up after
  unpublishing for longer than a day, lower the value in `supabase/functions/publish-book/index.ts` (`PUBLISHED_CACHE_CONTROL`)
  and redeploy the function.
- **Edge function time limit** for books with many hundreds of images was not measured.
