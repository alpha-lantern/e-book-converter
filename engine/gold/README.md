# Gold set and scoring harness

This directory is the measuring stick for the Codex parser. `./dev score` runs the parser on
every gold PDF and compares its output with hand-specified ground truth. Use it before and
after every parser change in Phase 1, and for the later AI enhancer pass.

```
./dev score                      # readable table (markdown-compatible)
./dev score --json               # full machine-readable report
./dev score --doc b_two_column   # one document (repeatable)
./dev score --no-private         # skip local private documents
./dev score --set holdout        # the holdout set (see "Holdout set"; orchestrator only)
./dev score --set holdout_ocr    # the blind OCR holdout set (see "holdout_ocr"; orchestrator only)
```

The command always exits 0. It produces a report and does not fail builds. Scoring code lives in
`engine/codex_engine/scoring.py` and its tests in `engine/tests/test_scoring.py`.

## Layout

| Path | Purpose |
|---|---|
| `index.json` | Registry of every committed gold document: `id`, `kind` (`synthetic`/`real`), `pdf`, `expected` (path or `null`), `status`, `description`. |
| `pdfs/` | Committed source PDFs. Only PDFs that are safe to publish (today: the synthetic set). |
| `private/` | Local-only client or third-party PDFs, auto-discovered by the scorer and never committed. See `private/README.md`. |
| `expected/<id>.json` | Ground truth for labelled documents. |
| `generate.py` | Deterministic generator that writes each synthetic PDF and its expected JSON from a single spec. |
| `BASELINE.md` | Recorded baseline scores. |
| `thresholds.json` | Minimum MEAN metrics per set for the CI quality gate (`scripts/check_scores.py`). |

Regenerate the synthetic set (byte-stable: running it twice yields identical files):

```
PYTHONPATH=engine venv/bin/python engine/gold/generate.py
```

## Ground-truth format

The format is independent of the parser: it has no ids, bboxes, pages or styles. It contains
only the logical content, in reading order.

```json
{
  "format_version": 1,
  "id": "e_hyphenation",
  "pdf": "pdfs/e_hyphenation.pdf",
  "source": "synthetic (engine/gold/generate.py)",
  "description": "What the document exercises.",
  "notes": "Doc-level labelling notes: what must be stripped, joined, preserved.",
  "pages": 1,
  "blocks": [
    {"type": "h1", "text": "Notes on Maintenance"},
    {"type": "p",  "text": "The heating engineer explained that the radiator ..."}
  ]
}
```

- `blocks` is the ordered list of logical blocks. Each block has exactly two keys, `type` and
  `text`.
- Allowed `type` values are `h1`–`h6`, `p`, `li`, `image`, `caption`, `table`, `code` and
  `quote`. Only `h*`, `li` and `image` currently have dedicated metrics. All text-bearing types
  count toward text, segmentation and order.
- `image` blocks have `text: ""`.
- A paragraph is **one** block even when it wraps over several lines, columns or pages.
  Multi-line headings are also one block.
- Page furniture (running headers, footers, page numbers) is **not** content and is left out.
- `text` holds the logical text: write words hyphenated across a line break joined (`radiator`),
  keep real compound hyphens (`state-of-the-art`), omit list markers, and write it without
  markdown.
- Optional extra keys at document level (e.g. `split_across_pages`) are informational only.

### Normalization (applied identically to expected and output)

Implemented once in `scoring.normalize_text` / `normalize_block_text`:

