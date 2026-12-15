"""
Download a source PDF from the private `raw_pdfs` bucket for the parser job.

Usage:
    python scripts/download_pdf.py <book_id> <storage_path> <dest_path>

Environment:
    NEXT_PUBLIC_SUPABASE_URL   Supabase project URL
    SUPABASE_SERVICE_ROLE_KEY  service-role key (never logged)

Before downloading, the script re-checks (with service-role access) that the
`books` row exists, that its owner matches the first segment of the storage
path, and that `original_pdf_url` points at exactly that object. This is
defence in depth: the `trigger-parser` edge function performs the same checks
with the caller's credentials, but a `repository_dispatch` can also be sent by
anyone holding a GitHub token with access to this repository.

The script fails closed (non-zero exit) on any validation or network error and
prints only generic messages, because workflow logs of a public repository are
publicly readable.
"""

from __future__ import annotations

import os
import sys
from urllib.parse import quote, urlparse

import httpx

from pipeline_security import (
    ValidationError,
    storage_path_owner,
    validate_book_id,
    validate_storage_path,
)

BUCKET = "raw_pdfs"
MAX_PDF_BYTES = 100 * 1024 * 1024  # 100 MiB
PDF_MAGIC = b"%PDF-"
TIMEOUT = httpx.Timeout(30.0, read=120.0)


class PipelineError(RuntimeError):
    """Generic, log-safe failure."""


def validate_supabase_url(value: str | None) -> str:
    """Require an https URL (http only for local development hosts)."""
    if not value:
        raise PipelineError("Supabase URL is not configured")
    parsed = urlparse(value)
    local = parsed.hostname in {"localhost", "127.0.0.1", "host.docker.internal"}
    if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
        raise PipelineError("Supabase URL must use https")
    if not parsed.hostname or parsed.query or parsed.fragment:
        raise PipelineError("Supabase URL is malformed")
    return value.rstrip("/")


def expected_pdf_url_suffix(storage_path: str) -> str:
    return f"/{BUCKET}/{storage_path}"


def verify_book_matches(book: dict | None, storage_path: str) -> None:
    """Raise unless the books row belongs to the path owner and references it."""
    if not book:
        raise PipelineError("book not found")
    owner = storage_path_owner(storage_path)
    if str(book.get("owner_id", "")).lower() != owner:
        raise PipelineError("book owner does not match storage path")
    pdf_url = str(book.get("original_pdf_url") or "").split("?", 1)[0]
    if not pdf_url.endswith(expected_pdf_url_suffix(storage_path)):
        raise PipelineError("storage path does not belong to this book")


def _headers(key: str) -> dict[str, str]:
    return {"apikey": key, "Authorization": f"Bearer {key}"}


def fetch_book(client: httpx.Client, base_url: str, key: str, book_id: str) -> dict | None:
    response = client.get(
        f"{base_url}/rest/v1/books",
        headers=_headers(key),
        params={"id": f"eq.{book_id}", "select": "id,owner_id,original_pdf_url"},
    )
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list) or len(rows) != 1:
        return None
    return rows[0]


def download_object(
    client: httpx.Client, base_url: str, key: str, storage_path: str, dest_path: str
) -> int:
    object_url = f"{base_url}/storage/v1/object/{BUCKET}/{quote(storage_path, safe='/')}"
    written = 0
    with client.stream("GET", object_url, headers=_headers(key)) as response:
        response.raise_for_status()
        declared = response.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_PDF_BYTES:
            raise PipelineError("PDF exceeds size limit")
        with open(dest_path, "wb") as fh:
            first = True
            for chunk in response.iter_bytes():
                if first and chunk:
                    if not chunk.startswith(PDF_MAGIC):
                        raise PipelineError("downloaded object is not a PDF")
                    first = False
                written += len(chunk)
                if written > MAX_PDF_BYTES:
                    raise PipelineError("PDF exceeds size limit")
                fh.write(chunk)
    if written == 0:
        raise PipelineError("downloaded object is empty")
    return written


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print("Usage: python scripts/download_pdf.py <book_id> <storage_path> <dest_path>")
        return 2

    _, raw_book_id, raw_storage_path, dest_path = argv
    try:
        book_id = validate_book_id(raw_book_id)
        storage_path = validate_storage_path(raw_storage_path)
        base_url = validate_supabase_url(os.environ.get("NEXT_PUBLIC_SUPABASE_URL"))
        key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        if not key:
            raise PipelineError("service key is not configured")

        with httpx.Client(timeout=TIMEOUT, follow_redirects=False) as client:
            verify_book_matches(fetch_book(client, base_url, key, book_id), storage_path)
            size = download_object(client, base_url, key, storage_path, dest_path)
    except (ValidationError, PipelineError) as exc:
        _cleanup(dest_path)
        print(f"Error: {exc}")
        return 1
    except httpx.HTTPStatusError as exc:
        _cleanup(dest_path)
        # Status code only: response bodies may echo request details.
        print(f"Error: upstream request failed with HTTP {exc.response.status_code}")
        return 1
    except httpx.HTTPError:
        _cleanup(dest_path)
        print("Error: network failure while contacting Supabase")
        return 1

    print(f"Downloaded source PDF ({size} bytes).")
    return 0


def _cleanup(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(main(sys.argv))
