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
  `pipeline.run(pdf, enhancer=...)` or `./dev score --enhance anthropic`). The default is off.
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

## Cost controls

Each run reports input, output and cached tokens, plus an estimated cost when the model is in the
price table (`PRICES_PER_MTOK` in `enhance.py`, taken from Anthropic's published prices; re-check
them before budgeting). Per-document caps on chunks and tokens stop a run early with a warning.
API errors, timeouts and malformed answers fall back to the rule-based blocks, so the enhancer
never makes a conversion fail.

## Status

Built and tested against a simulated client only. Behaviour, quality and cost with a real model
have not been measured yet.
