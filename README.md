# Project Codex (ebookconverter)

Project Codex converts static PDFs into reflowable, SEO-friendly web books that can also be exported as offline-capable Progressive Web Apps (PWAs).

It is aimed at authors and small publishers who have a book or guide as a PDF and want a readable, indexable web version, and at developers who want to self-host that pipeline.

> **Status: pre-alpha, under active revamp.** The pipeline works end to end. The parser was rebuilt in Phase 1 as a staged pipeline ("v2", now the default), but it has only been measured on synthetic test sets so far. Data formats, APIs and the editor may change without notice. Not recommended for production use yet.

## What it does today

- Parses a text-based PDF with PyMuPDF into reflowable blocks: whole paragraphs, headings (`h1`-`h6`), list items (ordered, bulleted, nested), captions and images, in reading order (multi-column layouts included), with running headers, footers and page numbers removed.
- Produces a JSON **Codex Manifest** (metadata, table of contents, ordered content blocks, image assets, parser warnings).
- Renders the manifest with an Astro + React reader that is installable as a PWA.
- Stores books and manifests in Supabase (Postgres with Row Level Security, plus Storage for uploaded PDFs).
- Supports SEO metadata (title, description, keywords) that is synced from the `books` table into the manifest.
- Supports one interactive widget: a YouTube embed.

Not implemented yet: other widget types, and one-click PWA export from the editor (export is a CLI step today).

## How the parser works

The default parser ("v2") is a pipeline of separately tested stages in [`engine/codex_engine/pipeline/`](engine/codex_engine/pipeline/). The data passed between them is defined in [`pipeline/ir.py`](engine/codex_engine/pipeline/ir.py).

1. **extract**: reads the PDF's text layer character by character and rebuilds visual lines (word spacing, drop caps, duplicate draws, zero-width characters), plus page images re-encoded as WebP. Pages without a usable text layer are read with OCR when Tesseract is installed (see below).
2. **furniture**: removes running headers, footers and page numbers.
3. **layout**: detects columns and sidebars and puts lines into reading order.
4. **structure**: joins lines into paragraphs (including across pages and columns, with line-end hyphens repaired) and classifies headings, list items and captions.
5. **assemble**: maps the blocks to the Codex Manifest and collects the image files.

An optional AI enhancer stage can run between structure and assemble; it is off by default (see below). The legacy line-per-block parser ("v1") is still available with `--pipeline v1` or `CODEX_PIPELINE=v1`.

### Scanned PDFs (OCR)

Pages without a usable text layer (scans, or designed PDFs whose text was converted to vector outlines) are read with OCR through Tesseract, which PyMuPDF has built in; it only needs Tesseract's language data on the machine. Pages that have a real text layer are never OCR'd.

- **Automatic when installed.** With the default `CODEX_OCR=auto`, OCR runs only if Tesseract is installed. Without it, those pages stay empty, and `meta.warnings` gets `no_text_layer: ...` plus `ocr_unavailable: ...`. `CODEX_OCR=off` disables OCR.
- **Install Tesseract:**
  - Debian, Ubuntu, WSL: `sudo apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-spa`
  - macOS: `brew install tesseract tesseract-lang` (`tesseract-lang` adds Spanish and the other languages)
  - Language data in a custom folder: set `TESSDATA_PREFIX` to that folder.
