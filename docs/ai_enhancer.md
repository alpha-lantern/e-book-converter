# AI enhancer (optional, off by default)

`engine/codex_engine/pipeline/enhance.py` is an optional stage between `structure` and
`assemble`. It asks a model (Anthropic Claude) to fix structural mistakes in the rule-based
output: lines that belong to one paragraph, missed headings, list items, captions, and running
heads. The model returns only operations on existing blocks (`merge`, `set_kind`, `set_list`,
`drop_furniture`). It never returns text, so it cannot rewrite, add or translate content. Every
operation is validated, and a text-fidelity check discards any batch of operations that would
change the book's words.

## Privacy

- **Opt-in only.** The enhancer runs only when it is explicitly enabled (for example
  `pipeline.run(pdf, enhancer=...)`, `./dev parse book.pdf --enhance anthropic` or
  `./dev score --enhance anthropic`). The default is off.
- **Nothing is sent when it is disabled.** With the enhancer off (the default), no network call is
  made and the `anthropic` package is never imported. The simulated mode (`--enhance simulated`)
  is also fully offline.
- **What is sent when it is enabled:** the text of each block (inline markdown; very long blocks
  are shortened), plus layout hints: block index, kind, heading level, page number, font size and
  list properties, and document-wide font-size hints. Blocks are sent in windows of about 40, with
  a few neighbouring blocks for context. Images, file names, metadata and the PDF itself are not
  sent.
- **Bring your own key.** Self-hosters set `ANTHROPIC_API_KEY` in their own environment and
  install the optional dependency (`pip install -r engine/requirements-enhance.txt`). The key is
  read from that environment variable only, is never logged, and is not stored by the engine.
  Usage is billed to the key owner's Anthropic account.
- **Hosted deployments must obtain consent per book.** A hosted service that offers the enhancer
  must ask the book's owner before sending that book's content to a third-party API, record the
  consent, and leave the enhancer off for books without it.
- Data sent to the API is processed under the key owner's agreement with Anthropic (including
  its retention terms). Check that agreement before enabling the enhancer for client books.

## Command line

```bash
./dev parse book.pdf manifest.json --enhance simulated     # offline, deterministic
./dev parse book.pdf manifest.json --enhance anthropic     # sends block text to the Claude API
./dev parse book.pdf manifest.json --enhance anthropic --enhance-model <model-id>
./dev score --no-private --enhance simulated
```

- `--enhance` takes `none` (default), `simulated` or `anthropic`; `--enhance-model` picks the
  model for `anthropic` (default: `DEFAULT_MODEL` in `enhance.py`).
- The enhancer needs the v2 pipeline: `--enhance` with `--pipeline v1` (or `CODEX_PIPELINE=v1`)
  is a usage error.
- If `anthropic` is requested but `ANTHROPIC_API_KEY` is not set or the `anthropic` package is
  not installed, `parse` prints a warning and converts the book without the enhancer.
- After an enhanced run, `parse` prints the chunks sent, operations applied and rejected, token
  usage and the estimated cost.

## Hosted pipeline (not wired yet)

The hosted parse workflow (`.github/workflows/parse.yml`) does **not** pass `--enhance` and has no
`ANTHROPIC_API_KEY` secret, so hosted conversions never call the API today. It will be wired in a
later phase, together with the editor:

1. The editor asks the book's owner for consent before the first enhanced conversion of that
   book (opt-in, off by default) and records the decision per book in the database.
2. The trigger function only requests an enhanced run for books with recorded consent, and passes
   that as a strictly validated flag (an allowlisted value, never free text) in the dispatch payload.
3. `parse.yml` maps the flag to `--enhance anthropic` and exposes the API key only to that parse
   step, as a repository secret. Without consent, or without the key, the book is converted
   without the enhancer exactly as today.
4. The usage and cost summary is recorded with the job so spending can be tracked per book.

## Cost controls

Each run reports input, output and cached tokens, plus an estimated cost when the model is in the
price table (`PRICES_PER_MTOK` in `enhance.py`, taken from Anthropic's published prices; re-check
them before budgeting). Per-document caps on chunks and tokens stop a run early with a warning.
API errors, timeouts and malformed answers fall back to the rule-based blocks, so the enhancer
never makes a conversion fail.

## Status

Built and tested against a simulated client only. Behaviour, quality and cost with a real model
have not been measured yet.
