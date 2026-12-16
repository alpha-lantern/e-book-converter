# AI enhancer (optional, off by default)

`engine/codex_engine/pipeline/enhance.py` is an optional stage between `structure` and
`assemble`. It asks a model (Anthropic Claude or Google Gemini) to fix structural mistakes in the rule-based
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
  made and neither the `anthropic` nor the `google-genai` package is imported. The simulated mode (`--enhance simulated`)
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
- Data sent to the API is processed under the key owner's agreement with Anthropic or Google
  (including its retention terms). Check that agreement before enabling the enhancer for client
  books.

### Gemini free tier: do not send client books

**Client or confidential books must only be enhanced on a paid tier, or not at all.** Google's
terms for the Gemini API free tier ("Unpaid Services") say that Google uses submitted content and
generated responses to provide and improve its products, that human reviewers may read, annotate
and process API input and output, and: "Do not submit sensitive, confidential, or personal
information to the Unpaid Services." On the paid tier, Google says it does not use prompts or
responses to improve its products and logs them for a limited period only to detect policy
violations. The pricing page lists "Used to improve our products: Yes" for the free tier and "No"
for the paid tier of every Flash and Flash-Lite model. Sources:
<https://aistudio.google.com/docs/terms> and <https://aistudio.google.com/docs/pricing>
(read 2026-12-16; the old `ai.google.dev/gemini-api/docs/...` URLs redirect there). The terms
also say that apps offered to users in the EEA, Switzerland or the UK must use paid services only.

Guardrails in the engine:

- `CODEX_GEMINI_TIER=free|paid` (default `free`) declares which tier your key is on. The engine
  cannot detect the tier from the key, so this is your declaration; set `paid` only for a key on
  a billing-enabled project.
- On the free tier, every `gemini` run prints a one-time warning to stderr (CLI `parse` and
  `./dev score`): Google may use the requests to improve its products; do not send client or
  confidential books.
- `./dev score --enhance gemini` refuses to run on the free tier unless `--no-private` is given
  (`engine/gold/private/` holds client books), or the holdout set is scored. With
  `CODEX_GEMINI_TIER=paid` it scores private documents too, like `anthropic`.

## Command line

```bash
./dev parse book.pdf manifest.json --enhance simulated     # offline, deterministic
./dev parse book.pdf manifest.json --enhance anthropic     # sends block text to the Claude API
./dev parse book.pdf manifest.json --enhance anthropic --enhance-model <model-id>
./dev parse book.pdf manifest.json --enhance gemini        # sends block text to the Gemini API
./dev score --no-private --enhance simulated
./dev score --no-private --enhance gemini                  # free tier: --no-private is required
```

- `--enhance` takes `none` (default), `simulated`, `anthropic` or `gemini`; `--enhance-model`
  picks the model (defaults: `DEFAULT_MODEL` for `anthropic`, `GEMINI_DEFAULT_MODEL` for
  `gemini`, both in `enhance.py`).
- The enhancer needs the v2 pipeline: `--enhance` with `--pipeline v1` (or `CODEX_PIPELINE=v1`)
  is a usage error.
- If `anthropic` or `gemini` is requested but its API key is not set or its SDK is not
  installed, `parse` prints a warning and converts the book without the enhancer.
- After an enhanced run, `parse` prints the chunks sent, operations applied and rejected, token
  usage and the estimated cost.

## Gemini backend

Install the optional dependency (`pip install -r engine/requirements-enhance.txt`, which includes
`google-genai`) and set `GEMINI_API_KEY` (or `GOOGLE_API_KEY`; if both are set, `GOOGLE_API_KEY`
wins, as in the SDK). Keys come from a free or paid project in Google AI Studio. Read the
free-tier warning above first.

| Setting | Meaning |
|---|---|
| `GEMINI_API_KEY` / `GOOGLE_API_KEY` | API key, read from the environment only; never logged. |
| `CODEX_GEMINI_TIER` | `free` (default) or `paid`: privacy warning, scoring guard, cost report. |
| `CODEX_GEMINI_MIN_INTERVAL` | Seconds between requests. Default 6 on the free tier, 0 on paid. |
| `--enhance-model` | Model ID. Default `gemini-3.5-flash-lite`. |

