# Hosted reader: published books at `/b/<slug>`

The reader (`reader/`) has two build targets:

| Target | Command | Output | What it serves |
| --- | --- | --- | --- |
| static (default) | `npm run -w reader build` | `reader/dist/` | The single-book site: `/` rendered at build time from `PUBLIC_MANIFEST_URL` or the bundled manifest, with the reader-wide PWA (`/sw.js`, scope `/`). Base for self-hosting later. |
| hosted | `npm run -w reader build:hosted` | `reader/dist/client/` (static files) + `reader/dist/server/` (Worker) | The same prerendered pages, plus `/b/<slug>/`, `/b/<slug>/manifest.webmanifest` and `/b/<slug>/sw.js` rendered on request. No reader-wide PWA. |

The switch is `CODEX_READER_TARGET=cloudflare` (set by `build:hosted`). The `/b/*` routes are injected only in the hosted target, from `reader/src/hosted/`. In the static build they do not exist.

## Environment

All are read at **build time**: Astro inlines `PUBLIC_*` values, as the rest of the reader does. Changing them means rebuilding and redeploying.

| Variable | Target | Purpose |
| --- | --- | --- |
| `PUBLIC_SUPABASE_URL` | hosted (required) | Supabase project URL. Used to call `get_published_book` and to build public image URLs (`<url>/storage/v1/object/public/<asset_base>`). Its origin is added to the CSP `img-src`. |
| `PUBLIC_SUPABASE_ANON_KEY` | hosted (required) | The anon/publishable key, sent server-side to the RPC. Browser-safe by design; never put the service-role key here. |
| `PUBLIC_NOINDEX` | both | Anything but `false` (the default) sends noindex: `<meta name="robots">`, `robots.txt`, `X-Robots-Tag` in `_headers` and on on-demand responses. |
| `PUBLIC_MANIFEST_URL` | static | Optional manifest to render at `/` instead of the bundled one. Its origin is added to `img-src`. |
| `CODEX_READER_TARGET` | build | `cloudflare` selects the hosted target. Set by `build:hosted`; not a `PUBLIC_` variable. |

Template: `reader/.env.example`. Never commit `reader/.env`.

## Running `/b/<slug>` locally against local Supabase

Prerequisites: the local Supabase stack running (`supabase start` from the repo root, local only), with the Phase 3 migrations applied, and a book published through the editor or the `publish-book` function.

1. Put the **local** values in `reader/.env` (from `supabase status`):

   ```bash
   PUBLIC_SUPABASE_URL=http://127.0.0.1:54321
   PUBLIC_SUPABASE_ANON_KEY=<local anon key>
   ```

2. Build and preview the hosted target (the preview runs the Worker in `workerd` locally):

   ```bash
   npm run -w reader build:hosted
   cd reader && CODEX_READER_TARGET=cloudflare npx astro preview
   ```

   `astro preview` must see `CODEX_READER_TARGET=cloudflare` too, otherwise it serves the static preview and `/b/*` is a 404.

