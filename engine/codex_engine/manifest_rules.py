"""
The manifest rules of docs/phase-2/CONTRACTS.md section 2, in Python.

``problems(manifest)`` mirrors the SQL function ``public.codex_manifest_problem()``
(supabase/migrations/20261216000000_manifest_versions.sql), which ``save_manifest``,
``restore_version`` and ``record_parse_version`` run. Its first entry is what the SQL
function returns for the same manifest, with the same wording, so the parser can
refuse a book before uploading anything (docs/phase-3/CONTRACTS.md section 1).

``normalize(manifest)`` rewrites parser output so that it passes those rules
(phase-3 contracts section 1):

- block ids: a missing, invalid or repeated id gets a fresh one;
- links whose URL breaks the link rule become their plain text;
- text blocks over 20 000 chars are split into consecutive blocks of the same type,
  at a paragraph break, else a sentence end, else whitespace, else hard. Only the
  first part keeps the original id. A cut never lands inside a ``*`` marker run or a
  link, and an emphasis span that has to be cut is closed and reopened, so the
  reader never sees a broken ``**``;
- ``alt`` over 500 chars is shortened; a non-boolean ``properties.hidden`` is dropped.

What normalize cannot fix is left for ``problems`` to report: the size limits
(20 000 blocks, 5 MB; the parse then fails with ``too_large``), image srcs outside
``assets/``, invalid widgets and blocks that are not objects.

Rules (SQL order; the message is the SQL text):

====================  ===========================================================
manifest              "The manifest must be a JSON object."
size                  "The manifest is larger than 5 MB."   (serialized as jsonb text)
blocks type           "blocks must be an array."
blocks count          "The manifest has more than 20000 blocks."
per block (first problem of the first offending block, 1-based "Block <n>: ..."):
  object              "must be an object."
  id                  "id is missing or invalid (1-64 chars of A-Z a-z 0-9 _ -)."
  content             "content is longer than 20000 characters."
  src                 "image src must be assets/<id>.<webp|png|jpg|jpeg>."
  alt                 "alt text is longer than 500 characters."
  hidden              "properties.hidden must be true or false."
  widget              "only YouTube widgets are supported (...)."
  links               "links must use https:, http: or mailto: (...)."
duplicates            'Block id "<id>" is used more than once.'
schema                "The manifest does not match the Codex schema."  (Pydantic model
                      here; pg_jsonschema with the tightened schema in SQL)
====================  ===========================================================

Unlike the SQL function, ``problems`` lists every problem it finds (one per
offending block, every duplicated id) instead of stopping at the first.
"""
from __future__ import annotations

import copy
import json
import math
import re
import uuid
from typing import Any, Callable, Optional

# Limits and patterns: keep in sync with codex_manifest_problem() and
# supabase/scripts/sql_manifest_schema.py.
MAX_BYTES = 5 * 1024 * 1024
MAX_BLOCKS = 20000
MAX_CONTENT_CHARS = 20000
MAX_ALT_CHARS = 500
MAX_WIDGET_TITLE_CHARS = 200
MAX_LINK_URL_CHARS = 2000

BLOCK_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
IMAGE_SRC_RE = re.compile(r"assets/[A-Za-z0-9_-]{1,64}\.(webp|png|jpg|jpeg)")
VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")
# SQL: '\[[^]]*\]\(([^)]*)\)' (POSIX ARE; "[^]]" is "anything but ]").
LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)]*)\)")
# SQL: m.g[1] ~ '[[:space:]<>"]'. Python's \s also covers Unicode spaces, so this
# is at least as strict as the SQL class.
LINK_URL_FORBIDDEN_RE = re.compile(r'[\s<>"]')
# SQL: m.g[1] !~* '^(https?|mailto):.'  (case-insensitive; "." matches any char).
LINK_URL_SCHEME_RE = re.compile(r"(https?|mailto):.", re.IGNORECASE | re.DOTALL)
WIDGET_KEYS = frozenset({"kind", "video_id", "title", "hidden"})

MSG_NOT_OBJECT = "The manifest must be a JSON object."
MSG_TOO_BIG = "The manifest is larger than 5 MB."
MSG_BLOCKS_NOT_ARRAY = "blocks must be an array."
MSG_TOO_MANY_BLOCKS = f"The manifest has more than {MAX_BLOCKS} blocks."
MSG_BLOCK_NOT_OBJECT = "must be an object."
MSG_BAD_ID = "id is missing or invalid (1-64 chars of A-Z a-z 0-9 _ -)."
MSG_LONG_CONTENT = f"content is longer than {MAX_CONTENT_CHARS} characters."
MSG_BAD_SRC = "image src must be assets/<id>.<webp|png|jpg|jpeg>."
MSG_LONG_ALT = "alt text is longer than 500 characters."
MSG_BAD_HIDDEN = "properties.hidden must be true or false."
MSG_BAD_WIDGET = ("only YouTube widgets are supported (kind \"youtube\", an 11-character video_id, "
                  "optional title up to 200 characters, empty content).")
