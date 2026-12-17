#!/usr/bin/env python3
"""Find (and optionally remove) book_images folders whose book no longer exists.

Images live at book_images/<owner>/<book>/p<N>/<name>. The editor removes a
book's folder before it deletes the book, but a parse that is still running
can upload images after that (scripts/sync_manifest.py removes its own uploads
when it notices, but a crash or a failed removal can still leave files). This
script lists every <owner>/<book>/ folder, asks the database which of those
books exist, and reports the folders of books that do not.

Usage (repo root, service role):
    NEXT_PUBLIC_SUPABASE_URL=... SUPABASE_SERVICE_ROLE_KEY=... \\
        python supabase/scripts/sweep_orphaned_images.py            # dry run (default)
    ... python supabase/scripts/sweep_orphaned_images.py --apply    # delete the files

Safety:
  * Dry run unless --apply is given: it only lists and prints.
  * Refuses any non-local Supabase URL unless --i-know-this-is-production is given.
  * Only folders whose owner and book names are strict lowercase UUIDs are
    considered; anything else is reported and left alone.
  * A folder is removed only when the books row is missing; books are checked
    right before the folder is listed for removal.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from pipeline_security import IMAGES_BUCKET, UUID_RE  # noqa: E402

LOCAL_HOSTS = {"localhost", "127.0.0.1", "host.docker.internal"}
LIST_PAGE = 1000      # Storage list API page size
REMOVE_BATCH = 1000   # Storage remove API: paths per call
LOOKUP_BATCH = 100    # book ids per PostgREST lookup
MAX_DEPTH = 4         # <owner>/<book>/p<N>/<file>; deeper levels are not expected


class SweepError(RuntimeError):
    pass


def check_target(url: str | None, allow_production: bool) -> str:
    if not url:
        raise SweepError("NEXT_PUBLIC_SUPABASE_URL is not set")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise SweepError("NEXT_PUBLIC_SUPABASE_URL is malformed")
    if parsed.hostname not in LOCAL_HOSTS and not allow_production:
        raise SweepError("refusing a non-local Supabase URL without --i-know-this-is-production")
    if parsed.scheme != "https" and parsed.hostname not in LOCAL_HOSTS:
        raise SweepError("a non-local Supabase URL must use https")
    return url.rstrip("/")


def _auth(key: str) -> dict[str, str]:
    return {"apikey": key, "Authorization": f"Bearer {key}"}


def list_entries(client: httpx.Client, base: str, key: str, prefix: str) -> list[dict[str, Any]]:
    """Every entry directly under ``prefix`` (folders have id None)."""
    entries: list[dict[str, Any]] = []
    offset = 0
    while True:
        response = client.post(
            f"{base}/storage/v1/object/list/{IMAGES_BUCKET}",
            headers=_auth(key),
            json={"prefix": prefix, "limit": LIST_PAGE, "offset": offset,
                  "sortBy": {"column": "name", "order": "asc"}},
        )
        response.raise_for_status()
        page = response.json()
        if not isinstance(page, list):
            raise SweepError("unexpected response while listing storage")
        entries.extend(e for e in page if isinstance(e, dict) and isinstance(e.get("name"), str))
        if len(page) < LIST_PAGE:
            return entries
        offset += LIST_PAGE


def _folders(entries: list[dict[str, Any]]) -> list[str]:
    return [e["name"] for e in entries if e.get("id") is None]


def list_files(client: httpx.Client, base: str, key: str, prefix: str, depth: int = 0) -> list[str]:
    """Every object path under ``prefix`` (recursive, bounded depth)."""
    if depth > MAX_DEPTH:
        raise SweepError("unexpectedly deep folder structure")
    paths: list[str] = []
    for entry in list_entries(client, base, key, prefix):
        path = f"{prefix}/{entry['name']}"
        if entry.get("id") is None:
            paths.extend(list_files(client, base, key, path, depth + 1))
        else:
            paths.append(path)
    return paths


def existing_books(client: httpx.Client, base: str, key: str, ids: list[str]) -> set[str]:
    found: set[str] = set()
    for start in range(0, len(ids), LOOKUP_BATCH):
        chunk = ids[start:start + LOOKUP_BATCH]
        response = client.get(
            f"{base}/rest/v1/books",
            headers=_auth(key),
            params={"select": "id", "id": f"in.({','.join(chunk)})"},
        )
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list):
            raise SweepError("unexpected response while reading books")
        found.update(r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str))
    return found


def remove_paths(client: httpx.Client, base: str, key: str, paths: list[str]) -> None:
    for start in range(0, len(paths), REMOVE_BATCH):
        response = client.request(
            "DELETE",
            f"{base}/storage/v1/object/{IMAGES_BUCKET}",
            headers={**_auth(key), "Content-Type": "application/json"},
            json={"prefixes": paths[start:start + REMOVE_BATCH]},
        )
        response.raise_for_status()


def find_orphans(client: httpx.Client, base: str, key: str) -> tuple[list[tuple[str, str]], int]:
    """([(owner, book)] folders whose book is missing, count of skipped non-UUID names)."""
    skipped = 0
    candidates: list[tuple[str, str]] = []
    for owner in _folders(list_entries(client, base, key, "")):
        if not UUID_RE.match(owner):
            skipped += 1
            continue
        for book in _folders(list_entries(client, base, key, owner)):
            if not UUID_RE.match(book):
                skipped += 1
                continue
            candidates.append((owner, book))
    present = existing_books(client, base, key, sorted({b for _, b in candidates}))
    return [(o, b) for o, b in candidates if b not in present], skipped


def run(apply: bool, allow_production: bool, client: httpx.Client | None = None) -> int:
    base = check_target(os.environ.get("NEXT_PUBLIC_SUPABASE_URL"), allow_production)
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not key:
        raise SweepError("SUPABASE_SERVICE_ROLE_KEY is not set")
    own_client = client is None
    client = client or httpx.Client(timeout=60.0, follow_redirects=False)
    totals = {"orphaned_folders": 0, "files": 0, "removed": 0, "failed": 0, "skipped_names": 0}
    try:
        orphans, totals["skipped_names"] = find_orphans(client, base, key)
        totals["orphaned_folders"] = len(orphans)
        for owner, book in orphans:
            # Check again right before acting on this folder.
            if apply and existing_books(client, base, key, [book]):
                continue
            files = list_files(client, base, key, f"{owner}/{book}")
            totals["files"] += len(files)
            print(f"book {book}: {len(files)} orphaned file(s){'' if apply else ' (dry run)'}")
            if not apply or not files:
                continue
            try:
                remove_paths(client, base, key, files)
                totals["removed"] += len(files)
            except httpx.HTTPError as exc:
                totals["failed"] += len(files)
                print(f"  failed: {type(exc).__name__}")
    finally:
        if own_client:
            client.close()
    print("summary: " + ", ".join(f"{k} {v}" for k, v in totals.items()))
    return 1 if totals["failed"] else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="delete the files (default: dry run)")
    parser.add_argument("--i-know-this-is-production", dest="production", action="store_true",
                        help="allow a non-local Supabase URL")
    args = parser.parse_args(argv)
    try:
        return run(args.apply, args.production)
    except SweepError as exc:
        print(f"Error: {exc}")
        return 2
    except httpx.HTTPStatusError as exc:
        print(f"Error: upstream request failed with HTTP {exc.response.status_code}")
        return 1
    except httpx.HTTPError:
        print("Error: network failure while contacting Supabase")
        return 1


if __name__ == "__main__":
    sys.exit(main())