3. Open `http://localhost:4321/b/<slug>/`. `/b/<slug>` redirects there (the service worker's scope needs the trailing slash). An unknown or unpublished slug gives the "Book not found" page with status 404.

`CODEX_READER_TARGET=cloudflare npm run -w reader dev` also works for development, but it starts `workerd` inside the dev server and needs more memory.

Service workers need a secure context; `localhost` counts. To try the offline copy: open the page, wait for "Available offline", then turn the network off in the browser's dev tools and reload.

## Deploying to Cloudflare (owner)

The Astro 7 Cloudflare adapter (`@astrojs/cloudflare` 14) builds a **Cloudflare Worker with static assets**, not a Pages Functions project. Cloudflare now recommends Workers for new full-stack projects. The free plan covers it (100 000 Worker requests a day; static asset requests are free). The settings live in `reader/wrangler.jsonc` (Worker name `codex-reader`).

The reader stays on adapter 14 on purpose. Adapter 15 drops Wrangler and `wrangler.jsonc` in favour of the new `cf` CLI and a `cloudflare.config.ts`, which changes the deploy commands below and the Workers Builds settings. Moving to it is a separate step.

These steps are for the owner. The agents never deploy.

**Option A: Cloudflare dashboard (Workers Builds, Git-connected)**

1. Workers & Pages → Create → Import a repository → this repo.
2. Root directory: `reader`. Build command: `cd .. && npm ci && npm run -w reader build:hosted`. Deploy command: `npx wrangler deploy`. The build writes `reader/.wrangler/deploy/config.json`, which points wrangler at `dist/server/wrangler.json`.
3. Build variables: `PUBLIC_SUPABASE_URL` (production project URL), `PUBLIC_SUPABASE_ANON_KEY` (production anon key), `PUBLIC_NOINDEX` unset (noindex stays on), Node 22.23.4 or later, which Astro 7 requires (`NODE_VERSION=22` gives the latest 22.x).
4. Production branch: whichever branch the owner chooses to deploy from (not `main` until the revamp merges there).
5. Optional: add a custom domain to the Worker. Then set the editor's `VITE_READER_URL` to the reader's URL so **Copy link** points at it.

**Option B: from a trusted machine**

```bash
npm ci
PUBLIC_SUPABASE_URL=https://<ref>.supabase.co PUBLIC_SUPABASE_ANON_KEY=<anon key> npm run -w reader build:hosted
cd reader && npx wrangler login && npx wrangler deploy
```

**After the first deploy, check:**

- `https://<reader>/b/<published slug>/` renders. The response carries `Cache-Control: public, max-age=0, s-maxage=60`, `Content-Security-Policy`, `X-Robots-Tag: noindex, nofollow` and `X-Codex-Publication`.
- `https://<reader>/b/does-not-exist/` gives 404.
- `https://<reader>/_astro/...` carries `Cache-Control: public, max-age=31536000, immutable`, and prerendered files carry the `_headers` rules.
- The Supabase project's API settings allow the anon role to call `get_published_book`. Nothing else is needed on the Supabase side: the Worker calls it server-side.

**Static target:** `npm run -w reader build` and upload `reader/dist/` to any static host. On Cloudflare, `reader/dist/_headers` is honoured.

## How it works

- **Data** (`reader/src/server/publishedBook.ts`): `GET <SUPABASE_URL>/rest/v1/rpc/get_published_book?p_slug=<slug>` with the anon key (the function is `STABLE`). This module checks the result's shape:
    - uuids;
    - the slug equals the requested one;
    - `asset_base` must be exactly `published/<book_id>/<publication_id>/`;
    - the manifest passes `validateManifest`.

  A JSON `null` (or an empty body) means unknown or unpublished, which gives a 404. Slugs that break the database's slug format get a 404 without a request. Anything malformed or any HTTP error gives a generic 503 with `Cache-Control: no-store`; details go only to the Worker log.
- **Images:** only manifest-relative srcs (`assets/x.webp`) are shown, resolved under the publication's public folder (`relativeAssetResolver` in `@codex/ui`, on top of `safeImageSrc`). Absolute, root-relative, protocol-relative and `..` srcs are dropped.
- **Head** (`reader/src/server/bookHead.ts`):
    - `<title>`: `seo.title || title`;
    - the description;
    - `og:type=book`, `og:title`, `og:description`, `og:url`, and `og:image` (the public `cover.webp`) when `has_cover`;
    - canonical: `<origin>/b/<slug>/`;
    - a `<link rel="manifest">`;
    - noindex as in phase 2.
- **Title page:** the cover (when there is one) above the title and author, shown before the first section.
- **Install** (`reader/src/server/webManifest.ts`): `id`, `start_url` and `scope` are `/b/<slug>/`. `short_name` is at most 12 characters. Icons are the cover PNGs, else `/icons/icon-192.png` and `/icons/icon-512.png`.
- **Offline** (`reader/src/sw/`, served by `reader/src/hosted/sw.ts`): a small hand-written service worker, generated per request with the publication id and image list in it.
    - **Install:** caches the page, its JS/CSS (read from the HTML), the manifest, icons and every image of the publication in `codex-<publication_id>`. It then writes a completion marker that the page's "Available offline" indicator looks for.
    - **Catching up:** the page also sends the worker the chunks it loaded before the worker took control.
    - **Requests:** the page is network-first, falling back to the cached copy; assets and publication images are cache-first.
    - **Republish:** a new publication changes `sw.js`, so the browser installs the new worker. On activation it deletes the other `codex-*` caches that hold this book's page; other books' caches stay. When a page answer names a newer publication (`X-Codex-Publication`), the worker asks for an update straight away.
    - **Unpublish:** when the page answers 404, the worker deletes the book's caches and unregisters itself.
- **Reader-wide PWA:** only in the static build. Layout.astro registers `/sw.js` only when `__CODEX_STATIC_PWA__` is true, so the hosted reader never has a worker at scope `/` competing with the per-book ones.
- **CSP:** Astro's `security.csp` hashes its own inline scripts and styles. Prerendered pages get the CSP as a `<meta>` tag; on-demand pages get it as a header.
    - Directives: `default-src 'self'`, `script-src 'self' <hashes>`, `img-src 'self' <Supabase origin> https://i.ytimg.com`, `frame-src https://www.youtube-nocookie.com`, `connect-src 'self'`, `object-src 'none'`, `base-uri 'self'`, `form-action 'none'`, and `style-src-attr 'unsafe-inline'` (block styles use style attributes).
    - The middleware adds `frame-ancestors 'none'` to on-demand responses. `_headers` adds it for static files.
    - The YouTube player now loads from `youtube-nocookie.com`.

## Known gaps

- **The deploy target is a Worker, not Pages.** Decision 5 says "Cloudflare Pages", but the Astro Cloudflare adapter only targets Workers. Same account, same free plan, a different product page in the dashboard.
- **No edge caching of `/b/*` yet.** `s-maxage=60` is set, but Workers responses are not cached by Cloudflare's CDN unless the Worker uses the Cache API. Every page view, manifest and `sw.js` request calls `get_published_book`. That is fine at demo scale; add Cache API caching before real traffic.
- **The whole manifest is in the page.** The island receives the full manifest as props, as the static reader always has. A book near the 5 MB limit makes a page of that size.
- **Build-time configuration.** Changing the Supabase project means a rebuild.
- **Image `Cache-Control` belongs to Storage.** `publish-book` copies the files with `public, max-age=86400`, one day to bound takedowns (checked by the e2e spec). See the image-caching risk in [DEPLOY.md](DEPLOY.md).
- **Opaque images.** If Storage does not send CORS headers, the worker stores opaque responses. They work offline, but browsers count them generously against storage quota.
- **Safari** may evict offline data after weeks without use; the page says so. iOS also stores each installed home-screen app separately.
- **Offline flow:** `e2e/specs/publish.spec.ts` installs a book, goes offline and reloads in Chromium. Republish cleanup and Safari are not covered by a browser test.
- **`/` on the hosted reader** is a minimal "Codex reader" page with noindex (`__CODEX_HOSTED__`); there is no book list. The static build still renders the book at `/`.
