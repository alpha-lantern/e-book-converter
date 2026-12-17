"""
Syncs a locally generated Codex JSON manifest to the Supabase database as a new
`parse` manifest version, and reports pipeline progress.

Usage:
    python scripts/sync_manifest.py <book_id> <manifest_path>
    python scripts/sync_manifest.py --mark-failed <book_id>
    python scripts/sync_manifest.py --stage <book_id> <downloading|converting|saving>

Versions (supabase/migrations/20261216000000_manifest_versions.sql): every parse
becomes a new version N of the book. Image files go to the private
`book_images` bucket under "<owner_id>/<book_id>/pN/<name>.webp" (owner_id read
from the books row with the service role, never from client input). Image srcs
stay manifest-relative ("assets/<name>.webp"). Uploads happen first; then the
service-role RPC record_parse_version() atomically inserts the version, makes
it current, refreshes codex_manifests and marks the book completed. If another
writer took version N meanwhile (version_conflict), the images are uploaded
again under the next number and the commit is retried.

Book deleted during the parse: if the books row is gone before the upload,
nothing is uploaded; if record_parse_version reports not_found, the images this
run uploaded are removed again. Either way the script prints a notice and exits
0 (there is nothing left to save). If that removal fails it exits 1, and
supabase/scripts/sweep_orphaned_images.py can clean up later.

Manifest rules (docs/phase-3/CONTRACTS.md section 1): before anything is
uploaded the manifest goes through codex_engine.manifest_rules.normalize()
(long text blocks split, unsafe links made plain text, ids filled) and is then
checked with manifest_rules.problems(), the Python copy of the SQL
codex_manifest_problem() that record_parse_version also runs. A book that is
still over 20 000 blocks or 5 MB is marked failed with the `too_large` message
(exit code 0, like a scanned PDF: the input is unsupported). Any other problem
is a generic failure.

Cover (CONTRACTS section 4): when cover.webp, cover-192.png and cover-512.png
lie next to the manifest (written by `codex_engine.main parse`), they are
uploaded into the same pN/ folder as the images and record_parse_version gets
p_has_cover => true. A missing, invalid or failed cover only prints a warning:
the book is then stored without one (p_has_cover => false).

Progress: --stage writes a fixed, user-facing books.status_detail text (only
while the book is still processing). It is best effort and never fails the run.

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
    IMAGES_BUCKET,
    ValidationError,
    asset_name_from_src,
    asset_prefix_for_version,
    image_object_path,
    validate_asset_prefix,
    validate_book_id,
    validate_owner_id,
)

PARSER_VERSION = "0.1.0"
MAX_MANIFEST_BYTES = 50 * 1024 * 1024  # 50 MiB
GENERIC_FAILURE_LOG = "Parsing pipeline failed while saving the manifest."

# Asset limits. Per file matches the book_images bucket limit (10 MiB, see
# supabase/migrations/20261216000000_manifest_versions.sql).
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

# Parsed cover files (codex_engine/cover.py writes them next to the manifest) and
# their content types. Fixed names: nothing about them comes from the PDF.
COVER_CONTENT_TYPES = {
    "cover.webp": "image/webp",
    "cover-192.png": "image/png",
    "cover-512.png": "image/png",
}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# Version allocation retries (another parse or an editor save took the number).
MAX_VERSION_ATTEMPTS = 3

# books.status_detail texts. Fixed strings only: the workflow passes a stage key,
# never free text. OCR runs inside the conversion step, which has no secrets by
# design and so cannot report its own progress; the converting text covers it.
STAGE_TEXTS = {
    "downloading": "Downloading the PDF",
    "converting": "Converting the PDF (scanned pages are read with OCR, which takes longer)",
    "saving": "Saving the book",
}


class SyncError(RuntimeError):
    """Generic, log-safe failure."""


class VersionConflict(SyncError):
    """record_parse_version: the version number was taken meanwhile."""


class BookGone(SyncError):
    """The book was deleted while it was being parsed."""


def apply_manifest_rules(manifest: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """normalize() the manifest, then check it like codex_manifest_problem() does.

    Returns ``(normalized manifest, None)`` when it can be stored, or
    ``(normalized manifest, error_log)`` with the user-facing too_large text when
    the book is over the size limits. Raises SyncError for any other problem
    (the message names the rule and block number only, never content)."""
    from codex_engine import manifest_rules

    normalized = manifest_rules.normalize(manifest)
    found = manifest_rules.problems(normalized)
    if manifest_rules.size_problems(found):
        return normalized, manifest_rules.too_large_message(normalized)
    if found:
        raise SyncError(f"manifest breaks the manifest rules ({found[0]})")
    return normalized, None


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
        if not _is_webp(data):
            raise SyncError("asset is not a WebP image")
        assets[name] = data
    return assets


def _is_webp(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"


def collect_cover(manifest_dir: str, asset_names: Any = ()) -> dict[str, bytes]:
    """The parsed cover files next to the manifest, or {} when there is no usable cover.

    All three files must be regular files (no symlinks) within the per-file cap,
    with a WebP / PNG signature. Anything else prints a warning and gives {}: a
    cover never fails the parse."""
    if any(name in COVER_CONTENT_TYPES for name in asset_names):
        print("Warning: an image is named like a cover file; storing the book without a cover.")
        return {}
    cover: dict[str, bytes] = {}
    for name, content_type in COVER_CONTENT_TYPES.items():
        path = os.path.join(manifest_dir, name)
        try:
            info = os.lstat(path)
        except OSError:
            if cover:
                print("Warning: the cover is incomplete; storing the book without a cover.")
            return {}
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_ASSET_BYTES:
            print("Warning: a cover file is not usable; storing the book without a cover.")
            return {}
        with open(path, "rb") as fh:
            data = fh.read(MAX_ASSET_BYTES + 1)
        valid = _is_webp(data) if content_type == "image/webp" else data[:8] == PNG_SIGNATURE
        if len(data) > MAX_ASSET_BYTES or not valid:
            print("Warning: a cover file is not usable; storing the book without a cover.")
            return {}
        cover[name] = data
    return cover


def cover_object_path(owner_id: str, book_id: str, asset_prefix: str, name: str) -> str:
    """Object path of a cover file: "<owner>/<book>/<prefix>/<cover file>"."""
    if name not in COVER_CONTENT_TYPES:
        raise SyncError("unexpected cover file name")
    return (f"{validate_owner_id(owner_id)}/{validate_book_id(book_id)}/"
            f"{validate_asset_prefix(asset_prefix)}/{name}")


def fetch_owner_id(client: httpx.Client, base_url: str, key: str, book_id: str) -> str:
    """Owner of the book, read with the service role (never from client input)."""
    response = client.get(
        f"{base_url}/rest/v1/books",
        headers={"apikey": key, "Authorization": f"Bearer {key}"},
        params={"id": f"eq.{book_id}", "select": "owner_id"},
    )
    response.raise_for_status()
    rows = response.json()
    if rows == []:
        raise BookGone("book row not found")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise SyncError("book row not found")
    try:
        return validate_owner_id(rows[0].get("owner_id"))
    except ValidationError as exc:
        raise SyncError("book owner is invalid") from exc


def upload_assets(
    client: httpx.Client, base_url: str, key: str, owner_id: str, book_id: str,
    asset_prefix: str, assets: dict[str, bytes], uploaded: list[str] | None = None,
) -> None:
    """Upload to book_images/<owner>/<book>/<asset_prefix>/<name> (private bucket).

    Each object path is appended to ``uploaded`` once its upload succeeded."""
    for name, data in assets.items():
        path = image_object_path(owner_id, book_id, asset_prefix, name)
        _upload_object(client, base_url, key, path, data, ASSET_CONTENT_TYPE, uploaded)


def upload_cover(
    client: httpx.Client, base_url: str, key: str, owner_id: str, book_id: str,
    asset_prefix: str, cover: dict[str, bytes], uploaded: list[str] | None = None,
) -> bool:
    """Upload the cover files next to the version's images. Best effort: returns
    False (after a warning) instead of raising when an upload fails."""
    try:
        for name, data in cover.items():
            path = cover_object_path(owner_id, book_id, asset_prefix, name)
            _upload_object(client, base_url, key, path, data, COVER_CONTENT_TYPES[name], uploaded)
    except httpx.HTTPStatusError as exc:
        print(f"Warning: cover upload failed with HTTP {exc.response.status_code}; "
              "storing the book without a cover.")
        return False
    except httpx.HTTPError:
        print("Warning: cover upload failed; storing the book without a cover.")
        return False
    return True


def _upload_object(
    client: httpx.Client, base_url: str, key: str, path: str, data: bytes, content_type: str,
    uploaded: list[str] | None,
) -> None:
    response = client.post(
        f"{base_url}/storage/v1/object/{IMAGES_BUCKET}/{quote(path, safe='/')}",
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Content-Type": content_type,
            "cache-control": ASSET_CACHE_CONTROL,
            # A retried commit may re-upload into a prefix used by a failed attempt.
            "x-upsert": "true",
        },
        content=data,
    )
    response.raise_for_status()
    if uploaded is not None and path not in uploaded:
        uploaded.append(path)


# Storage API: DELETE /object/<bucket> takes at most 1 000 paths per call.
REMOVE_BATCH = 1000


def remove_objects(client: httpx.Client, base_url: str, key: str, paths: list[str]) -> None:
    """Delete these book_images objects (service role). Raises on any HTTP error."""
    for start in range(0, len(paths), REMOVE_BATCH):
        response = client.request(
            "DELETE",
            f"{base_url}/storage/v1/object/{IMAGES_BUCKET}",
            headers=_headers(key, "return=minimal"),
            json={"prefixes": paths[start:start + REMOVE_BATCH]},
        )
        response.raise_for_status()


def next_version(client: httpx.Client, base_url: str, key: str, book_id: str) -> int:
    """1 + the highest existing manifest version of the book (service role)."""
    response = client.get(
        f"{base_url}/rest/v1/manifest_versions",
        headers={"apikey": key, "Authorization": f"Bearer {key}"},
        params={"book_id": f"eq.{book_id}", "select": "version", "order": "version.desc", "limit": "1"},
    )
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list):
        raise SyncError("unexpected response while reading versions")
    if not rows:
        return 1
    current = rows[0].get("version") if isinstance(rows[0], dict) else None
    if not isinstance(current, int) or isinstance(current, bool) or current < 1:
        raise SyncError("unexpected response while reading versions")
    return current + 1


def record_parse_version(
    client: httpx.Client, base_url: str, key: str, book_id: str, version: int, manifest: dict[str, Any],
    has_cover: bool = False,
) -> None:
    """Atomic commit via the service-role RPC (version row, current_version,
    codex_manifests, status=completed; with ``has_cover`` also
    books.parsed_cover_prefix = 'pN'). Raises VersionConflict if N was taken."""
    response = client.post(
        f"{base_url}/rest/v1/rpc/record_parse_version",
        headers=_headers(key, "return=representation"),
        json={
            "p_book_id": book_id,
            "p_version": version,
            "p_manifest": manifest,
            "p_parser_version": PARSER_VERSION,
            "p_has_cover": bool(has_cover),
        },
    )
    if response.status_code == 400:
        try:
            message = response.json().get("message")
        except (ValueError, AttributeError):
            message = None
        if message == "version_conflict":
            raise VersionConflict("manifest version was taken")
        if message == "not_found":
            raise BookGone("book was deleted during the parse")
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
    """Store the manifest (and its assets).

    Returns "completed", "rejected_scanned", "too_large" or "book_deleted"."""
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
                              {"status": "failed", "error_log": scanned_error_log(manifest_data),
                               "status_detail": None})
                return "rejected_scanned"

            # 1. Section 2 rules, before anything is uploaded: normalize, then check.
            manifest_data, too_large_log = apply_manifest_rules(manifest_data)
            if too_large_log is not None:
                _patch_status(client, base_url, key, book_id,
                              {"status": "failed", "error_log": too_large_log, "status_detail": None})
                return "too_large"

            # 2. Progress text (best effort).
            report_stage_with(client, base_url, key, book_id, "saving")

            # 3. Upload images (and the cover) under p<N>, then commit version N atomically.
            manifest_dir = os.path.dirname(os.path.abspath(manifest_path))
            assets = collect_assets(manifest_data, os.path.join(manifest_dir, "assets"))
            cover = collect_cover(manifest_dir, assets.keys())
            uploaded: list[str] = []
            try:
                owner_id = fetch_owner_id(client, base_url, key, book_id) if assets or cover else None
                for _attempt in range(MAX_VERSION_ATTEMPTS):
                    version = next_version(client, base_url, key, book_id)
                    prefix = asset_prefix_for_version(version)
                    if assets and owner_id:
                        upload_assets(client, base_url, key, owner_id, book_id, prefix, assets, uploaded)
                    has_cover = bool(cover and owner_id) and upload_cover(
                        client, base_url, key, owner_id, book_id, prefix, cover, uploaded)
                    try:
                        record_parse_version(client, base_url, key, book_id, version, manifest_data,
                                             has_cover=has_cover)
                    except VersionConflict:
                        continue
                    return "completed"
            except BookGone:
                # The owner deleted the book meanwhile: take back what this run uploaded,
                # so no images are left without a book.
                try:
                    remove_objects(client, base_url, key, uploaded)
                except httpx.HTTPError as exc:
                    raise SyncError("book was deleted; could not remove the uploaded images") from exc
                return "book_deleted"
            raise SyncError("could not allocate a manifest version")
        except (SyncError, httpx.HTTPError):
            # Best effort: record a generic failure on the book, then re-raise.
            try:
                _patch_status(
                    client, base_url, key, book_id,
                    {"status": "failed", "error_log": GENERIC_FAILURE_LOG, "status_detail": None},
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
            {"status": "failed", "error_log": "Parsing pipeline failed.", "status_detail": None},
        )


def report_stage_with(client: httpx.Client, base_url: str, key: str, book_id: str, stage: str) -> bool:
    """Set books.status_detail to the fixed text of ``stage`` while the book is
    processing. Best effort: returns False instead of raising on HTTP errors."""
    text = STAGE_TEXTS[stage]
    try:
        response = client.patch(
            f"{base_url}/rest/v1/books",
            params={"id": f"eq.{book_id}", "status": "eq.processing"},
            headers=_headers(key, "return=minimal"),
            json={"status_detail": text},
        )
        response.raise_for_status()
    except httpx.HTTPError:
        return False
    return True


def report_stage(book_id: str, stage: str) -> bool:
    """CLI entry for --stage (see report_stage_with)."""
    from download_pdf import PipelineError, validate_supabase_url

    book_id = validate_book_id(book_id)
    if stage not in STAGE_TEXTS:
        raise SyncError("unknown stage")
    try:
        base_url = validate_supabase_url(os.environ.get("NEXT_PUBLIC_SUPABASE_URL"))
    except PipelineError as exc:
        raise SyncError(str(exc)) from exc
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not key:
        raise SyncError("service key is not configured")
    with httpx.Client(timeout=15.0, follow_redirects=False) as client:
        return report_stage_with(client, base_url, key, book_id, stage)


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "--stage":
        try:
            ok = report_stage(argv[2], argv[3])
        except (ValidationError, SyncError) as exc:
            print(f"Warning: progress not reported ({exc})")
            return 0
        if not ok:
            print("Warning: progress not reported (upstream request failed)")
        return 0
    if len(argv) == 3 and argv[1] == "--mark-failed":
        action = lambda: mark_failed(argv[2])  # noqa: E731
    elif len(argv) == 3:
        action = lambda: sync_manifest(argv[1], argv[2])  # noqa: E731
    else:
        print("Usage: python scripts/sync_manifest.py <book_id> <manifest_path>")
        print("       python scripts/sync_manifest.py --mark-failed <book_id>")
        print("       python scripts/sync_manifest.py --stage <book_id> <downloading|converting|saving>")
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
    if outcome == "too_large":
        print("Book marked as failed (too_large): the manifest is over the block or size limit.")
        return 0
    if outcome == "book_deleted":
        print("The book was deleted during the parse; nothing was saved.")
        return 0
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