- **Languages:** `CODEX_OCR_LANG` (default `eng+spa`; `+` joins several). Languages without installed data are skipped, with an `ocr_language_missing` warning.
- **Limits:** `CODEX_OCR_DPI` (default 300), `CODEX_OCR_MAX_PAGES` (default 300 OCR pages per document) and `CODEX_OCR_MAX_SECONDS` (default 600 s of OCR per document). Pages beyond a limit stay empty (`ocr_skipped`).
- **Speed:** expect a few seconds per page, so a 200-page scanned book takes minutes rather than seconds. This is an estimate: it was not measured on a real scanned book yet.
- **Quality:** OCR text can contain recognition errors, and it has no bold, italic or font information, so headings are found from size and layout only. The scan image itself is not kept on pages where OCR found text (the reader would otherwise show the scan and the text). Warnings: `ocr_used` (pages read with OCR), `ocr_low_confidence` (many unreadable words; a heuristic, because Tesseract's own confidence is not exposed), `ocr_no_text`, `ocr_failed`.

The hosted parse workflow installs Tesseract with English and Spanish. A book whose pages are all textless and where OCR recovered nothing is marked failed with a message to the user.

### AI enhancer (optional, off by default)

`--enhance anthropic` asks an Anthropic Claude model to fix structural mistakes (split paragraphs, missed headings or list items, leftover running heads). The model only returns operations on existing blocks and cannot change the text. It is **off by default**: block text is sent to Anthropic only when you enable it, using your own `ANTHROPIC_API_KEY`. The hosted parse workflow does not use it. `--enhance gemini` does the same with Google Gemini (`GEMINI_API_KEY`); on Gemini's free tier Google may use the text to improve its products, so never use it for client books. `--enhance simulated` is an offline stand-in for testing. Privacy, cost and the planned per-book opt-in are described in [`docs/ai_enhancer.md`](docs/ai_enhancer.md).

## Architecture

```text
 Editor (React web app, editor/)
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
   ├──► publish → hosted reader /b/<slug> (frozen copy, docs/phase-3/READER.md)
   └──► ./dev export → static build zipped as an offline PWA (book_export.zip)
```

Components:

| Path | What it is |
| :--- | :--- |
| `engine/` | Python parser (`codex_engine`): the staged v2 pipeline, the legacy v1 parser, Pydantic manifest models, Typer CLI, and the gold/holdout scoring sets. |
| `reader/` | Astro 7 + React reader and PWA shell. See [`reader/README.md`](reader/README.md). |
| `editor/` | React + Vite web app for signing in, uploading PDFs and editing books. See [`docs/phase-2/DEVELOPING.md`](docs/phase-2/DEVELOPING.md). |
| `packages/codex-ui/` | Shared React block renderers and the generated manifest types, used by the reader and the editor. |
| `supabase/` | Database migrations, storage policies, and the `trigger-parser` Edge Function. |
| `.github/workflows/` | `parse.yml` (parser worker) and `ci.yml` (tests, contract check, parser quality gate, reader build). |
| `scripts/` | Export packaging, manifest sync, type generation and helper scripts. |
| `docs/` | Technical documentation. Historical planning notes are in [`docs/archive/`](docs/archive/README.md). |

## Quickstart

Prerequisites: Python 3.12+ and Node.js 22.23.4+ (Astro 7's minimum). Supabase is only needed for the hosted upload/preview flow; parsing, reading and exporting work locally without it.

Everything goes through the `./dev` CLI at the repo root. It creates a `venv/` and installs `engine/requirements.txt` on first use.

```bash
# 1. Parse a PDF into a manifest (defaults to ./manifest.json; images go to ./assets/)
./dev parse path/to/book.pdf manifest.json
#    options: --pipeline v1 (legacy parser), --enhance simulated|anthropic (see above)

# 2. Read it locally: copies ./manifest.json to the gitignored reader/src/fixtures/local_manifest.json
#    and starts Astro on http://localhost:4321 (without a manifest it shows a synthetic sample book)
./dev reader

# 3. Package the reader as an offline PWA zip (book_export.zip in the repo root)
./dev export manifest.json

# Run the Python engine tests
./dev test

# Start the editor (copy editor/.env.example to editor/.env.local first,
# or open http://localhost:5173/?mock=1 for the in-memory demo backend)
npm run -w editor dev
```

### Measuring parser quality

`./dev score` converts the gold set of synthetic PDFs (`engine/gold/`) and reports text, segmentation, heading, list, image and reading-order scores per document and as a `MEAN` row. See [`engine/gold/README.md`](engine/gold/README.md).

```bash
./dev score                       # gold set, default parser (v2), plus any local private PDFs
./dev score --no-private          # committed documents only
./dev score --set holdout         # the holdout set (harder documents not used for tuning)
./dev score --pipeline v1         # score the legacy parser
./dev score --enhance simulated   # with the AI enhancer stage (anthropic sends text to the API)
./dev score --json > score.json   # machine-readable report
```

**Quality gate:** `python scripts/check_scores.py` scores the gold and holdout sets with v2 and fails if any `MEAN` metric falls below its minimum in [`engine/gold/thresholds.json`](engine/gold/thresholds.json). CI runs it on every push (`quality` job). Recorded results are in [`engine/gold/BASELINE.md`](engine/gold/BASELINE.md) and [`engine/gold/holdout/BASELINE.md`](engine/gold/holdout/BASELINE.md).

Other checks: `python scripts/gen_types.py --check` verifies that the reader's TypeScript types match the Python manifest models, and `python scripts/make_reader_fixture.py --check` that the reader's sample book is up to date (run both with `PYTHONPATH=engine`).

Running the engine tests without `./dev`:

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r engine/requirements.txt pytest
PYTHONPATH=engine python -m pytest engine/tests -q
```

Notes:

- JavaScript packages (`reader`, `packages/codex-ui`, `editor`) are npm workspaces: run `npm install` once at the repo root (single root `package-lock.json`). The root `overrides` keep one Vite 8 across all workspaces and pin `@astrojs/astro2tsx` (used by `astro check`).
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
3. **GitHub Actions secrets** on your fork, used by `parse.yml`: `NEXT_PUBLIC_SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`. The optional repository variable `CODEX_PIPELINE` selects the parser (default `v2`).
4. **Local env files**: the editor reads `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` from `editor/.env.local` (see `editor/.env.example`), and the reader reads `PUBLIC_SUPABASE_URL` and `PUBLIC_SUPABASE_ANON_KEY` (see `reader/.env.example`). Never commit env files, and never expose the service-role key to the browser.

The manifest format is documented in [`docs/codex_specification.md`](docs/codex_specification.md); the generated JSON Schema at `packages/codex-ui/src/types/codex.schema.json` is authoritative. The database is described in [`docs/database_schema.md`](docs/database_schema.md).

## License

Project Codex is licensed under the **GNU Affero General Public License v3.0 only** (`AGPL-3.0-only`). See [LICENSE](LICENSE).

Self-hosting is free. If you run a modified version as a network service, the AGPL requires you to offer your users the corresponding source code. The parser depends on PyMuPDF, which is itself AGPL-licensed.

A paid hosted version may be offered in the future; nothing is promised.
