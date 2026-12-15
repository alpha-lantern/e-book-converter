# Gold set and scoring harness

This directory is the measuring stick for the Codex parser. `./dev score` runs the parser on
every gold PDF and compares its output with hand-specified ground truth. Use it before and
after every parser change in Phase 1, and for the later AI enhancer pass.

```
./dev score                      # readable table (markdown-compatible)
./dev score --json               # full machine-readable report
./dev score --doc b_two_column   # one document (repeatable)
./dev score --no-private         # skip local private documents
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

## Baseline caveat

`BASELINE.md` records scores for the parser at a given commit. Work on heuristics that happens on
another branch (Phase 0 runs in parallel) may shift these numbers once merged. Re-run
`./dev score` after merging, and record a new baseline rather than comparing across branches.