Facts checked on 2026-12-16 against Google's official docs:

- **SDK:** `google-genai` (PyPI; 3.10.0 was current, `>=3.10.0,<4.0.0` is required). The client
  calls `client.models.generate_content` with `system_instruction`, `response_mime_type:
  "application/json"` and `response_json_schema`. Google now recommends the newer Interactions
  API and calls `generateContent` "a legacy API" that "is still supported"
  (<https://aistudio.google.com/llms.txt>). The enhancer uses `generateContent` on purpose: it is
  stateless, while the Interactions API stores every interaction server-side by default (1 day
  on the free tier, 55 days on paid) unless `store=false` is sent
  (<https://aistudio.google.com/docs/interactions-overview.md>).
- **Default model:** `gemini-3.5-flash-lite`, listed as stable, with structured outputs and on
  the free tier; the models page recommends it (or Gemini 4 Hydrogen) for new projects
  (<https://aistudio.google.com/docs/models>,
  <https://aistudio.google.com/docs/models/gemini-3.5-flash-lite.md>). Other Flash-Lite models on
  the free tier: `gemini-3.1-flash-lite`, `gemini-2.5-flash-lite`. Flash-Lite models think at
  the `minimal` level by default and cannot turn thinking fully off; thinking tokens are billed
  as output (<https://aistudio.google.com/docs/thinking.md?generate-content=true>). The client
  leaves the model's default unless `thinking_level` is passed.
- **Schema:** Gemini's JSON-schema subset does not list `const`, and expresses nullable values as
  a type array, so `GEMINI_OPS_JSON_SCHEMA` is `OPS_JSON_SCHEMA` with `{"const": "merge"}` turned
  into `{"type": "string", "enum": ["merge"]}` and the nullable heading level into
  `{"type": ["integer", "null"]}` (<https://aistudio.google.com/docs/structured-output>). The ops
  and their validation are identical; Pydantic re-checks every op.
- **Prices:** the free tier is "Free of charge", so free-tier runs report cost 0 with a
  `cost_note`. Paid prices for the three Flash-Lite models are in `PRICES_PER_MTOK`
  (<https://aistudio.google.com/docs/pricing>; `gemini-3.5-flash-lite`: $0.30 input, $2.50
  output, $0.03 cached input per million tokens). Re-check before budgeting.
- **Rate limits:** Google does not publish free-tier limits for the Flash or Flash-Lite models in
  its docs: "Rate limits ... can be viewed in Google AI Studio"
  (<https://aistudio.google.com/docs/rate-limits>). Check your project's limits there and set
  `CODEX_GEMINI_MIN_INTERVAL` to match. The default of 6 seconds is a conservative guess, not a
  published number.

**Retries and rate limiting.** The SDK's own retries are turned off. The client retries 429, 408
and 5xx responses up to 4 times with exponential backoff (2 s, 4 s, 8 s, 16 s plus jitter, at
most 60 s). If the error carries a retry hint (a `Retry-After` header or a `RetryInfo`
`retryDelay`; Google does not document either for the Gemini API, so this is best effort), the
client waits at least that long. A hint above 60 s (for example a daily quota) ends the retries
at once. When a 429 persists, the chunk keeps its rule-based blocks with an
`enhance_chunk_failed` warning and the client makes no further requests for the rest of the run.
Other errors (400, blocked prompts, truncated or malformed JSON, timeouts) also fall back to the
rule-based blocks. The enhancer never fails a conversion.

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
price table (`PRICES_PER_MTOK` in `enhance.py`, taken from Anthropic's and Google's published
prices; re-check them before budgeting). Gemini free-tier runs report cost 0 with a note. Per-document caps on chunks and tokens stop a run early with a warning.
API errors, timeouts and malformed answers fall back to the rule-based blocks, so the enhancer
never makes a conversion fail.

## Status

Built and tested against a simulated client and fake SDK modules only (no API calls).
Behaviour, quality, cost and rate-limit handling with a real model have not been measured yet.
