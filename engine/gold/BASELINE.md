# Gold-set baseline

## v2 (Phase 1 final)

- **Date:** 2026-12-15
- **Commit measured:** `078a555` (branch `worktree-agent-ac3522f2dbe2b1f39`, based on `revamp/phase-1` at `0da4efe`; v2 is the default parser)
- **Command:** `./dev score --no-private` (pipeline v2, the default)
- **Private PDFs:** not included.
- **Quality gate:** `scripts/check_scores.py` fails CI below the minimums in
  `engine/gold/thresholds.json`.

MEAN row:

```
| MEAN (labelled) | 8 docs |  | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 | 1.000 | 1.000 | 1.000 | crashed 0, missing 0 |
```

Full output:

```
pipeline: v2
| doc | status | blocks exp/out | text F1 (R/P) | seg F1 (P/R) | head F1 (P/R) | list F1 | img F1 | order | flags |
|---|---|---|---|---|---|---|---|---|---|
| a_simple_prose | scored | 12/12 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 | heading_share>30% |
| b_two_column | scored | 11/11 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 |  |
| c_running_heads | scored | 13/13 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 | heading_share>30%, raw_text_recall<98% |
| d_lists | scored | 11/11 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 | - | 1.000 | raw_text_recall<98% |
| e_hyphenation | scored | 3/3 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 | heading_share>30%, raw_text_recall<98% |
| f_bold_heading | scored | 7/7 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 | heading_share>30% |
| g_page_break | scored | 8/8 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 |  |
| h_image_caption | scored | 5/5 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | - | 1.000 | 1.000 |  |
| MEAN (labelled) | 8 docs |  | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 | 1.000 | 1.000 | 1.000 | crashed 0, missing 0 |

Legend: text = word-multiset F1 (recall/precision); seg = block-boundary F1 (precision/recall); head = heading F1 with level (precision/recall); order = share of block pairs in correct order. See engine/gold/README.md.
```

Every gold document scores 1.000 on every metric with v2. The gold set was used while the v2
stages were developed, so these numbers measure fit, not generalisation; the holdout set
(`holdout/BASELINE.md`) is the check for that.

## v1 (Phase 0 baseline, legacy parser)

- **Date:** 2026-12-15
- **Commit measured:** `43af8cf` (branch `worktree-agent-a5d56686e12ff5a76`, parser as on `main` at `3e65e98`, plus the `convert()` refactor, which does not change output)
- **Command:** `./dev score`
- **Private PDFs:** two private real-world samples were scored locally (sanity checks only; not
  committed, rows omitted here). See `engine/gold/private/README.md`.

> Work on heuristics on another Phase 0 branch may shift these numbers once merged. Re-run and
> record a new baseline after merging; do not compare across branches.

| doc | status | blocks exp/out | text F1 (R/P) | seg F1 (P/R) | head F1 (P/R) | list F1 | img F1 | order | flags |
|---|---|---|---|---|---|---|---|---|---|
| a_simple_prose | scored | 12/35 | 1.000 (1.000/1.000) | 0.489 (0.324/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 | short_paragraphs(line-per-block?) |
| b_two_column | scored | 11/64 | 0.889 (0.858/0.924) | 0.231 (0.130/1.000) | 0.667 (0.667/0.667) | - | - | 0.867 | short_paragraphs(line-per-block?), raw_text_recall<98% |
| c_running_heads | scored | 13/50 | 0.983 (1.000/0.967) | 0.421 (0.267/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 | short_paragraphs(line-per-block?) |
| d_lists | scored | 11/19 | 0.973 (0.973/0.973) | 0.600 (0.429/1.000) | 1.000 (1.000/1.000) | 0.000 | - | 1.000 | short_paragraphs(line-per-block?), raw_text_recall<98% |
| e_hyphenation | scored | 3/11 | 0.885 (0.921/0.853) | 0.571 (0.400/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 | short_paragraphs(line-per-block?) |
| f_bold_heading | scored | 7/20 | 1.000 (1.000/1.000) | 0.480 (0.316/1.000) | 0.000 (0.000/0.000) | - | - | 1.000 | short_paragraphs(line-per-block?) |
| g_page_break | scored | 8/39 | 1.000 (1.000/1.000) | 0.311 (0.184/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 | short_paragraphs(line-per-block?) |
| h_image_caption | scored | 5/11 | 1.000 (1.000/1.000) | 0.462 (0.300/1.000) | 1.000 (1.000/1.000) | - | 0.000 | 1.000 | short_paragraphs(line-per-block?) |
| MEAN (labelled) | 8 docs |  | 0.966 (0.969/0.965) | 0.446 (0.294/1.000) | 0.833 | 0.000 | 0.000 | 0.983 | crashed 0, missing 0 |

Legend: text = word-multiset F1 (recall/precision); seg = block-boundary F1 (precision/recall); head = heading F1 with level (precision/recall); order = share of block pairs in correct order. See engine/gold/README.md.

### Reading the v1 baseline

- **Segmentation is the main failure.** The parser emits one block per visual line. Recall is
  1.000 on every document, because every line start is a boundary, and precision is between
  0.13 and 0.43. Mean seg F1 is 0.446.
- **Two-column layouts (`b`) break several metrics.** Y-clustering merges left- and right-column
  lines that share a baseline into one block, and glues the spans together without a space
  (`often,Grandmother`). This lowers text recall to 0.858, reading order to 0.867 and heading F1
  to 0.667, because the `Seasonal Habits` heading is merged with right-column text.
- **Span joins lose spaces.** Bullets fuse with the first word (`•Water`), which costs `d` 2.7%
  of its text. Emoji fuse with the following label the same way in one of the
  private samples.
- **Hyphenation is not repaired (`e`).** `radi-` + `ator` are scored as wrong words, giving
  text F1 0.885.
- **Page furniture is not stripped (`c`).** The running header and page numbers lower text
  precision to 0.967.
- **Headings depend on font size only.**
  - Bold body-size headings (`f`) are never detected.
  - A 24pt title that wraps onto two lines becomes two `h1` blocks, so `f` heading F1 is 0.000.
- **Lists, images and captions do not exist as types.** `li` F1 and `image` F1 are 0.000. The
  parser has no `li` type and emits no image blocks.
- **One private sample has no text layer** (image-only PDF), so the parser emits 0 blocks.
  Supporting it requires OCR, which is out of scope for the heuristics rewrite.
- **Reading order is otherwise perfect (1.000)** on single-column documents.
