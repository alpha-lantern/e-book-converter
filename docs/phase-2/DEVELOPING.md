# Developing Phase 2 locally

Everything here runs against a **local** Supabase stack in Docker. Nothing in
this guide touches the hosted project.

> The main checkout's Supabase CLI is linked to **production**. Never run
> `supabase db push`, `supabase link`, `supabase functions deploy`,
> `supabase secrets ...` or anything with `--linked`. The commands below are
> local only.

## Prerequisites

- Docker (running), the Supabase CLI (CI pins 2.106.0), Node 22 (22.23.4 or later, required by Astro 7), Python 3.12.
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

Phase 3 adds `VITE_READER_URL` (the hosted reader's origin, for published-book links) and the publish
flow; see [../phase-3/EDITOR.md](../phase-3/EDITOR.md).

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

| Spec | Covers |
| --- | --- |
| `isolation.spec.ts` (API) | user B can't read A's book, versions, PDF or images, save over it, or re-queue it |
| `isolation.spec.ts` (UI) | B's library doesn't show A's book; a direct link shows "Book not found" |
| `convert-edit.spec.ts` | sign in → upload → conversion → edit → autosave → reload → restore (with keystrokes typed just before it) → preview → delete (versions, PDF and images gone) |
| `publish.spec.ts` | Phase 3: convert with cover → publish (rights required) → public page without a session → anonymous refusals → update, hide, custom cover → slug lock → offline reload → unpublish → delete while published. Needs `publish-book` served and the hosted reader (`E2E_START_READER=1`, built with `build:hosted` against the local stack) |
| `signup.spec.ts` | open sign-up (email confirmation through Mailpit when it is on), sign out and in again; weak password rejected |

No spec is `fixme` any more. The editor that Playwright starts gets
`VITE_CODEX_PARSE_MODE=local`, so uploads call `request_parse()` and
`./dev worker` converts them. Keep locators on roles and labels, not CSS
selectors.

## 4b. Unsaved changes in the editor

Autosave waits 1.5 s after the last change. Before anything that would throw
the canvas away, the editor saves what is pending and waits for it
(`Autosaver.settle()`):

- **Restoring a version:** pending edits are saved first (as an edit version),
  then the restore runs with the new revision.
- **Leaving through the app:** the "Library" back link, the "Codex" header link
  and "Sign out" wait for the save (`app/LeaveGuard.tsx`), so the prompt
  appears before anything changes. Sign-out is not a navigation, so it must
  keep going through `useLeaveGuard().confirmLeave()`.
- **Browser back/forward, and any other navigation away from the book:** the
  app runs in a data router (`createBrowserRouter` in `main.tsx`, with one
  catch-all route that renders the existing `<Routes>`), so the editor holds
  the navigation with react-router's `useBlocker` until the pending save is
  done, then lets it through. In-app links that already settled pass straight
  through.
- **When the save fails** (conflict, invalid manifest, offline, signed out),
  a dialog asks whether to discard the changes. Cancel keeps the user in the
  editor with the changes; "Discard" drops them.
- **Closing or reloading the tab:** the browser's own "leave site?" warning
  appears while changes are unsaved (`beforeunload`), and a save is sent.
- **Unmount:** as a last resort the canvas still sends a pending save when it
  unmounts, without waiting.

## 5. CI

`.github/workflows/ci.yml` has these jobs:

- **engine, ocr, contract, quality:** Python.
- **web:** `npm ci` at the root, then codex-ui and reader check/test/build, and the e2e type-check.
- **editor:** skipped until `editor/package.json` exists.
- **supabase:** local stack, `supabase test db`. No secrets.
- **e2e:** manual only. Run it with "Run workflow" (`workflow_dispatch`). It also serves the edge functions (`supabase functions serve`, `ALLOWED_ORIGINS=http://127.0.0.1:5173`), builds the hosted reader against the local stack and runs it with `astro preview` on port 4321.
