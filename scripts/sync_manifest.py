"""
Syncs a locally generated Codex JSON manifest to the Supabase database.

Usage:
    python scripts/sync_manifest.py <book_id> <manifest_path>
    python scripts/sync_manifest.py --mark-failed <book_id>

Environment:
    NEXT_PUBLIC_SUPABASE_URL   Supabase project URL
    SUPABASE_SERVICE_ROLE_KEY  service-role key (never logged)

Fails closed: the book_id must be a strict UUID, the manifest must validate
against the CodexManifest model, and every HTTP call must succeed, otherwise
the script exits non-zero. Output is kept generic because workflow logs of a
public repository are publicly readable.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

import httpx
from pydantic import ValidationError as PydanticValidationError

from pipeline_security import ValidationError, validate_book_id

PARSER_VERSION = "0.1.0"
MAX_MANIFEST_BYTES = 50 * 1024 * 1024  # 50 MiB
GENERIC_FAILURE_LOG = "Parsing pipeline failed while saving the manifest."


class SyncError(RuntimeError):
    """Generic, log-safe failure."""


def load_and_validate_manifest(manifest_path: str) -> dict[str, Any]:
    """Load the manifest file and validate it against CodexManifest."""
    # Imported lazily so the validation helpers stay importable without the
    # engine on sys.path (e.g. for unit tests of the URL/ID logic).
    from codex_engine.models import CodexManifest

    if not os.path.isfile(manifest_path):
        raise SyncError("manifest file not found")
    if os.path.getsize(manifest_path) > MAX_MANIFEST_BYTES:
        raise SyncError("manifest exceeds size limit")
    try:
        with open(manifest_path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SyncError("manifest is not valid JSON") from exc
    if not isinstance(raw, dict):
        raise SyncError("manifest root must be a JSON object")
    try:
        manifest = CodexManifest.model_validate(raw)
    except PydanticValidationError as exc:
        raise SyncError(
            f"manifest failed schema validation ({exc.error_count()} errors)"
        ) from exc
    # Re-serialise from the validated model so only schema-conformant data is stored.
    return manifest.model_dump(mode="json")


def _headers(key: str, prefer: str) -> dict[str, str]:
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Prefer": prefer,
    }


def _patch_status(
    client: httpx.Client, base_url: str, key: str, book_id: str, body: dict[str, Any]
) -> None:
    response = client.patch(
        f"{base_url}/rest/v1/books",
        params={"id": f"eq.{book_id}"},
        headers=_headers(key, "return=representation"),
        json=body,
    )
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list) or len(rows) != 1:
        raise SyncError("book row not found")


def sync_manifest(book_id: str, manifest_path: str) -> None:
    from download_pdf import PipelineError, validate_supabase_url

    book_id = validate_book_id(book_id)
    try:
        base_url = validate_supabase_url(os.environ.get("NEXT_PUBLIC_SUPABASE_URL"))
    except PipelineError as exc:
        raise SyncError(str(exc)) from exc
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not key:
        raise SyncError("service key is not configured")

    with httpx.Client(timeout=30.0, follow_redirects=False) as client:
        try:
            manifest_data = load_and_validate_manifest(manifest_path)

            # 1. Upsert the manifest (conflict target is the UNIQUE book_id column).
            response = client.post(
                f"{base_url}/rest/v1/codex_manifests",
                params={"on_conflict": "book_id"},
                headers=_headers(key, "resolution=merge-duplicates,return=minimal"),
                json={
                    "book_id": book_id,
                    "manifest_data": manifest_data,
                    "parser_version": PARSER_VERSION,
                },
            )
            response.raise_for_status()

            # 2. Only after the manifest is stored, mark the book completed.
            _patch_status(client, base_url, key, book_id, {"status": "completed", "error_log": None})
        except (SyncError, httpx.HTTPError):
            # Best effort: record a generic failure on the book, then re-raise.
            try:
                _patch_status(
                    client, base_url, key, book_id,
                    {"status": "failed", "error_log": GENERIC_FAILURE_LOG},
                )
            except Exception:  # noqa: BLE001 - never mask the original failure
                pass
            raise


def mark_failed(book_id: str) -> None:
    """Mark a (previously verified) book as failed with a generic message."""
    from download_pdf import PipelineError, validate_supabase_url

    book_id = validate_book_id(book_id)
    try:
        base_url = validate_supabase_url(os.environ.get("NEXT_PUBLIC_SUPABASE_URL"))
    except PipelineError as exc:
        raise SyncError(str(exc)) from exc
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not key:
        raise SyncError("service key is not configured")
    with httpx.Client(timeout=30.0, follow_redirects=False) as client:
        _patch_status(
            client, base_url, key, book_id,
            {"status": "failed", "error_log": "Parsing pipeline failed."},
        )


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "--mark-failed":
        action = lambda: mark_failed(argv[2])  # noqa: E731
    elif len(argv) == 3:
        action = lambda: sync_manifest(argv[1], argv[2])  # noqa: E731
    else:
        print("Usage: python scripts/sync_manifest.py <book_id> <manifest_path>")
        print("       python scripts/sync_manifest.py --mark-failed <book_id>")
        return 2
    try:
        action()
    except (ValidationError, SyncError) as exc:
        print(f"Error: {exc}")
        return 1
    except httpx.HTTPStatusError as exc:
        # Status code only: response bodies can echo request data.
        print(f"Error: upstream request failed with HTTP {exc.response.status_code}")
        return 1
    except httpx.HTTPError:
        print("Error: network failure while contacting Supabase")
        return 1
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
