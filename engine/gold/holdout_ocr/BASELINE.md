# OCR holdout baseline

> This set is blind during Phase 1c. Only the orchestrator scores it, at the end of the phase.
> The OCR author must not open, score or tune against it. See "holdout_ocr" in `../README.md`.

## v2 before OCR (Phase 1c start)

- **Date:** 2026-12-16
- **Commit measured:** `157688b` (branch `worktree-agent-a184938c48e74ce0d`, based on `revamp/phase-1c` at `4669ffd`; v2 is the default parser, no OCR)
- **Command:** `./dev score --set holdout_ocr` (pipeline v2, the default)

What it shows:

- The parser finds no text on any image-only or outlined page (`no_text_layer(needs OCR?)`).
- Only page 1 of `hoc07_mixed_layer`, which has a real text layer, is converted. That gives text
  recall 0.714 and a mean text F1 of 0.104.
- `seg F1` reads 1.000 on documents without output, because no tokens can be aligned, so there
  are no boundaries to score. Read `text F1` first.

MEAN row:

```
| MEAN (labelled) | 8 docs |  | 0.104 (0.089/0.125) | 1.000 (1.000/1.000) | 0.107 | 0.000 | n/a | 1.000 | crashed 0, missing 0 |
```

Full output:

```
pipeline: v2
set: holdout_ocr
| doc | status | blocks exp/out | text F1 (R/P) | seg F1 (P/R) | head F1 (P/R) | list F1 | img F1 | order | flags |
|---|---|---|---|---|---|---|---|---|---|
| hoc01_clean_prose | scored | 8/1 | 0.000 (0.000/0.000) | 1.000 (1.000/1.000) | 0.000 (0.000/0.000) | - | - | n/a | no_text_layer(needs OCR?) |
| hoc02_spanish_noise | scored | 7/1 | 0.000 (0.000/0.000) | 1.000 (1.000/1.000) | 0.000 (0.000/0.000) | - | - | n/a | no_text_layer(needs OCR?) |
| hoc03_rotated_lists | scored | 12/1 | 0.000 (0.000/0.000) | 1.000 (1.000/1.000) | 0.000 (0.000/0.000) | 0.000 | - | n/a | no_text_layer(needs OCR?) |
| hoc04_two_column | scored | 15/1 | 0.000 (0.000/0.000) | 1.000 (1.000/1.000) | 0.000 (0.000/0.000) | - | - | n/a | no_text_layer(needs OCR?) |
| hoc05_recipe | scored | 15/1 | 0.000 (0.000/0.000) | 1.000 (1.000/1.000) | 0.000 (0.000/0.000) | 0.000 | - | n/a | no_text_layer(needs OCR?) |
| hoc06_low_quality | scored | 7/1 | 0.000 (0.000/0.000) | 1.000 (1.000/1.000) | 0.000 (0.000/0.000) | - | - | n/a | no_text_layer(needs OCR?) |
| hoc07_mixed_layer | scored | 13/10 | 0.833 (0.714/1.000) | 1.000 (1.000/1.000) | 0.857 (1.000/0.750) | - | - | 1.000 |  |
| hoc08_outlined_text | scored | 6/0 | 0.000 (0.000/0.000) | 1.000 (1.000/1.000) | 0.000 (0.000/0.000) | - | - | n/a | no_blocks, no_text_layer(needs OCR?) |
| MEAN (labelled) | 8 docs |  | 0.104 (0.089/0.125) | 1.000 (1.000/1.000) | 0.107 | 0.000 | n/a | 1.000 | crashed 0, missing 0 |

Legend: text = word-multiset F1 (recall/precision); seg = block-boundary F1 (precision/recall); head = heading F1 with level (precision/recall); order = share of block pairs in correct order. See engine/gold/README.md.
```

## v2 + OCR (Phase 1c final), 2026-12-16

Scored after the OCR structure fixes, with Tesseract via PyMuPDF (eng+spa language data). MEAN (labelled), 8 docs:

| text F1 | seg F1 | head F1 | list F1 | img F1 | order |
|---|---|---|---|---|---|
| 0.997 (0.997/0.998) | 0.995 (0.990/1.000) | 1.000 | 0.950 | n/a | 1.000 |

Progression: no OCR 0.104 text F1; first OCR pass text 0.989, seg 0.865, head 0.851, list 0.536, order 0.978.
Retired into the regression suite (CI `ocr` job; see thresholds.json). Two diagnosis rounds used
general failure categories from this set, so it is no longer a blind test.
