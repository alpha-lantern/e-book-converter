# Holdout-set baseline

> This set is scored by the orchestrator at the end of a phase, never while parser work is in
> progress. Compare a phase-end score with the gold-set score of the same commit. If the gold
> score improves and this one does not, the parser is overfitting. See "Holdout set" in
> `../README.md`.

## v2 (Phase 1 final)

- **Date:** 2026-12-15
- **Commit measured:** `078a555` (branch `worktree-agent-ac3522f2dbe2b1f39`, based on `revamp/phase-1` at `0da4efe`; v2 is the default parser)
- **Command:** `./dev score --set holdout` (pipeline v2, the default)

MEAN row:

```
| MEAN (labelled) | 12 docs |  | 0.999 (1.000/0.998) | 0.957 (0.931/1.000) | 0.978 | 1.000 | 1.000 | 0.991 | crashed 0, missing 0 |
```

Full output:

```
pipeline: v2
set: holdout
| doc | status | blocks exp/out | text F1 (R/P) | seg F1 (P/R) | head F1 (P/R) | list F1 | img F1 | order | flags |
|---|---|---|---|---|---|---|---|---|---|
| ho01_spanish_prose | scored | 11/11 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 | heading_share>30%, raw_text_recall<98% |
| ho02_gdocs_recipe | scored | 21/21 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 | - | 1.000 | raw_text_recall<98% |
| ho03_newsletter | scored | 24/25 | 0.993 (1.000/0.986) | 1.000 (1.000/1.000) | 0.933 (0.875/1.000) | - | 1.000 | 1.000 | heading_share>30% |
| ho04_mixed_columns | scored | 13/13 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 |  |
| ho05_sidebar | scored | 15/15 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 | - | 1.000 |  |
| ho06_footnotes | scored | 9/9 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 |  |
| ho07_drop_cap | scored | 7/9 | 1.000 (1.000/1.000) | 0.857 (0.750/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 | raw_text_recall<98% |
| ho08_nested_lists | scored | 14/14 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 | - | 1.000 | raw_text_recall<98% |
| ho09_numbered_headings | scored | 13/13 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | - | - | 1.000 | heading_share>30% |
| ho10_title_page | scored | 12/15 | 0.994 (1.000/0.989) | 0.957 (0.917/1.000) | 0.800 (0.667/1.000) | - | - | 1.000 | raw_text_recall<98% |
| ho11_image_grid | scored | 9/9 | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | 1.000 (1.000/1.000) | - | 1.000 | 1.000 |  |
| ho12_justified_columns | scored | 8/14 | 1.000 (1.000/1.000) | 0.667 (0.500/1.000) | 1.000 (1.000/1.000) | - | - | 0.893 |  |
| MEAN (labelled) | 12 docs |  | 0.999 (1.000/0.998) | 0.957 (0.931/1.000) | 0.978 | 1.000 | 1.000 | 0.991 | crashed 0, missing 0 |

Legend: text = word-multiset F1 (recall/precision); seg = block-boundary F1 (precision/recall); head = heading F1 with level (precision/recall); order = share of block pairs in correct order. See engine/gold/README.md.
```

Remaining gaps: `ho12_justified_columns` (segmentation 0.667, order 0.893), `ho07_drop_cap`
(segmentation 0.857), `ho10_title_page` (headings 0.800) and `ho03_newsletter` (headings 0.933).
`scripts/check_scores.py` fails CI below the minimums in `../thresholds.json`.

## Phase 1 starting point

- **Date:** 2026-12-15
- **Commit measured:** `3fbf33387e5afe7739e94b63062cf753d91e1eda` (branch
  `worktree-agent-a28a0c004a1076396`, based on `revamp/phase-1` at `e7a6802`). The v2 stages at
  this commit are the naive skeletons from the pipeline-contract commit.
- **Commands:** `./dev score --set holdout --pipeline v1` and `./dev score --set holdout --pipeline v2`
- **Private PDFs:** none. Private documents are never part of the holdout set.

### v1 (legacy parser)

