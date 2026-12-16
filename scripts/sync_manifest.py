"""
Syncs a locally generated Codex JSON manifest to the Supabase database.

Usage:
    python scripts/sync_manifest.py <book_id> <manifest_path>
    python scripts/sync_manifest.py --mark-failed <book_id>

Image assets: every image block's src must be "assets/<name>.webp" relative to
the manifest; the files are read from "<manifest dir>/assets/<name>.webp",
uploaded to the public `book_assets` bucket under
"<owner_id>/<book_id>/assets/<name>.webp" (owner_id read from the books row with
the service role, never from client input), and each src is rewritten to the
file's absolute public URL before the manifest is stored, so a stored manifest
is self-sufficient. Uploads happen before the manifest upsert, so a stored
manifest never references a missing file.

Scanned PDFs: the parser OCRs pages without a text layer when Tesseract is
available; pages it recovers lose their `no_text_layer` warning and become normal
text, so such a book completes like any other. If the manifest still carries a
`no_text_layer` warning and has no text blocks (OCR unavailable, failed or found
nothing), the book is marked failed with a friendly message instead of storing an
empty manifest (exit code 0: the pipeline worked, the input is unsupported). The
message says whether OCR was tried.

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
import stat
import sys
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import ValidationError as PydanticValidationError

from pipeline_security import (
    ASSETS_BUCKET,
    ValidationError,
    asset_name_from_src,
    asset_object_path,
    validate_book_id,
    validate_owner_id,
)

PARSER_VERSION = "0.1.0"
MAX_MANIFEST_BYTES = 50 * 1024 * 1024  # 50 MiB
GENERIC_FAILURE_LOG = "Parsing pipeline failed while saving the manifest."

# Asset limits. Per file matches the book_assets bucket limit (10 MiB, see
# supabase/migrations/20261215000000_security_hardening.sql).
MAX_ASSET_BYTES = 10 * 1024 * 1024
MAX_BOOK_ASSET_BYTES = 200 * 1024 * 1024
MAX_ASSET_COUNT = 1000
ASSET_CONTENT_TYPE = "image/webp"
ASSET_CACHE_CONTROL = "3600"

NO_TEXT_LAYER_CODE = "no_text_layer"
SCANNED_PDF_ERROR_LOG = (
    "This PDF has no selectable text (it looks scanned). Scanned PDFs aren't supported yet."
)
# OCR ran on the textless pages but recovered nothing (see extract.py, OCR section).
OCR_ATTEMPTED_CODES = frozenset({"ocr_no_text", "ocr_failed", "ocr_low_confidence", "ocr_used"})
SCANNED_OCR_FAILED_ERROR_LOG = (
    "This PDF has no selectable text (it looks scanned) and no text could be recognised in it. "
    "Try a clearer scan or a PDF with selectable text."
)
TEXT_BLOCK_TYPES = frozenset({"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "caption"})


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


def _warning_codes(manifest: dict[str, Any]) -> set[str]:
    warnings = (manifest.get("meta") or {}).get("warnings") or []
    return {w.split(":", 1)[0].strip() for w in warnings if isinstance(w, str)}


def is_scanned_without_text(manifest: dict[str, Any]) -> bool:
    """True when the parser flagged a missing text layer and found no text at all
    (neither in the text layer nor through OCR)."""
    if NO_TEXT_LAYER_CODE not in _warning_codes(manifest):
        return False
    return not any(
        b.get("type") in TEXT_BLOCK_TYPES and str(b.get("content") or "").strip()
        for b in manifest.get("blocks") or []
    )


def scanned_error_log(manifest: dict[str, Any]) -> str:
    """User-facing reason for a rejected scanned PDF: was OCR tried or not?"""
    if _warning_codes(manifest) & OCR_ATTEMPTED_CODES:
        return SCANNED_OCR_FAILED_ERROR_LOG
    return SCANNED_PDF_ERROR_LOG


def collect_assets(manifest: dict[str, Any], assets_dir: str) -> dict[str, bytes]:
    """
    Read every asset referenced by the manifest's image blocks from ``assets_dir``.

    Fails closed: every image src must be a safe "assets/<name>.webp" path, each
    file must be a regular file (no symlinks) within the size caps and start with
    the WebP signature. Returns ``{name: bytes}``; files that are present but
    not referenced are ignored (never uploaded).
    """
    names: list[str] = []
    for block in manifest.get("blocks") or []:
        if block.get("type") != "image":
            continue
        try:
            name = asset_name_from_src(block.get("src"))
        except ValidationError as exc:
            raise SyncError("manifest references an invalid asset") from exc
        if name not in names:
            names.append(name)
    if len(names) > MAX_ASSET_COUNT:
        raise SyncError("too many assets")

    assets: dict[str, bytes] = {}
    total = 0
    for name in names:
        path = os.path.join(assets_dir, name)
        try:
            info = os.lstat(path)
        except OSError as exc:
            raise SyncError("referenced asset file is missing") from exc
        if not stat.S_ISREG(info.st_mode):
            raise SyncError("referenced asset is not a regular file")
        if info.st_size > MAX_ASSET_BYTES:
            raise SyncError("asset exceeds size limit")
        total += info.st_size
        if total > MAX_BOOK_ASSET_BYTES:
            raise SyncError("assets exceed the per-book size limit")
        with open(path, "rb") as fh:
            data = fh.read(MAX_ASSET_BYTES + 1)
        if len(data) > MAX_ASSET_BYTES:
            raise SyncError("asset exceeds size limit")
        if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
            raise SyncError("asset is not a WebP image")
        assets[name] = data
    return assets


def public_asset_url(base_url: str, owner_id: str, book_id: str, name: str) -> str:
    path = asset_object_path(owner_id, book_id, name)
    return f"{base_url}/storage/v1/object/public/{ASSETS_BUCKET}/{quote(path, safe='/')}"


def rewrite_image_srcs(manifest: dict[str, Any], base_url: str, owner_id: str, book_id: str) -> dict[str, Any]:
    """Return a copy of the manifest whose image srcs are absolute public URLs."""
    out = dict(manifest)
    blocks = []
    for block in manifest.get("blocks") or []:
        if block.get("type") == "image":
            try:
                name = asset_name_from_src(block.get("src"))
            except ValidationError as exc:
                raise SyncError("manifest references an invalid asset") from exc
            block = {**block, "src": public_asset_url(base_url, owner_id, book_id, name)}
        blocks.append(block)
    out["blocks"] = blocks
    return out


def fetch_owner_id(client: httpx.Client, base_url: str, key: str, book_id: str) -> str:
    """Owner of the book, read with the service role (never from client input)."""
    response = client.get(
        f"{base_url}/rest/v1/books",
        headers={"apikey": key, "Authorization": f"Bearer {key}"},
        params={"id": f"eq.{book_id}", "select": "owner_id"},
    )
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise SyncError("book row not found")
    try:
        return validate_owner_id(rows[0].get("owner_id"))
    except ValidationError as exc:
        raise SyncError("book owner is invalid") from exc


def upload_assets(
    client: httpx.Client, base_url: str, key: str, owner_id: str, book_id: str, assets: dict[str, bytes]
) -> None:
    for name, data in assets.items():
        path = asset_object_path(owner_id, book_id, name)
        response = client.post(
            f"{base_url}/storage/v1/object/{ASSETS_BUCKET}/{quote(path, safe='/')}",
            headers={
                "apikey": key,
                "Authorization": f"Bearer {key}",
                "Content-Type": ASSET_CONTENT_TYPE,
                "cache-control": ASSET_CACHE_CONTROL,
                # Re-parsing a book overwrites its previous files.
                "x-upsert": "true",
            },
            content=data,
        )
        response.raise_for_status()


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


def sync_manifest(book_id: str, manifest_path: str) -> str:
    """Store the manifest (and its assets). Returns "completed" or "rejected_scanned"."""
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

            # 0. Scanned PDF without any text: tell the user instead of storing an empty book.
            if is_scanned_without_text(manifest_data):
                _patch_status(client, base_url, key, book_id,
                              {"status": "failed", "error_log": scanned_error_log(manifest_data)})
                return "rejected_scanned"

            # 0b. Upload image assets, then point the manifest at their public URLs.
            assets_dir = os.path.join(os.path.dirname(os.path.abspath(manifest_path)), "assets")
            assets = collect_assets(manifest_data, assets_dir)
            if assets:
                owner_id = fetch_owner_id(client, base_url, key, book_id)
                upload_assets(client, base_url, key, owner_id, book_id, assets)
                manifest_data = rewrite_image_srcs(manifest_data, base_url, owner_id, book_id)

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
            return "completed"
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
        outcome = action()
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
    if outcome == "rejected_scanned":
        print("Book marked as failed: the PDF has no text layer (scanned).")
        return 0
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
