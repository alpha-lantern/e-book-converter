# Developing Phase 2 locally

Everything here runs against a **local** Supabase stack in Docker. Nothing in
this guide touches the hosted project.

> The main checkout's Supabase CLI is linked to **production**. Never run
> `supabase db push`, `supabase link`, `supabase functions deploy`,
> `supabase secrets ...` or anything with `--linked`. The commands below are
> local only.

## Prerequisites

- Docker (running), the Supabase CLI (CI pins 2.106.0), Node 22, Python 3.12.
- `npm install` at the repo root. One install covers every npm workspace:
  `packages/codex-ui`, `reader`, `editor` and `e2e`.
- The Python venv. `./dev` creates it on first use from `engine/requirements.txt`.

## 1. Local stack

```bash
supabase start          # Postgres, Auth, Storage, REST, Realtime, Mailpit, Studio
supabase status         # URLs; Studio at http://127.0.0.1:54323, mail at :54324
supabase test db        # pgTAP tests in supabase/tests/database
```

`supabase start` applies `supabase/migrations/` to a fresh local database.
Only reset it (`supabase db reset`) when nobody else is using the stack: it
wipes the local data.

`./dev worker` and `./dev e2e` read the local URL and keys from
`supabase status -o env` themselves. They never read `.env` and never print
the keys. Both refuse to run if the URL isn't localhost, 127.0.0.1 or
host.docker.internal.

## 2. Parse worker (`./dev worker`)

In production, a parse runs in GitHub Actions (`.github/workflows/parse.yml`),
dispatched by the `trigger-parser` edge function. Locally, `./dev worker` takes
its place:

```bash
./dev worker              # poll every 3 s until Ctrl+C
./dev worker --once       # one pass, then exit
```

It looks for books with `status = 'processing'` that have a parse request (a
row in `parse_requests`, written by `request_parse()`). It handles them oldest
request first, running the same steps as parse.yml:

1. `scripts/download_pdf.py`
2. `python -m codex_engine.main` (no credentials in this step)
3. `scripts/sync_manifest.py`, or `sync_manifest.py --mark-failed` if a step fails after the download

How it behaves:

- **Steps stay in the scripts.** The worker calls the scripts through their command-line entry points and doesn't copy their logic. Parser and sync changes (manifest versions, private images) therefore apply here automatically, as long as the scripts keep their arguments. If parse.yml changes its commands, update `build_steps()` in `scripts/dev_worker.py`.
- **One worker per stack.** A file lock in the temp directory prevents a second worker.
- **One attempt per request.** Each parse request is tried once per worker process. A failed book doesn't loop, and a new `request_parse()` call queues it again.
- **No GitHub token.** Locally, the `trigger-parser` function has no `GITHUB_PAT`, so it stops before calling `request_parse()`. A book uploaded that way stays `processing` without a request, and the worker ignores it. Until the editor's local path calls `request_parse()` directly (or the function gets a local mode), queue such a book from Studio's SQL editor, as its owner, or use the e2e helper `createBookApi()`.

Unit tests: `PYTHONPATH=engine pytest engine/tests/test_dev_worker.py`. They need no network.

## 3. Editor and reader

```bash
npm run -w editor dev     # editor (Vite); ?mock=1 uses the in-memory backend
./dev reader              # reader (Astro) with ./manifest.json if present
```

The editor reads the local stack URL and anon key from its own Vite env (see
`editor/README` when it lands). `./dev e2e` passes `VITE_SUPABASE_URL` and
`VITE_SUPABASE_ANON_KEY` to the editor it starts.

## 4. End-to-end tests (`./dev e2e`)

Playwright, in the `e2e` workspace:

```bash
./dev worker &            # conversions need it
./dev e2e                 # starts the editor (E2E_START_EDITOR=1), installs Chromium, runs specs
./dev e2e --grep isolation
npm run -w e2e test:list  # list specs without a stack
```

The fixtures create two confirmed users per run through the local auth admin
API, and delete them afterwards.

| Spec | Covers | State |
| --- | --- | --- |
| `isolation.spec.ts` (API) | user B can't read A's book, versions or PDF, or re-queue it | runs now (stack only) |
| `isolation.spec.ts` (UI) | B's library doesn't show A's book; a direct link shows "not found" | `fixme` until the editor exists |
| `convert-edit.spec.ts` | sign in → upload → conversion → edit → save → reload → preview | `fixme` until the editor exists |
| `signup.spec.ts` | open sign-up, email confirmation through Mailpit, weak password rejected | `fixme` until the editor exists |

When the editor lands, remove `test.fixme` and adjust the role and label
locators to the real screens. Keep using roles and labels, not CSS selectors.

## 5. CI

`.github/workflows/ci.yml` has these jobs:

- **engine, ocr, contract, quality:** Python.
- **web:** `npm ci` at the root, then codex-ui and reader check/test/build, and the e2e type-check.
- **editor:** skipped until `editor/package.json` exists.
- **supabase:** local stack, `supabase test db`. No secrets.
- **e2e:** manual only. Run it with "Run workflow" (`workflow_dispatch`).