MSG_BAD_LINK = ("links must use https:, http: or mailto: (at most 2000 characters, "
                "no spaces or <>\" characters).")
MSG_SCHEMA = "The manifest does not match the Codex schema."

# The two problems normalize() cannot fix: the book is too large for one manifest.
SIZE_PROBLEMS = frozenset({MSG_TOO_BIG, MSG_TOO_MANY_BLOCKS})

TOO_LARGE_CODE = "too_large"


# --------------------------------------------------------------------------- checks


def serialized_size(manifest: Any) -> int:
    """Bytes of the manifest as Postgres prints jsonb (``octet_length(m::text)``).

    jsonb text uses ", " and ": " separators and raw UTF-8. Key order differs
    (jsonb sorts keys) but does not change the length. Number formatting can differ
    by a few chars in rare cases (e.g. ``1e-05``), so treat this as exact to within
    a tiny margin; the database check remains the backstop.
    """
    return len(json.dumps(manifest, ensure_ascii=False, separators=(", ", ": ")).encode("utf-8"))


def _is_str(value: Any) -> bool:
    return isinstance(value, str)


def _bad_link_url(url: str) -> bool:
    return (len(url) > MAX_LINK_URL_CHARS
            or LINK_URL_FORBIDDEN_RE.search(url) is not None
            or LINK_URL_SCHEME_RE.match(url) is None)


def has_bad_link(content: str) -> bool:
    """True when ``content`` has a ``[text](url)`` whose URL breaks the link rule."""
    if "](" not in content:
        return False
    return any(_bad_link_url(m.group(2)) for m in LINK_RE.finditer(content))


def _bad_widget(block: dict[str, Any]) -> bool:
    props = block.get("properties")
    if block.get("content") != "" or not isinstance(props, dict):
        return True
    if props.get("kind") != "youtube":
        return True
    video_id = props.get("video_id")
    if not _is_str(video_id) or not VIDEO_ID_RE.fullmatch(video_id):
        return True
    if "title" in props and (not _is_str(props["title"]) or len(props["title"]) > MAX_WIDGET_TITLE_CHARS):
        return True
    return any(k not in WIDGET_KEYS for k in props)


def block_problem(block: Any) -> Optional[str]:
    """The first rule ``block`` breaks (the text after "Block <n>: "), else None."""
    if not isinstance(block, dict):
        return MSG_BLOCK_NOT_OBJECT
    block_id = block.get("id")
    if not _is_str(block_id) or not BLOCK_ID_RE.fullmatch(block_id):
        return MSG_BAD_ID
    content = block.get("content")
    if _is_str(content) and len(content) > MAX_CONTENT_CHARS:
        return MSG_LONG_CONTENT
    if "src" in block and block["src"] is not None:
        src = block["src"]
        if not _is_str(src) or not IMAGE_SRC_RE.fullmatch(src):
            return MSG_BAD_SRC
    alt = block.get("alt")
    if _is_str(alt) and len(alt) > MAX_ALT_CHARS:
        return MSG_LONG_ALT
    props = block.get("properties")
    if isinstance(props, dict) and "hidden" in props and not isinstance(props["hidden"], bool):
        return MSG_BAD_HIDDEN
    if block.get("type") == "widget" and _bad_widget(block):
        return MSG_BAD_WIDGET
    if _is_str(content) and has_bad_link(content):
        return MSG_BAD_LINK
    return None


def _schema_ok(manifest: dict[str, Any]) -> bool:
    # The SQL side validates against the JSON Schema generated from these models
    # (plus the rules checked above), so the model is the closest Python equivalent.
    from pydantic import ValidationError

    from .models import CodexManifest

    try:
        CodexManifest.model_validate_json(json.dumps(manifest), strict=True)
    except (ValidationError, TypeError, ValueError):
        return False
    return True