```
pipeline: v1
set: holdout
| doc | status | blocks exp/out | text F1 (R/P) | seg F1 (P/R) | head F1 (P/R) | list F1 | img F1 | order | flags |
|---|---|---|---|---|---|---|---|---|---|
| ho01_spanish_prose | scored | 11/34 | 0.965 (0.977/0.954) | 0.556 (0.385/1.000) | 0.000 (0.000/0.000) | - | - | 1.000 | short_paragraphs(line-per-block?) |
| ho02_gdocs_recipe | scored | 21/27 | 0.950 (0.950/0.950) | 0.727 (0.571/1.000) | 1.000 (1.000/1.000) | 0.000 | - | 1.000 | short_paragraphs(line-per-block?), raw_text_recall<98% |
| ho03_newsletter | scored | 24/69 | 0.954 (0.948/0.960) | 0.429 (0.273/1.000) | 0.250 (1.000/0.143) | - | 0.000 | 0.838 | short_paragraphs(line-per-block?), raw_text_recall<98% |
| ho04_mixed_columns | scored | 13/49 | 0.997 (0.995/0.998) | 0.431 (0.275/1.000) | 0.333 (0.333/0.333) | - | - | 0.894 | short_paragraphs(line-per-block?) |
| ho05_sidebar | scored | 15/36 | 0.991 (0.990/0.993) | 0.485 (0.320/1.000) | 0.286 (0.333/0.250) | 0.000 | - | 0.819 | short_paragraphs(line-per-block?) |
| ho06_footnotes | scored | 9/20 | 1.000 (1.000/1.000) | 0.593 (0.421/1.000) | 0.500 (0.500/0.500) | - | - | 1.000 |  |
| ho07_drop_cap | scored | 7/21 | 0.983 (0.989/0.977) | 0.400 (0.250/1.000) | 0.000 (0.000/0.000) | - | - | 1.000 | short_paragraphs(line-per-block?) |
| ho08_nested_lists | scored | 14/21 | 0.969 (0.977/0.961) | 0.545 (0.462/0.667) | 1.000 (1.000/1.000) | 0.000 | - | 1.000 | short_paragraphs(line-per-block?), raw_text_recall<98% |
| ho09_numbered_headings | scored | 13/26 | 1.000 (1.000/1.000) | 0.649 (0.480/1.000) | 0.200 (0.333/0.143) | - | - | 1.000 | short_paragraphs(line-per-block?) |
| ho10_title_page | scored | 12/40 | 0.984 (1.000/0.968) | 0.478 (0.314/1.000) | 0.500 (0.500/0.500) | - | - | 1.000 | short_paragraphs(line-per-block?) |
| ho11_image_grid | scored | 9/10 | 0.966 (0.955/0.977) | 0.667 (0.500/1.000) | 1.000 (1.000/1.000) | - | 0.000 | 1.000 | short_paragraphs(line-per-block?), raw_text_recall<98% |
| ho12_justified_columns | scored | 8/34 | 0.931 (0.902/0.963) | 0.286 (0.167/1.000) | 1.000 (1.000/1.000) | - | - | 0.750 | short_paragraphs(line-per-block?), raw_text_recall<98% |
| MEAN (labelled) | 12 docs |  | 0.974 (0.974/0.975) | 0.520 (0.368/0.972) | 0.506 | 0.000 | 0.000 | 0.942 | crashed 0, missing 0 |

Legend: text = word-multiset F1 (recall/precision); seg = block-boundary F1 (precision/recall); head = heading F1 with level (precision/recall); order = share of block pairs in correct order. See engine/gold/README.md.
```

### v2 (skeleton stages at the base commit)

