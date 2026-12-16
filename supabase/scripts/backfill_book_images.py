#!/usr/bin/env python3
"""One-off: copy Phase 1 parse images into the private book_images bucket.

The 20261216000000_manifest_versions migration turns every existing manifest
into version 1 (asset_prefix 'p1') and rewrites image srcs from public
book_assets URLs to "assets/<name>". This script copies the files to match:

    book_assets/<owner>/<book>/assets/<name>.webp  ->  book_images/<owner>/<book>/p1/<name>.webp

The owner runs it once after deploying the migration, with the service role.
It is idempotent (uploads use x-upsert) and leaves book_assets untouched.

Usage (repo root):
    NEXT_PUBLIC_SUPABASE_URL=... SUPABASE_SERVICE_ROLE_KEY=... \\
        python supabase/scripts/backfill_book_images.py            # dry run (default)
    ... python supabase/scripts/backfill_book_images.py --apply    # copy

Safety:
  * Dry run unless --apply is given: it only reads and prints what it would copy.
  * Refuses any non-local Supabase URL unless --i-know-this-is-production is given.
  * Only names that pass scripts/pipeline_security.py validation are copied, only
    within the same owner/book folder, and only WebP files up to 10 MiB.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from pipeline_security import (  # noqa: E402
    ASSETS_BUCKET,
    IMAGES_BUCKET,
    ValidationError,
    asset_name_from_src,
    asset_object_path,
    image_object_path,
    validate_book_id,
    validate_owner_id,
)

LOCAL_HOSTS = {"localhost", "127.0.0.1", "host.docker.internal"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024
PAGE_SIZE = 100
PREFIX = "p1"


class BackfillError(RuntimeError):
    pass


def check_target(url: str | None, allow_production: bool) -> str:
    if not url:
        raise BackfillError("NEXT_PUBLIC_SUPABASE_URL is not set")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise BackfillError("NEXT_PUBLIC_SUPABASE_URL is malformed")
    if parsed.hostname not in LOCAL_HOSTS and not allow_production:
        raise BackfillError("refusing a non-local Supabase URL without --i-know-this-is-production")
    if parsed.scheme != "https" and parsed.hostname not in LOCAL_HOSTS:
        raise BackfillError("a non-local Supabase URL must use https")
    return url.rstrip("/")


def _auth(key: str) -> dict[str, str]:
    return {"apikey": key, "Authorization": f"Bearer {key}"}


def list_versions(client: httpx.Client, base: str, key: str) -> list[dict[str, Any]]:
    """All backfilled version-1 rows with their owner."""
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        response = client.get(
            f"{base}/rest/v1/manifest_versions",
            headers=_auth(key),
            params={"version": "eq.1", "source": "eq.parse", "asset_prefix": f"eq.{PREFIX}",
                    "select": "book_id,manifest,books(owner_id)", "order": "book_id",
                    "limit": str(PAGE_SIZE), "offset": str(offset)},
        )
        response.raise_for_status()
        page = response.json()
        if not isinstance(page, list):
            raise BackfillError("unexpected response while listing versions")
        rows.extend(page)
        if len(page) < PAGE_SIZE:
            return rows
        offset += PAGE_SIZE


def plan_copies(row: dict[str, Any]) -> tuple[str, str, list[tuple[str, str]]]:
    """(owner, book, [(source path, destination path)]) for one version row."""
    book = validate_book_id(row.get("book_id"))
    owner = validate_owner_id((row.get("books") or {}).get("owner_id"))
    names: list[str] = []
    for block in (row.get("manifest") or {}).get("blocks") or []:
        if not isinstance(block, dict) or not isinstance(block.get("src"), str):
            continue
        try:
            name = asset_name_from_src(block["src"])
        except ValidationError:
            continue  # not a backfilled Phase 1 image (the migration NOTICE lists these books)
        if name not in names:
            names.append(name)
    return owner, book, [(asset_object_path(owner, book, n), image_object_path(owner, book, PREFIX, n))
                         for n in names]


def copy_object(client: httpx.Client, base: str, key: str, source: str, destination: str) -> str:
    """Returns "copied" or "missing"; raises on other failures."""
    response = client.get(f"{base}/storage/v1/object/{ASSETS_BUCKET}/{quote(source, safe='/')}",
                          headers=_auth(key))
    if response.status_code in (400, 404):
        return "missing"
    response.raise_for_status()
    data = response.content
    if len(data) > MAX_IMAGE_BYTES:
        raise BackfillError("source image exceeds 10 MiB")
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise BackfillError("source image is not WebP")
    upload = client.post(
        f"{base}/storage/v1/object/{IMAGES_BUCKET}/{quote(destination, safe='/')}",
        headers={**_auth(key), "Content-Type": "image/webp", "x-upsert": "true"},
        content=data,
    )
    upload.raise_for_status()
    return "copied"


def run(apply: bool, allow_production: bool, client: httpx.Client | None = None) -> int:
    base = check_target(os.environ.get("NEXT_PUBLIC_SUPABASE_URL"), allow_production)
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not key:
        raise BackfillError("SUPABASE_SERVICE_ROLE_KEY is not set")
    own_client = client is None
    client = client or httpx.Client(timeout=60.0, follow_redirects=False)
    totals = {"planned": 0, "copied": 0, "missing": 0, "failed": 0}
    try:
        for row in list_versions(client, base, key):
            try:
                owner, book, copies = plan_copies(row)
            except ValidationError:
                totals["failed"] += 1
                print("skipped a version row with an invalid book/owner id")
                continue
            totals["planned"] += len(copies)
            print(f"book {book}: {len(copies)} image(s){'' if apply else ' (dry run)'}")
            if not apply:
                continue
            for source, destination in copies:
                try:
                    totals[copy_object(client, base, key, source, destination)] += 1
                except (BackfillError, httpx.HTTPError) as exc:
                    totals["failed"] += 1
                    print(f"  failed: {type(exc).__name__}")
    finally:
        if own_client:
            client.close()
    print("summary: " + ", ".join(f"{k} {v}" for k, v in totals.items()))
    return 1 if totals["failed"] else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="copy the files (default: dry run)")
    parser.add_argument("--i-know-this-is-production", dest="production", action="store_true",
                        help="allow a non-local Supabase URL")
    args = parser.parse_args(argv)
    try:
        return run(args.apply, args.production)
    except BackfillError as exc:
        print(f"Error: {exc}")
        return 2
    except httpx.HTTPStatusError as exc:
        print(f"Error: upstream request failed with HTTP {exc.response.status_code}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