| Rule | What it does |
|---|---|
| N1 | Unicode NFC. |
| N2 | Expand ligatures (`ﬁ ﬂ ﬀ ﬃ ﬄ ﬅ ﬆ`) and delete soft hyphen U+00AD and zero-width characters. |
| N3 | Delete every `*` (removes the parser's `**bold**` / `*italic*` markdown). Gold text must therefore not rely on literal asterisks. |
| N4 | Collapse every whitespace run (including NBSP and newlines) to one space and trim. |
| N5 | Strip one leading list marker from each block: a bullet glyph (`• ◦ ▪ ▫ ● ○ ■ □ ‣ ⁃ -`) or a 1–3 digit ordinal with `.` or `)` (`1.`, `12)`), followed by whitespace. |

Normalization deliberately does **not** do these:
- Join line-break hyphens in the output. That is the parser's job; `radi-` + `ator` scores as two
  wrong words.
- Change case, quotes, dashes or punctuation.
- Insert spaces between spans the parser glued together.

Tokens are the normalized block text split on single spaces.

## Metrics

All metrics are in [0, 1], where higher is better. Precision/recall conventions: if both sides
are empty the score is 1.0; if only one side is empty the score is 0.0.

1. **Text fidelity** (`text`): precision, recall and F1 over the *multiset* of normalized words.
   Recall is the share of expected words found in the output, so dropped text lowers it.
   Precision is the share of output words that are expected, so invented, duplicated or
   page-furniture text lowers it. The measure ignores order, which the order metric covers. The
   JSON report lists `missing_examples` and `extra_examples` for diagnosis. This is the strict
   guard for the AI enhancer: a pass that drops or invents text cannot score 1.0.
2. **Paragraph segmentation** (`segmentation`): precision, recall and F1 of block boundaries. A
   boundary is the token index where a block starts (excluding the first block). Output tokens
   are aligned in order to expected tokens (difflib, autojunk off), and output boundaries are
   mapped through that alignment. Only boundaries on aligned tokens are scored. Text errors are
   the job of fidelity, so a stray `Page 2` block does not count twice.
   `aligned_token_share` reports how much of the text could be aligned. A line-per-block parser
   scores recall ≈ 1 and low precision. A parser that merges paragraphs scores low recall.
3. **Heading accuracy** (`headings`): precision, recall and F1 of heading blocks. A true positive
   is a one-to-one match with the **same level** and identical normalized text, so a heading split
   over two blocks does not match. `type_agnostic_recall` ignores the level, which helps tell
   "found but wrong level" apart from "not found".
4. **Reading order** (`order`): each expected block is located in the output token stream by its
   word n-grams (n = min(4, block length)) that occur exactly once on both sides. The block's
   position is the median output index of those n-grams. The score is
   `(concordant + 0.5·tied) / pairs` over all pairs of located blocks: the share of block pairs
   whose relative order is preserved. Without ties this equals `(Kendall τ_a + 1) / 2`. The score
   does not depend on segmentation. It is `n/a` when fewer than two blocks can be located, and
   `located_blocks` / `text_blocks` reports coverage.
5. **Lists** (`lists`) and **images** (`images`) use the same typed-block P/R/F1 as headings
   (`li` with text match; `image` by type only).
6. **Sanity** (every document, labelled or not): block counts by type, empty-text blocks, median
   words per `p`, heading share, and `raw_text_recall`/`precision` of output words against
   PyMuPDF's plain `get_text()` (one pseudo-block per raw line). Possible flags:
   - `no_blocks`
   - `no_text_layer(needs OCR?)`
   - `short_paragraphs(line-per-block?)` (median < 12 words)
   - `heading_share>30%`
   - `raw_text_recall<98%`

**Aggregate** is the unweighted mean over labelled committed documents. Typed metrics (headings,
lists, images) average only over documents that contain that type. Private documents never change
it; labelled private documents get a separate `MEAN (incl. private)` row
(`aggregate_with_private` in `--json`).

## Gold documents

| id | kind | status | exercises |
|---|---|---|---|
| `a_simple_prose` | synthetic | labelled | prose with h1/h2/h3 at 24/18/14pt, body 11pt |
| `b_two_column` | synthetic | labelled | two-column body with aligned baselines, full-width title |
| `c_running_heads` | synthetic | labelled | running header and page numbers that must be stripped |
| `d_lists` | synthetic | labelled | bulleted and numbered lists, including wrapped items |
| `e_hyphenation` | synthetic | labelled | words hyphenated across line breaks, plus a real compound |
| `f_bold_heading` | synthetic | labelled | bold body-size headings, a bold run-in `Tip:` paragraph, a 2-line h1 |
| `g_page_break` | synthetic | labelled | a paragraph continuing across a page break |
| `h_image_caption` | synthetic | labelled | embedded image followed by a caption |

Two private real-world samples are scored locally (see below); they are not listed here.

### Private and real-world PDFs

This repository is public, so real-world PDFs whose redistribution rights are not cleared (client
books, printed third-party pages) are **never committed**. Put them in `engine/gold/private/`:

- The whole folder is gitignored except its README, and the root `.gitignore` ignores every
  `*.pdf` outside `engine/gold/pdfs/` and `engine/tests/fixtures/`.
- `./dev score` discovers `private/*.pdf` automatically (`kind: "private"`, id = file stem).
- Without expectations they are scored only on: whether they convert without crashing, block
  counts, and the sanity checks. Their full expectations must be written by a human; do not
  guess them.
- To label one, write `private/expected/<stem>.json` in the format above. It is picked up
  automatically and stays local too.

A committed document whose PDF is absent is reported as `missing_pdf`, and the run continues.

## Holdout set

`holdout/` is a second set of 12 synthetic documents that are harder than the gold set and use
layouts the gold set does not contain. It exists to detect **overfitting**. Parser work in a phase
is measured against the gold set. The holdout set is scored only by the orchestrator at the end
of the phase. If the parser improves on gold but not on holdout, the heuristics are tuned to the
gold documents rather than to PDFs in general.

Rules:

- Parser authors do not open, score or tune against `holdout/` during a phase. Treat it like a
  test set in machine learning. A heuristic that only exists to pass one holdout case defeats
  its purpose.
- `./dev score --set holdout [--pipeline v2] [--json] [--doc ID]` scores it.
- **Lifecycle.** Once a holdout set has been used to accept a phase it is no longer blind: it
  becomes part of the regression suite (CI's quality gate runs it on every push, see
  `thresholds.json`). Before the next phase that substantially changes the parser (e.g. OCR, new
  layout heuristics), generate a *fresh* holdout set with new cases, keep it out of the parser
  authors' hands until that phase ends, then retire it into the regression suite the same way.
  The Phase 1 holdout (`ho01`-`ho12`) was retired this way on 2026-12-15.
  The Phase 1c OCR holdout (`hoc01`-`hoc08`) was retired on 2026-12-16 (gated in CI's `ocr` job).
  `scoring.run(..., doc_set="holdout")` does the same from Python. Private documents are never
  discovered for the holdout set. Its `MEAN (labelled)` is a separate number and is never mixed
  with the gold aggregate.
- The format, normalization (N1–N5) and metrics are exactly those described above.
- Regenerate it (byte-stable) with
  `PYTHONPATH=engine venv/bin/python engine/gold/holdout/generate.py`. The generator imports
  constants and helpers from `../generate.py`, but does not change that file's output.
  `holdout/BASELINE.md` records the first scores.
- `holdout/.gitignore` allowlists the holdout PDFs by name, because the root `.gitignore` ignores
  every `*.pdf`.
- All content is original and written for this set. It does not reproduce any real book or
  document.

| id | pages | exercises |
|---|---|---|
| `ho01_spanish_prose` | 2 | Spanish prose in Times: accents, `ñ`, `¿ ¡`, soft line-end hyphenation inside Spanish words, a real compound (`calidad-precio`), h1/h2 |
| `ho02_gdocs_recipe` | 1 | Google-Docs-style export: non-bold 26pt title, emoji-led 20pt section labels (`🌿 Introducción`), `•` ingredient lists, wrapped `1.` steps, bold run-in `Consejo:` / `Nota:` paragraphs |
| `ho03_newsletter` | 1 | Letter-size newsletter: full-width masthead (written last in the content stream), three columns, a full-width image band with caption, three more columns, and a footer |
| `ho04_mixed_columns` | 1 | Full-width single-column intro, then two columns of unequal width (62% / 38%), with a paragraph continuing into the narrow column |
| `ho05_sidebar` | 1 | Main column plus a grey boxed sidebar whose lines share baselines with the main text |
| `ho06_footnotes` | 2 | Superscript footnote markers in the body text and 8pt footnotes under a rule at the bottom of each page |
| `ho07_drop_cap` | 2 | Two chapters, each starting with a 44pt drop cap over three indented lines |
| `ho08_nested_lists` | 1 | Numbered list with nested bullet sub-items (two levels, some wrapping), and a lettered `a)` list |
| `ho09_numbered_headings` | 2 | Numbered headings `1 Introduction`, `1.1 Scope` at three levels, where the level-3 headings are bold at body size; one h2 is orphaned at the bottom of page 1 |
| `ho10_title_page` | 3 | Centred title page (title, subtitle, author), then running headers alternating left/right, `Page N of M` footers, and a paragraph that crosses a page break |
| `ho11_image_grid` | 2 | Two images side by side, each with a caption below (the captions share baselines), and a page with only a full-width image and its caption |
| `ho12_justified_columns` | 1 | Two justified columns drawn word by word without space glyphs, with a paragraph that continues from the bottom of column 1 to the top of column 2 |

### holdout_ocr

`holdout_ocr/` is the blind holdout set for **Phase 1c (OCR)**. Every document has at least one
page without a text layer, so the text can only come from OCR. It measures whether scanned and
image-only pages are converted instead of rejected, and whether the OCR output still gives the
right headings, lists, paragraphs and reading order.

- **Blind until Phase 1c ends.** The OCR author does not open, score or tune against it during
  the phase. Only the orchestrator runs `./dev score --set holdout_ocr` (or
  `scoring.run(..., doc_set="holdout_ocr")`). After it has been used to accept Phase 1c, it is
  retired into the regression suite like `holdout/` (see "Lifecycle" above).
- **How it is built.** `holdout_ocr/generate.py` lays each page out as ordinary text with the
  holdout generator's `Canvas`/`Flow`, so one spec still feeds both the drawing and the expected
  JSON. Then it rebuilds each page in one of three modes:
  - `scan`: the page is rendered to a greyscale raster and inserted as the page's **only**
    content, a JPEG image. There is no text layer.
  - `outline`: every glyph is redrawn as a vector path, using PyMuPDF's SVG export with
    `text_as_path` and MuPDF's SVG reader. There is no text layer and no raster.
  - `text`: the page keeps its real text layer.

  The generator asserts that `get_text()` is empty on every `scan`/`outline` page.
- **Degradation.** All steps are deterministic. Each scanned page can have:
  - a DPI of 150–300;
  - grey paper and dark-grey ink;
  - a rotation of about 1°;
  - a Gaussian blur;
  - seeded paper grain (half-resolution random noise, upscaled);
  - JPEG quality between 30 and 80.

  Each expected file records these settings in `page_modes` and lists the pages that need OCR
  in `ocr_pages` (1-based). Both keys are informational only.
- **Byte-stable** with the pinned Pillow and PyMuPDF versions:
  `PYTHONPATH=engine venv/bin/python engine/gold/holdout_ocr/generate.py`.
- `holdout_ocr/.gitignore` allowlists the PDFs by name. `holdout_ocr/BASELINE.md` records the
  pre-OCR scores. All content is original.
- **Scoring note.** When a document produces no text, `seg F1` reads 1.000 because no tokens can
  be aligned, so there are no boundaries to score. Read `text F1` first on this set.

| id | pages | exercises |
|---|---|---|
| `hoc01_clean_prose` | 1 | Clean 300 DPI scan (A5) of English prose: h1, two h2, five paragraphs |
| `hoc02_spanish_noise` | 1 | Spanish prose in Times at 200 DPI with light grain: accents, `ñ`, `¿ ¡`, line-end hyphenation, h1/h2 |
| `hoc03_rotated_lists` | 1 | Scan rotated 1.1° at 200 DPI with a bulleted list and a numbered list, some items wrapped |
| `hoc04_two_column` | 1 | A4 two-column article at 200 DPI with slight blur: full-width title and italic standfirst, a paragraph crossing columns |
| `hoc05_recipe` | 1 | Recipe at 200 DPI, blur and JPEG quality 55: ingredient bullets that start with quantities, numbered steps, a bold run-in `Tip:` |
| `hoc06_low_quality` | 1 | Letter, 150 DPI, grey paper, blur, heavy grain, JPEG quality 30; 12pt Times body |
| `hoc07_mixed_layer` | 2 | Page 1 has a real text layer, page 2 is a scan; a paragraph crosses from the text page to the scan |
| `hoc08_outlined_text` | 1 | Text converted to outlines: vector glyph paths, with no text layer and no image |

OCR-specific conventions (each expected file's `notes` restates them):

- The expected text is exactly the text that was drawn. Normalization does not fold accents or
  correct OCR confusions (`rn`/`m`, `l`/`1`), so these count as wrong words.
- On a mixed document, text-layer pages must come from the text layer, and a paragraph that
  crosses onto a scanned page is still one block.
- A rotated scan is read as if it were straight. The rotation is not content.

### Conventions for layouts the gold set does not cover

Each expected file's `notes` field restates the convention for that document.

- **Sidebars and boxed callouts** (`ho05`): the sidebar is read **after all main-column text of
  the page it is on**. This is how a screen reader presents an `<aside>` that follows the main
  flow, and it keeps every main-column paragraph unbroken. The sidebar title is `h3`, its text
  is `p` and its bullets are `li`.
- **Footnotes** (`ho06`):
  - A footnote marker stays in the body text as a plain digit, attached to the preceding
    character with no space (`... was done.1 The format ...`).
  - Each footnote is one `p` block. It comes after the body text of its page and before the
    body text of the next page.
  - A footnote keeps its own number as a plain leading digit (`1 The oldest example ...`). N5
    does not strip a bare digit.
  - In this document no paragraph crosses a page break, so this position is never ambiguous.
- **Drop caps** (`ho07`): the large initial is joined to the rest of its word with no space
  (`T` + `he spare room` gives `The spare room`). It is not a heading and not a separate block.
- **Title pages** (`ho10`): the title is `h1`, and the subtitle and author line are `p`.
- **Running headers** (`ho10`): they are furniture even when their text equals a heading. The
  page-3 header `Beginnings` is dropped, while the `Beginnings` h2 is kept.
- **Nested and lettered lists** (`ho08`): every item at either level is one `li`, in visual order
  (each parent, then its children). The format has no nesting. Letter markers (`a)`) are not
  part of the text. N5 does not strip them, so the parser must.
- **Emoji** (`ho02`): emoji are real characters in the text layer. They stay in the heading text,
  separated from the label by one space (`🌿 Introducción`).
- **Multi-band pages** (`ho03`, `ho11`): read the bands from top to bottom, and the columns
  within a band from left to right. A grid image comes before its caption, and the left
  image/caption pair comes before the right one.
- **Optional informational keys**: `hyphenated_breaks` lists the words the generator actually
  broke at a line end, and `split_across_pages` / `split_across_columns` give the indices of the
  blocks that cross a break.

## Baseline caveat

`BASELINE.md` records scores for the parser at a given commit. Work on heuristics that happens on
another branch (Phase 0 runs in parallel) may shift these numbers once merged. Re-run
`./dev score` after merging, and record a new baseline rather than comparing across branches.

## Quality gate

`scripts/check_scores.py` scores the gold and holdout sets with the v2 parser (no private
documents) and fails when a MEAN metric drops below its minimum in `thresholds.json`, or when a
document crashes. CI runs it in the `quality` job. The minimums sit about 0.02 below the Phase 1
results and never below the acceptance targets stored in the same file. Raise them when the
parser improves.

```
PYTHONPATH=engine venv/bin/python scripts/check_scores.py                # gold + holdout
PYTHONPATH=engine venv/bin/python scripts/check_scores.py --set holdout
```
