#!/usr/bin/env python3
"""Find (and optionally remove) orphaned image folders in Supabase Storage.

Two kinds of orphans (``--scope``):
  images     book_images/<owner>/<book>/ folders whose book no longer exists
             (the default, as before);
  published  published/<book>/<publication>/ folders whose publication row
             no longer exists (an unpublish or republish whose file delete
             failed, a publish that failed and could not roll back, or a book
             deleted while published);
  all        both.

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
    ... python supabase/scripts/sweep_orphaned_images.py --scope all [--apply]

Safety:
  * Dry run unless --apply is given: it only lists and prints.
  * Refuses any non-local Supabase URL unless --i-know-this-is-production is given.
  * Only folders whose owner and book names are strict lowercase UUIDs are
    considered; anything else is reported and left alone.
  * A folder is removed only when the books row is missing; books are checked
    right before the folder is listed for removal.
  * published/: a folder is removed only when its publication row is missing
    (checked again right before removal) AND none of its files changed in the
    last --min-age-minutes (default 60), so a publish that is still copying
    files (its row does not exist yet) is never touched.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from pipeline_security import IMAGES_BUCKET, UUID_RE  # noqa: E402

PUBLISHED_BUCKET = "published"  # public bucket of frozen copies (Phase 3)
SCOPES = ("images", "published", "all")
DEFAULT_MIN_AGE = timedelta(minutes=60)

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


def list_entries(client: httpx.Client, base: str, key: str, prefix: str,
                 bucket: str = IMAGES_BUCKET) -> list[dict[str, Any]]:
    """Every entry directly under ``prefix`` (folders have id None)."""
    entries: list[dict[str, Any]] = []
    offset = 0
    while True:
        response = client.post(
            f"{base}/storage/v1/object/list/{bucket}",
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


def list_file_entries(client: httpx.Client, base: str, key: str, prefix: str,
                      bucket: str = IMAGES_BUCKET, depth: int = 0) -> list[tuple[str, dict[str, Any]]]:
    """Every object under ``prefix`` as (path, list entry) (recursive, bounded depth)."""
    if depth > MAX_DEPTH:
        raise SweepError("unexpectedly deep folder structure")
    files: list[tuple[str, dict[str, Any]]] = []
    for entry in list_entries(client, base, key, prefix, bucket):
        path = f"{prefix}/{entry['name']}"
        if entry.get("id") is None:
            files.extend(list_file_entries(client, base, key, path, bucket, depth + 1))
        else:
            files.append((path, entry))
    return files


def list_files(client: httpx.Client, base: str, key: str, prefix: str,
               bucket: str = IMAGES_BUCKET) -> list[str]:
    """Every object path under ``prefix`` (recursive, bounded depth)."""
    return [path for path, _ in list_file_entries(client, base, key, prefix, bucket)]


def existing_books(client: httpx.Client, base: str, key: str, ids: list[str],
                   table: str = "books") -> set[str]:
    found: set[str] = set()
    for start in range(0, len(ids), LOOKUP_BATCH):
        chunk = ids[start:start + LOOKUP_BATCH]
        response = client.get(
            f"{base}/rest/v1/{table}",
            headers=_auth(key),
            params={"select": "id", "id": f"in.({','.join(chunk)})"},
        )
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list):
            raise SweepError(f"unexpected response while reading {table}")
        found.update(r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str))
    return found


def existing_publications(client: httpx.Client, base: str, key: str, ids: list[str]) -> set[str]:
    return existing_books(client, base, key, ids, table="publications")


def remove_paths(client: httpx.Client, base: str, key: str, paths: list[str],
                 bucket: str = IMAGES_BUCKET) -> None:
    for start in range(0, len(paths), REMOVE_BATCH):
        response = client.request(
            "DELETE",
            f"{base}/storage/v1/object/{bucket}",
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


def find_orphaned_publications(client: httpx.Client, base: str, key: str
                               ) -> tuple[list[tuple[str, str]], int]:
    """([(book, publication)] folders of published/ without a publication row, skipped names)."""
    skipped = 0
    candidates: list[tuple[str, str]] = []
    for book in _folders(list_entries(client, base, key, "", PUBLISHED_BUCKET)):
        if not UUID_RE.match(book):
            skipped += 1
            continue
        for publication in _folders(list_entries(client, base, key, book, PUBLISHED_BUCKET)):
            if not UUID_RE.match(publication):
                skipped += 1
                continue
            candidates.append((book, publication))
    present = existing_publications(client, base, key, sorted({p for _, p in candidates}))
    return [(b, p) for b, p in candidates if p not in present], skipped


def _entry_time(entry: dict[str, Any]) -> datetime | None:
    """Latest of the entry's created_at / updated_at, or None when unreadable."""
    times = []
    for field in ("updated_at", "created_at"):
        value = entry.get(field)
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                continue
            times.append(parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc))
    return max(times) if times else None