```
pipeline: v2
set: holdout
| doc | status | blocks exp/out | text F1 (R/P) | seg F1 (P/R) | head F1 (P/R) | list F1 | img F1 | order | flags |
|---|---|---|---|---|---|---|---|---|---|
| ho01_spanish_prose | scored | 11/34 | 0.965 (0.977/0.954) | 0.556 (0.385/1.000) | 0.000 (0.000/0.000) | - | - | 1.000 | short_paragraphs(line-per-block?) |
| ho02_gdocs_recipe | scored | 21/39 | 0.975 (1.000/0.952) | 0.870 (0.769/1.000) | 0.000 (0.000/0.000) | 0.000 | - | 1.000 | short_paragraphs(line-per-block?) |
| ho03_newsletter | scored | 24/82 | 0.993 (1.000/0.986) | 0.429 (0.273/1.000) | 0.000 (0.000/0.000) | - | 0.000 | 0.819 | short_paragraphs(line-per-block?) |
| ho04_mixed_columns | scored | 13/50 | 1.000 (1.000/1.000) | 0.431 (0.275/1.000) | 0.000 (0.000/0.000) | - | - | 0.910 | short_paragraphs(line-per-block?) |
| ho05_sidebar | scored | 15/38 | 1.000 (1.000/1.000) | 0.485 (0.320/1.000) | 0.000 (0.000/0.000) | 0.000 | - | 0.819 | short_paragraphs(line-per-block?) |
| ho06_footnotes | scored | 9/20 | 1.000 (1.000/1.000) | 0.593 (0.421/1.000) | 0.000 (0.000/0.000) | - | - | 1.000 |  |
| ho07_drop_cap | scored | 7/21 | 0.983 (0.989/0.977) | 0.400 (0.250/1.000) | 0.000 (0.000/0.000) | - | - | 1.000 | short_paragraphs(line-per-block?) |
| ho08_nested_lists | scored | 14/25 | 0.980 (1.000/0.962) | 0.667 (0.588/0.769) | 0.000 (0.000/0.000) | 0.000 | - | 1.000 | short_paragraphs(line-per-block?) |
| ho09_numbered_headings | scored | 13/26 | 1.000 (1.000/1.000) | 0.649 (0.480/1.000) | 0.000 (0.000/0.000) | - | - | 1.000 | short_paragraphs(line-per-block?) |
| ho10_title_page | scored | 12/40 | 0.984 (1.000/0.968) | 0.478 (0.314/1.000) | 0.000 (0.000/0.000) | - | - | 1.000 | short_paragraphs(line-per-block?) |
| ho11_image_grid | scored | 9/12 | 1.000 (1.000/1.000) | 0.667 (0.500/1.000) | 0.000 (0.000/0.000) | - | 0.000 | 0.967 | short_paragraphs(line-per-block?) |
| ho12_justified_columns | scored | 8/56 | 1.000 (1.000/1.000) | 0.250 (0.143/1.000) | 0.000 (0.000/0.000) | - | - | 0.750 | short_paragraphs(line-per-block?) |
| MEAN (labelled) | 12 docs |  | 0.990 (0.997/0.983) | 0.539 (0.393/0.981) | 0.000 | 0.000 | 0.000 | 0.939 | crashed 0, missing 0 |

Legend: text = word-multiset F1 (recall/precision); seg = block-boundary F1 (precision/recall); head = heading F1 with level (precision/recall); order = share of block pairs in correct order. See engine/gold/README.md.
```

### Reading the starting-point baseline

- **Segmentation stays line-per-block in both pipelines.** Mean seg F1 is 0.520 (v1) and
  0.539 (v2). Recall is close to 1, and precision is between 0.14 and 0.77.
- **Headings:**
  - v1 detects headings by font size only. It misses the Times headings in `ho01`, both chapter
    titles in `ho07` and most numbered headings in `ho09`, and partly misses the newsletter
    headings in `ho03`. Mean heading F1 is 0.506.
  - The v2 skeleton emits no headings (0.000).
- **Lists, images and captions are not produced** by either pipeline (F1 0.000).
- **Reading order breaks on multi-column and sidebar pages:**
  - `ho03` scores 0.838 (v1) and 0.819 (v2).
  - `ho05` scores 0.819 (both).
  - `ho04` scores 0.894 (v1) and 0.910 (v2).
  - `ho12` scores 0.750 (both). Its justified columns are aligned line by line.
- **Text fidelity:**
  - v2 recovers the words better (mean text F1 0.990 against 0.974). v1 loses text on the
    newsletter (`ho03`) and the justified columns (`ho12`). It glues spans from neighbouring
    columns that share a baseline (`courtyardNew`, `thewinter`). In `ho12` it also glues
    justified words that have no space glyph between them (`compostheap;everythingisborrowed,`).
  - Neither pipeline joins line-end hyphens (`ho01`), joins drop caps (`ho07`) or strips the
    furniture (`ho10`).
