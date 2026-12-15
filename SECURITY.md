# Security Policy

## Reporting a vulnerability

Please **do not** open a public issue for security problems.

Report vulnerabilities privately by opening a
[GitHub security advisory](../../security/advisories/new) on this repository
(Security tab -> "Report a vulnerability"). Include the affected component, steps
to reproduce, and the impact you expect. We will acknowledge the report, keep you
updated while we investigate, and credit you in the advisory if you wish.

Never include real credentials, access tokens or other people's data in a report.

## Threat model: PDF parser pipeline

```
admin app --(user JWT)--> trigger-parser edge function --(GitHub token)-->
repository_dispatch "parse-pdf" --> .github/workflows/parse.yml
  -> scripts/download_pdf.py   (service-role key)
  -> codex_engine.main         (no secrets; parses the untrusted PDF)
  -> scripts/sync_manifest.py  (service-role key)
```

Assets: the Supabase service-role key (bypasses Row Level Security), users' private
PDFs in the `raw_pdfs` bucket, and each user's books/manifests.

Assumptions and controls:

- **Every user is untrusted.** Sign-up is open, so any registered account can call
  the edge function. The function requires a valid user JWT, strictly validates
  `book_id` (UUID) and `storage_path` (`<user_id>/<name>_<uuid>.pdf`), requires the
  path to be inside the caller's own folder, and checks with the caller's own
  credentials (RLS applies) that the book exists, is owned by the caller and
  references exactly that file. Errors returned to clients are generic.
- **The dispatch payload is untrusted.** Anyone holding a GitHub token for this
  repository can send a `repository_dispatch`. The workflow never interpolates
  payload values into shell code (they are passed through `env:`), re-validates
  them, and `download_pdf.py` re-checks book ownership in the database before
  touching storage. Both scripts fail closed.
- **PDF contents are untrusted.** The parsing step runs without secrets. The
  manifest is validated against the `CodexManifest` schema before it is stored.
- **Workflow logs are public** (public repository). Scripts print only generic
  messages and never echo payload values, file names, keys or upstream response
  bodies.
- **CORS** on the edge function is restricted to the origins listed in the
  `ALLOWED_ORIGINS` environment variable (local development origins only when it
  is unset). CORS is not an authentication mechanism; the JWT check is.
- Workflow permissions are read-only, runs are time-limited, and runs for the same
  book are serialized.
