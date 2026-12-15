"""
Input validation helpers for the PDF parser pipeline (GitHub Actions side).

Every value that reaches the parser workflow originates from a
`repository_dispatch` payload, i.e. it must be treated as untrusted even
though the `trigger-parser` edge function validates it first. These helpers
are deliberately strict and fail closed: anything that does not match the
exact shape produced by the admin app is rejected.

Keep the patterns in sync with:
  - admin/lib/services/book_repository.dart (storage path naming)
  - supabase/functions/trigger-parser/validation.ts
  - .github/workflows/parse.yml (shell-level pre-validation)
"""

from __future__ import annotations

import re

# Lowercase, hyphenated, RFC 4122 layout. Supabase/Postgres and the Dart
# `uuid` package both emit lowercase UUIDs.
UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
UUID_RE = re.compile(rf"\A{UUID_PATTERN}\Z")

# "<owner uuid>/<sanitized-name>_<uuid>.pdf"
# The sanitized name is produced by the admin app: [a-z0-9] runs joined by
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
