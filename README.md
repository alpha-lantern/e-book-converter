# Project Codex (ebookconverter)

Project Codex converts static PDFs into reflowable, SEO-friendly web books that can also be exported as offline-capable Progressive Web Apps (PWAs).

It is aimed at authors and small publishers who have a book or guide as a PDF and want a readable, indexable web version, and at developers who want to self-host that pipeline.

> **Status: pre-alpha, under active revamp.** The pipeline works end to end, but output quality is limited. Reflow quality (heading detection, paragraph joining, layout handling) is being rebuilt, and data formats, APIs and the admin UI may change without notice. Not recommended for production use yet.

## What it does today

- Parses a text-based PDF with PyMuPDF and classifies text into headings (`h1`-`h3`) and paragraphs using font-size heuristics.
- Produces a JSON **Codex Manifest** (metadata, table of contents, ordered content blocks, basic styles).
- Renders the manifest with an Astro + React reader that is installable as a PWA.
- Stores books and manifests in Supabase (Postgres with Row Level Security, plus Storage for uploaded PDFs).
- Supports SEO metadata (title, description, keywords) that is synced from the `books` table into the manifest.
- Supports one interactive widget: a YouTube embed.

Not implemented yet: image extraction from PDFs, other widget types, and one-click PWA export from the admin UI (export is a CLI step today).

## Architecture

```text
 Admin UI (Flutter web)
   │  1. upload PDF
   ▼
 Supabase Storage (raw_pdfs, private)  +  books row in Postgres
   │  2. invoke Edge Function: trigger-parser
   ▼
 GitHub Actions: .github/workflows/parse.yml   (repository_dispatch "parse-pdf")
   │  3. download PDF, run the Python parser (engine/)
   │  4. scripts/sync_manifest.py upserts the manifest
   ▼
 Postgres: codex_manifests.manifest_data (JSONB)
   │
   ├──► Astro reader /preview?book_id=...  (live preview via Supabase REST)
   └──► ./dev export → static build zipped as an offline PWA (book_export.zip)
```

Components:

| Path | What it is |
| :--- | :--- |
| `engine/` | Python parser (`codex_engine`): extraction, heuristics, Pydantic manifest models, Typer CLI. |
| `reader/` | Astro 6 + React reader and PWA shell. See [`reader/README.md`](reader/README.md). |
| `admin/` | Flutter web admin dashboard for uploading and editing books. Scheduled to be replaced by a React editor. |
| `supabase/` | Database migrations, storage policies, and the `trigger-parser` Edge Function. |
| `.github/workflows/` | `parse.yml` (parser worker) and `ci.yml` (tests, contract check, reader build). |
| `scripts/` | Export packaging, manifest sync, type generation and helper scripts. |
| `docs/` | Technical documentation. Historical planning notes are in [`docs/archive/`](docs/archive/README.md). |

## Quickstart

Prerequisites: Python 3.12+, Node.js 22.12+, and (only for the admin app) Flutter. Supabase is only needed for the hosted upload/preview flow; parsing, reading and exporting work locally without it.

Everything goes through the `./dev` CLI at the repo root. It creates a `venv/` and installs `engine/requirements.txt` on first use.

```bash
# 1. Parse a PDF into a manifest (defaults to ./manifest.json)
./dev parse path/to/book.pdf manifest.json

# 2. Read it locally: copies ./manifest.json to the gitignored reader/src/fixtures/local_manifest.json
#    and starts Astro on http://localhost:4321 (without a manifest it shows a synthetic sample book)
./dev reader

# 3. Package the reader as an offline PWA zip (book_export.zip in the repo root)
./dev export manifest.json

# Run the test suites (Python engine, then Flutter admin; the latter needs Flutter installed)
./dev test

# Launch the Flutter admin dashboard (reads Supabase URL / anon key from your .env)
./dev admin
```

Commands being added in the current stabilization pass:

- `./dev score`: runs the parser against a gold set of PDFs and reports quality metrics.
- `python scripts/gen_types.py`: regenerates the reader's TypeScript types from the Python manifest models. `python scripts/gen_types.py --check` verifies they are in sync (CI runs this).

Running the engine tests without `./dev`:

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r engine/requirements.txt pytest
PYTHONPATH=engine python -m pytest engine/tests -q
```

Notes:

- The reader is installed with `npm install --legacy-peer-deps` because Astro 6 is newer than `@vite-pwa/astro`'s declared peer range. `./dev` handles this for you.
- Export limitation: the export currently builds the reader with the manifest baked in at build time (`reader/src/fixtures/local_manifest.json` if present, which `./dev reader` refreshes from `./manifest.json`; otherwise the synthetic `mock_manifest.json`). The `data/book.json` file the export step adds to the zip is not read by the reader yet, so run `./dev reader` (or copy your manifest to `reader/src/fixtures/local_manifest.json`) before exporting.

## Private and client documents

This repository is public. Client books, third-party pages and any PDF you do not have the right to publish must never be committed:

- Put PDFs you want to score in `engine/gold/private/`. The folder is gitignored (only its README is committed) and `./dev score` picks the files up automatically; see `engine/gold/private/README.md`.
- `./dev parse` writes `./manifest.json` and `./dev reader` copies it to `reader/src/fixtures/local_manifest.json`; both are gitignored. The committed `reader/src/fixtures/mock_manifest.json` is synthetic (regenerate it with `scripts/make_reader_fixture.py`) and must never be replaced with a real book.
- As a safety net, `.gitignore` ignores every `*.pdf` except the synthetic ones in `engine/gold/pdfs/` and `engine/tests/fixtures/`. Do not force-add (`git add -f`) a PDF or manifest of real content.

## Self-hosting

To run the full upload → parse → preview flow you need your own:

1. **Supabase project**: apply `supabase/migrations/` (for example with `supabase db push`) and deploy `supabase/functions/trigger-parser`.
2. **Edge Function secrets**: `GITHUB_PAT`, `GITHUB_OWNER` and `GITHUB_REPO`, so the function can send a `repository_dispatch` event to your fork.
3. **GitHub Actions secrets** on your fork, used by `parse.yml`: `NEXT_PUBLIC_SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` and `SUPABASE_ACCESS_TOKEN`.
4. **Local `.env`**: copy `.env.example` and fill in your project's values. Note that `./dev admin` currently reads `NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_ANON_KEY`, while `.env.example` lists `SUPABASE_URL` / `SUPABASE_ANON_KEY`; set the `NEXT_PUBLIC_*` names too until this is unified. Never commit `.env`, and never expose the service-role key to the browser.

The manifest format is documented in [`docs/codex_specification.md`](docs/codex_specification.md); the generated JSON Schema at `reader/src/types/codex.schema.json` is authoritative. The database is described in [`docs/database_schema.md`](docs/database_schema.md).

## License

Project Codex is licensed under the **GNU Affero General Public License v3.0 only** (`AGPL-3.0-only`). See [LICENSE](LICENSE).

Self-hosting is free. If you run a modified version as a network service, the AGPL requires you to offer your users the corresponding source code. The parser depends on PyMuPDF, which is itself AGPL-licensed.

A paid hosted version may be offered in the future; nothing is promised.