def is_settled(files: list[tuple[str, dict[str, Any]]], now: datetime, min_age: timedelta) -> bool:
    """True when every file is older than min_age (unknown times count as recent)."""
    for _, entry in files:
        changed = _entry_time(entry)
        if changed is None or changed > now - min_age:
            return False
    return True


def _remove(client: httpx.Client, base: str, key: str, paths: list[str], bucket: str,
            totals: dict[str, int], removed_key: str) -> None:
    try:
        remove_paths(client, base, key, paths, bucket)
        totals[removed_key] += len(paths)
    except httpx.HTTPError as exc:
        totals["failed"] += len(paths)
        print(f"  failed: {type(exc).__name__}")


def sweep_images(client: httpx.Client, base: str, key: str, apply: bool, totals: dict[str, int]) -> None:
    orphans, totals["skipped_names"] = find_orphans(client, base, key)
    totals["orphaned_folders"] = len(orphans)
    for owner, book in orphans:
        # Check again right before acting on this folder.
        if apply and existing_books(client, base, key, [book]):
            continue
        files = list_files(client, base, key, f"{owner}/{book}")
        totals["files"] += len(files)
        print(f"book {book}: {len(files)} orphaned file(s){'' if apply else ' (dry run)'}")
        if apply and files:
            _remove(client, base, key, files, IMAGES_BUCKET, totals, "removed")


def sweep_published(client: httpx.Client, base: str, key: str, apply: bool, totals: dict[str, int],
                    now: datetime, min_age: timedelta) -> None:
    orphans, skipped = find_orphaned_publications(client, base, key)
    totals["skipped_names"] += skipped
    for book, publication in orphans:
        if apply and existing_publications(client, base, key, [publication]):
            continue
        files = list_file_entries(client, base, key, f"{book}/{publication}", PUBLISHED_BUCKET)
        if not is_settled(files, now, min_age):
            totals["published_recent"] += 1
            print(f"publication {publication} (book {book}): changed recently, left alone")
            continue
        totals["orphaned_publications"] += 1
        totals["published_files"] += len(files)
        print(f"publication {publication} (book {book}): {len(files)} orphaned file(s)"
              f"{'' if apply else ' (dry run)'}")
        if apply and files:
            _remove(client, base, key, [p for p, _ in files], PUBLISHED_BUCKET, totals, "published_removed")


def run(apply: bool, allow_production: bool, client: httpx.Client | None = None,
        scope: str = "images", min_age: timedelta = DEFAULT_MIN_AGE, now: datetime | None = None) -> int:
    if scope not in SCOPES:
        raise SweepError(f"unknown scope {scope!r}")
    if min_age < timedelta(0):
        raise SweepError("min age must not be negative")
    base = check_target(os.environ.get("NEXT_PUBLIC_SUPABASE_URL"), allow_production)
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not key:
        raise SweepError("SUPABASE_SERVICE_ROLE_KEY is not set")
    own_client = client is None
    client = client or httpx.Client(timeout=60.0, follow_redirects=False)
    totals = {"orphaned_folders": 0, "files": 0, "removed": 0, "failed": 0, "skipped_names": 0}
    if scope != "images":
        totals.update({"orphaned_publications": 0, "published_files": 0, "published_removed": 0,
                       "published_recent": 0})
    try:
        if scope in ("images", "all"):
            sweep_images(client, base, key, apply, totals)
        if scope in ("published", "all"):
            sweep_published(client, base, key, apply, totals, now or datetime.now(timezone.utc), min_age)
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
    parser.add_argument("--scope", choices=SCOPES, default="images",
                        help="images: book_images of deleted books (default); published: "
                             "published/ folders without a publication row; all: both")
    parser.add_argument("--min-age-minutes", type=int, default=int(DEFAULT_MIN_AGE.total_seconds() // 60),
                        help="published/ only: leave folders with files newer than this alone (default 60)")
    args = parser.parse_args(argv)
    try:
        return run(args.apply, args.production, scope=args.scope,
                   min_age=timedelta(minutes=args.min_age_minutes))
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