def problems(manifest: Any, *, check_schema: bool = True) -> list[str]:
    """Every section 2 problem of ``manifest``, in the order the SQL function checks.

    ``problems(m)[0]`` (when any) is what ``codex_manifest_problem(m)`` returns.
    Size problems come first and stop the check like in SQL, except that a too-large
    manifest still gets its per-block checks when it is a well-formed object (so a
    caller can tell "too large" from "too large and broken").
    """
    if not isinstance(manifest, dict):
        return [MSG_NOT_OBJECT]
    found: list[str] = []
    if serialized_size(manifest) > MAX_BYTES:
        found.append(MSG_TOO_BIG)
    blocks = manifest.get("blocks")
    if blocks is not None:
        if not isinstance(blocks, list):
            return [*found, MSG_BLOCKS_NOT_ARRAY]
        if len(blocks) > MAX_BLOCKS:
            found.append(MSG_TOO_MANY_BLOCKS)
        for n, block in enumerate(blocks, start=1):
            problem = block_problem(block)
            if problem is not None:
                found.append(f"Block {n}: {problem}")
        seen: set[str] = set()
        reported: set[str] = set()
        for block in blocks:
            block_id = block.get("id") if isinstance(block, dict) else None
            if not _is_str(block_id):
                continue
            if block_id in seen and block_id not in reported:
                found.append(f'Block id "{block_id}" is used more than once.')
                reported.add(block_id)
            seen.add(block_id)
    if check_schema and not found and not _schema_ok(manifest):
        found.append(MSG_SCHEMA)
    return found


def first_problem(manifest: Any) -> Optional[str]:
    """What ``codex_manifest_problem()`` would return: the first problem, or None."""
    found = problems(manifest)
    return found[0] if found else None


def size_problems(found: list[str]) -> list[str]:
    return [p for p in found if p in SIZE_PROBLEMS]


def too_large_message(manifest: dict[str, Any]) -> str:
    """The user-facing error_log of a book over the limits (phase-3 contracts section 1)."""
    blocks = manifest.get("blocks") if isinstance(manifest, dict) else None
    count = len(blocks) if isinstance(blocks, list) else 0
    mb = serialized_size(manifest) / (1024 * 1024)
    # Round up so a manifest just over 5 MB never reads "5.0 MB".
    size = f"{math.ceil(mb * 10) / 10:.1f}"
    blocks_text = f"{count:,}".replace(",", " ")  # "23 456", like "20 000" in the limits
    return (f"This PDF is too large for one book ({blocks_text} blocks / {size} MB; "
            "the limits are 20 000 blocks and 5 MB). Split it into smaller PDFs.")


# --------------------------------------------------------------------------- links


def strip_unsafe_links(content: str) -> str:
    """Replace every ``[text](url)`` whose URL breaks the link rule by ``text``.

    Unwrapping can expose a new ``[..](..)`` (e.g. nested brackets), so this repeats
    until nothing unsafe is left; as a last resort the "](" sequences are broken up.
    """
    def unwrap(m: re.Match[str]) -> str:
        return m.group(1) if _bad_link_url(m.group(2)) else m.group(0)

    for _ in range(8):
        if not has_bad_link(content):
            return content
        content = LINK_RE.sub(unwrap, content)
    while has_bad_link(content):
        content = content.replace("](", "] (")
    return content


# --------------------------------------------------------------------------- splitting

# The reader's inline markup (packages/codex-ui/src/text/inlineMarkdown.ts): emphasis
# is matched in this order, each pattern on what the earlier ones left, and never
# across a line break. Links are matched by the reader's and by the SQL pattern.
_EMPHASIS_RES = tuple((m, re.compile(rf"{re.escape(m)}(.+?){re.escape(m)}")) for m in ("***", "**", "*"))
_READER_LINK_RE = re.compile(r"\[([^\[\]]+)\]\(([^()\s]+)\)")

_PARAGRAPH_RE = re.compile(r"\n[ \t\r\f\v]*\n\s*")
_SENTENCE_RE = re.compile(r"(?<=[.!?…])[\"'’”»)\]*_]*(\s+)")
_SPACE_RE = re.compile(r"\s+")

# Room for closing / reopening emphasis markers around a cut inside a span.
_MARKER_SLACK = len("***") + len("**") + len("*")


def _emphasis_spans(text: str) -> list[tuple[int, int, str]]:
    """(start, end, marker) of every emphasis span the reader would render."""
    spans: list[tuple[int, int, str]] = []
    masked = text
    for marker, regex in _EMPHASIS_RES:
        marker_len = len(marker)
        found = [(m.start(), m.end()) for m in regex.finditer(masked)]
        if not found:
            continue
        # Later patterns see the rendered tags, not these markers.
        chars = list(masked)
        for start, end in found:
            spans.append((start, end, marker))
            chars[start:start + marker_len] = "\x00" * marker_len
            chars[end - marker_len:end] = "\x00" * marker_len
        masked = "".join(chars)
    return spans


def _link_spans(text: str) -> list[tuple[int, int]]:
    if "](" not in text:
        return []
    return ([(m.start(), m.end()) for m in LINK_RE.finditer(text)]
            + [(m.start(), m.end()) for m in _READER_LINK_RE.finditer(text)])


