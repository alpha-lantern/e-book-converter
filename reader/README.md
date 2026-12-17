# Codex Reader

The reader renders a Codex Manifest (the JSON produced by the Python parser in `../engine`) as a reflowable, SEO-friendly web book that can be installed as an offline PWA.

Stack: Astro 6 with React islands, Tailwind CSS 4, nanostores for shared state. Two build targets: the static single-book site (`npm run build`, `@vite-pwa/astro` for the service worker) and the hosted reader for published books on Cloudflare (`npm run build:hosted`, `/b/<slug>`, see [`docs/phase-3/READER.md`](../docs/phase-3/READER.md)).

## Running locally

From the repo root, the easiest path is:

```bash
./dev parse path/to/book.pdf manifest.json   # produce a manifest
./dev reader                                  # copies ./manifest.json to src/fixtures/local_manifest.json (gitignored) and starts the dev server
```

Or directly: the reader is an npm workspace, so install once from the repo root
(one root `package-lock.json`; the root `overrides` cover Astro 6 vs `@vite-pwa/astro`'s peer range):

```bash
npm install                      # from the repo root
npm run -w reader dev            # http://localhost:4321
```

Block rendering (headings, paragraphs, lists, figures, YouTube widgets, inline
markup) lives in the shared package `@codex/ui` (`packages/codex-ui/`), which
the editor uses too. `src/styles/global.css` adds it to Tailwind's `@source`.

Search engines: until launch the build emits `<meta name="robots" content="noindex, nofollow">`,
a disallow-all `robots.txt` and a Cloudflare Pages `_headers` file with `X-Robots-Tag`.
Build with `PUBLIC_NOINDEX=false` to turn all three off.

| Command | Action |
| :--- | :--- |
| `npm run dev` | Start the dev server at `localhost:4321` |
| `npm run build` | Build the static site to `./dist/` |
| `npm run build:hosted` | Build the hosted reader (Cloudflare Workers) to `./dist/client` + `./dist/server` |
| `npm run preview` | Serve the production build locally |
| `npm run check` | Type-check the project (being added in the current stabilization pass) |

## Where the manifest comes from

- **`/` (index)**: rendered at build time from `PUBLIC_MANIFEST_URL` if set, otherwise from the bundled manifest: `src/fixtures/local_manifest.json` when it exists, else `src/fixtures/mock_manifest.json` (see `src/utils/bundledManifest.ts`).
- **`/b/<slug>/`** (hosted build only): a published book's frozen copy, fetched on request with `get_published_book` through Supabase REST (`PUBLIC_SUPABASE_URL`, `PUBLIC_SUPABASE_ANON_KEY`). Each book has its own web app manifest and offline service worker. See [`docs/phase-3/READER.md`](../docs/phase-3/READER.md).

Set these in a local `.env` file inside `reader/` (see `.env.example`). Never put a service-role key here.

## Layout

```text
src/
├── pages/          index.astro (static), test pages
├── hosted/         /b/<slug> page, its manifest.webmanifest and sw.js (hosted build only)
├── server/         get_published_book client, head tags, web manifest, service worker builder
├── sw/             the per-book service worker (pure helpers + event handlers)
├── components/     DynamicReader.tsx + ReadingView.tsx (the live renderer), navigation and sidebar islands
│   ├── blocks/     Heading, Paragraph, BookImage, Widget
│   └── widgets/    YouTubeEmbed (the only widget implemented so far)
├── stores/         nanostores state (codexStore.ts)
├── types/          TypeScript types for the manifest
├── utils/          manifest loading/validation, style helpers
└── fixtures/       mock_manifest.json (committed, synthetic) and local_manifest.json (gitignored, your own book)
```

The manifest types are derived from the Python Pydantic models. The generated JSON Schema at `packages/codex-ui/src/types/codex.schema.json` (repo root) is the authoritative description of the format; run `python scripts/gen_types.py` from the repo root to regenerate the types (`--check` verifies they are in sync).

### Fixtures and private content

This repo is public. `src/fixtures/mock_manifest.json` is a synthetic sample generated from `engine/gold/pdfs/a_simple_prose.pdf` by `scripts/make_reader_fixture.py`; never replace it with a real book. To preview your own PDF, run `./dev parse book.pdf` then `./dev reader`, or write the manifest to `src/fixtures/local_manifest.json` yourself. That file is gitignored and takes precedence over the mock when present; delete it to go back to the sample.

## Exporting as a PWA

`./dev export manifest.json` (repo root) builds this app and packages `dist/` into `book_export.zip`. See the root README for the current limitations of the export flow.
