"""
Input validation helpers for the PDF parser pipeline (GitHub Actions side).

Every value that reaches the parser workflow originates from a
`repository_dispatch` payload, i.e. it must be treated as untrusted even
though the `trigger-parser` edge function validates it first. These helpers
are deliberately strict and fail closed: anything that does not match the
exact shape produced by the editor is rejected.

Keep the patterns in sync with:
  - editor/src/data/uploadRules.ts (storage path naming, sanitizeName)
  - supabase/functions/trigger-parser/validation.ts
  - .github/workflows/parse.yml (shell-level pre-validation)
"""

from __future__ import annotations

import re

# Lowercase, hyphenated, RFC 4122 layout. Supabase/Postgres and the browser's
# crypto.randomUUID() both emit lowercase UUIDs.
UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
UUID_RE = re.compile(rf"\A{UUID_PATTERN}\Z")

# "<owner uuid>/<sanitized-name>_<uuid>.pdf"
# The sanitized name is produced by the editor (sanitizeName): [a-z0-9] runs joined by
# single hyphens, no leading/trailing hyphen (falls back to "ebook").
# The extension keeps the original file's casing, so accept any casing of
# ".pdf" (the file picker only allows PDFs).
SANITIZED_NAME_PATTERN = r"[a-z0-9]+(?:-[a-z0-9]+)*"
STORAGE_PATH_RE = re.compile(
    rf"\A(?P<owner>{UUID_PATTERN})/{SANITIZED_NAME_PATTERN}_{UUID_PATTERN}\.[pP][dD][fF]\Z"
)

# Hard upper bound so a pathological name cannot be used for abuse.
MAX_STORAGE_PATH_LENGTH = 512


class ValidationError(ValueError):
    """Raised when an untrusted pipeline input fails validation."""


def validate_book_id(value: object) -> str:
    """Return `value` if it is a strict lowercase UUID string, else raise."""
    if not isinstance(value, str) or not UUID_RE.match(value):
        raise ValidationError("book_id must be a lowercase UUID")
    return value


def validate_storage_path(value: object) -> str:
    """
    Return `value` if it is a well-formed raw_pdfs object path, else raise.

    The strict pattern already excludes "..", absolute paths, backslashes,
    query strings, whitespace and shell metacharacters; the explicit checks
    below are defence in depth in case the pattern is ever loosened.
    """
    if not isinstance(value, str) or not value:
        raise ValidationError("storage_path must be a non-empty string")
    if len(value) > MAX_STORAGE_PATH_LENGTH:
        raise ValidationError("storage_path is too long")
    if ".." in value or value.startswith("/") or "\\" in value:
        raise ValidationError("storage_path contains forbidden sequences")
    if not STORAGE_PATH_RE.match(value):
        raise ValidationError("storage_path does not match the expected pattern")
    return value


def storage_path_owner(value: str) -> str:
    """Return the owner UUID (first path segment) of a validated storage path."""
    match = STORAGE_PATH_RE.match(validate_storage_path(value))
    assert match is not None  # guaranteed by validate_storage_path
    return match.group("owner")


# --------------------------------------------------------------------------- book assets

# Asset files produced by the parser ("<image id>.webp"). Must stay in sync with
# engine/codex_engine/pipeline/assemble.py (IMAGE_ID_RE + ".webp"). The pattern
# excludes "/", "\\", "..", leading dots/hyphens, whitespace and any other
# extension, so a name can never escape the book's assets/ folder.
ASSET_NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.webp\Z")
ASSET_SRC_PREFIX = "assets/"
ASSETS_BUCKET = "book_assets"  # Phase 1 public bucket (backfill source; Phase 3 publishing)


def validate_owner_id(value: object) -> str:
    """Return `value` if it is a strict lowercase UUID string, else raise."""
    if not isinstance(value, str) or not UUID_RE.match(value):
        raise ValidationError("owner_id must be a lowercase UUID")
    return value


def validate_asset_name(value: object) -> str:
    """Return `value` if it is a safe asset file name ("<id>.webp"), else raise."""
    if not isinstance(value, str) or not ASSET_NAME_RE.match(value):
        raise ValidationError("asset name does not match the expected pattern")
    return value


def asset_name_from_src(src: object) -> str:
    """Return the file name of a manifest-relative "assets/<name>" src, else raise."""
    if not isinstance(src, str) or not src.startswith(ASSET_SRC_PREFIX):
        raise ValidationError("image src is not a manifest-relative asset path")
    return validate_asset_name(src[len(ASSET_SRC_PREFIX):])


def asset_object_path(owner_id: str, book_id: str, name: str) -> str:
    """Object path inside the book_assets bucket: "<owner>/<book>/assets/<name>"."""
    return (f"{validate_owner_id(owner_id)}/{validate_book_id(book_id)}/"
            f"{ASSET_SRC_PREFIX}{validate_asset_name(name)}")


# --------------------------------------------------------------------------- private book images
# Phase 2: parse output images live in the private `book_images` bucket under
# "<owner>/<book>/<asset_prefix>/<name>", where asset_prefix is "p<version>"
# (supabase/migrations/20261216000000_manifest_versions.sql). Manifests keep
# the relative "assets/<name>" src; the editor resolves it with signed URLs.
IMAGES_BUCKET = "book_images"
ASSET_PREFIX_RE = re.compile(r"\Ap[1-9][0-9]{0,8}\Z")


def asset_prefix_for_version(version: object) -> str:
    """"p<version>" for a positive manifest version number, else raise."""
    if not isinstance(version, int) or isinstance(version, bool) or not 0 < version < 10**9:
        raise ValidationError("manifest version must be a positive integer")
    return f"p{version}"


def validate_asset_prefix(value: object) -> str:
    if not isinstance(value, str) or not ASSET_PREFIX_RE.match(value):
        raise ValidationError("asset prefix does not match the expected pattern")
    return value


def image_object_path(owner_id: str, book_id: str, asset_prefix: str, name: str) -> str:
    """Object path inside the book_images bucket: "<owner>/<book>/<prefix>/<name>"."""
    return (f"{validate_owner_id(owner_id)}/{validate_book_id(book_id)}/"
            f"{validate_asset_prefix(asset_prefix)}/{validate_asset_name(name)}")