class _Cuts:
    """Which positions of ``text`` may become a block boundary."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.emphasis = sorted(_emphasis_spans(text))
        self.links = _link_spans(text)

    def _in_star_run(self, p: int) -> bool:
        return 0 < p < len(self.text) and self.text[p - 1] == "*" and self.text[p] == "*"

    def in_link(self, p: int) -> bool:
        return any(s < p < e for s, e in self.links)

    def open_markers(self, p: int) -> list[str]:
        """Markers of the emphasis spans that contain position ``p``, outermost first."""
        return [m for s, e, m in self.emphasis if s < p < e]

    def clean(self, p: int) -> bool:
        return not self._in_star_run(p) and not self.in_link(p) and not self.open_markers(p)

    def splittable(self, p: int) -> bool:
        """A cut that is acceptable if the emphasis around it is closed and reopened."""
        return not self._in_star_run(p) and not self.in_link(p)


def _find_cut(text: str, cuts: _Cuts, limit: int, ok: Callable[[int], bool]) -> Optional[tuple[int, int]]:
    """(end of the first part, start of the rest) of the best boundary within ``limit``."""
    for regex in (_PARAGRAPH_RE, _SENTENCE_RE, _SPACE_RE):
        # The latest acceptable boundary wins: scan the matches from the end.
        # Look a little past the limit: a separator may start at it and end after it.
        for m in reversed(list(regex.finditer(text, 0, limit + 256))):
            # Sentence ends cut at the whitespace after the punctuation.
            start, end = (m.start(1), m.end(1)) if regex is _SENTENCE_RE else (m.start(), m.end())
            if start <= limit and text[:start].strip() and ok(start) and ok(end):
                return start, end
    for p in range(limit, 0, -1):  # hard cut
        if ok(p):
            return p, p
    return None


def split_content(content: str, limit: int = MAX_CONTENT_CHARS) -> list[str]:
    """Split ``content`` into parts of at most ``limit`` chars (see module docstring)."""
    if len(content) <= limit:
        return [content]
    parts: list[str] = []
    rest = content
    while len(rest) > limit:
        cuts = _Cuts(rest)
        cut = _find_cut(rest, cuts, limit, cuts.clean)
        if cut is not None:
            start, end = cut
            part, rest = rest[:start].rstrip(), rest[end:].lstrip()
        else:
            # The whole window sits inside one emphasis span (or one huge link label):
            # cut inside it and close / reopen the open markers around the cut.
            window = limit - _MARKER_SLACK
            cut = _find_cut(rest, cuts, window, cuts.splittable)
            start, end = cut if cut is not None else (window, window)
            markers = cuts.open_markers(start)
            part = rest[:start].rstrip() + "".join(reversed(markers))
            rest = "".join(markers) + rest[end:].lstrip()
        if part:
            parts.append(part)
    if rest.strip() or not parts:
        parts.append(rest)
    return parts


# --------------------------------------------------------------------------- normalize

_UNSPLITTABLE_TYPES = frozenset({"image", "widget"})


def _fresh_id(used: set[str]) -> str:
    while True:
        candidate = str(uuid.uuid4())
        if candidate not in used:
            used.add(candidate)
            return candidate


def normalize(manifest: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``manifest`` that passes ``problems`` except for the size limits.

    See the module docstring for what is changed. The input is not modified.
    Non-object blocks, image srcs and widgets are left as they are.
    """
    if not isinstance(manifest, dict):
        return manifest
    out = copy.deepcopy(manifest)
    blocks = out.get("blocks")
    if not isinstance(blocks, list):
        return out

    # Ids that are valid somewhere in the manifest: fresh ids must not collide with them.
    used = {b["id"] for b in blocks
            if isinstance(b, dict) and _is_str(b.get("id")) and BLOCK_ID_RE.fullmatch(b["id"])}
    kept: set[str] = set()
    result: list[Any] = []
    for block in blocks:
        if not isinstance(block, dict):
            result.append(block)
            continue
        block_id = block.get("id")
        if not _is_str(block_id) or not BLOCK_ID_RE.fullmatch(block_id) or block_id in kept:
            block["id"] = _fresh_id(used)
        kept.add(block["id"])

        alt = block.get("alt")
        if _is_str(alt) and len(alt) > MAX_ALT_CHARS:
            block["alt"] = alt[:MAX_ALT_CHARS]
        props = block.get("properties")
        if isinstance(props, dict) and "hidden" in props and not isinstance(props["hidden"], bool):
            del props["hidden"]

        content = block.get("content")
        if not _is_str(content) or block.get("type") in _UNSPLITTABLE_TYPES:
            result.append(block)
            continue
        content = strip_unsafe_links(content)
        parts = split_content(content)
        block["content"] = parts[0]
        result.append(block)
        for part in parts[1:]:
            extra = copy.deepcopy(block)
            extra["content"] = part
            extra["id"] = _fresh_id(used)
            kept.add(extra["id"])
            result.append(extra)
    out["blocks"] = result
    return out
