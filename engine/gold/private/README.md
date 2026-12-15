# Private gold documents (local only)

This repository is public. Client books, third-party pages and any other PDF you do not have the
right to publish go **here**, and only here.

- Everything in this folder except this README is ignored by git (`engine/gold/private/*` in the
  root `.gitignore`), and the root `.gitignore` also ignores every `*.pdf` outside the synthetic
  gold set and test fixtures. These files are never committed.
- `./dev score` discovers `engine/gold/private/*.pdf` automatically. Each file is reported with
  its file name (stem) as id and the status suffix `(private)`.
- Without expectations a private document is scored on the sanity checks only (converts without
  crashing, block counts, raw-text recall). To score it fully, write
  `private/expected/<stem>.json` in the ground-truth format described in `../README.md`.
- The `MEAN (labelled)` row covers committed documents only, so the recorded baseline does not
  depend on which private files are on your machine. Labelled private documents add a separate
  `MEAN (incl. private)` row.
- `./dev score --no-private` skips this folder.

Score output may name private documents. Do not paste it into commits, issues or PRs without
removing those rows.
