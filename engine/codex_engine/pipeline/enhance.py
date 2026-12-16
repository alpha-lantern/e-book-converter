"""
Optional AI enhancer stage: list[ir.StructBlock] -> list[ir.StructBlock].

Sits between ``structure`` and ``assemble``. It asks a model to fix STRUCTURAL mistakes in the
rule-based output (lines that should be one paragraph, headings that are not headings, list
items, running heads), using a closed set of operations on existing blocks. The model never
returns text, so it cannot rewrite, add or translate content.

OFF BY DEFAULT. Nothing in this module runs, and no data leaves the machine, unless a caller
passes an :class:`Enhancer` to ``pipeline.run``. See docs/ai_enhancer.md for the privacy notes.

Entry points
------------
* :func:`enhance_blocks` - the stage function (pure, never raises for model or API problems).
* :class:`Enhancer` - a client + options bundle that ``pipeline.run(..., enhancer=...)`` calls.
* :class:`AnthropicEnhancerClient` - real client (lazy ``anthropic`` import; needs
  ANTHROPIC_API_KEY).
* :class:`GeminiEnhancerClient` - real client (lazy ``google-genai`` import; needs
  GEMINI_API_KEY or GOOGLE_API_KEY). Free-tier data may be used by Google: see
  docs/ai_enhancer.md and CODEX_GEMINI_TIER.
* :class:`SimulatedEnhancerClient` - deterministic, no network.
* :func:`build_enhancer` - "none" / "simulated" / "anthropic" / "gemini" -> Enhancer or None.

Operations (closed set; block indexes are the ``i`` values in the request = document order)
------------------------------------------------------------------------------------------
``merge(a, b)``         b == a + 1; both text blocks of compatible kinds (see _MERGEABLE).
                        Texts are joined by :func:`join_texts` (single space, or the
                        line-break-hyphen rule). The merged block keeps a's kind, level,
                        list info, bbox, page and font size.
``set_kind(i, kind, level)``  kind in heading/paragraph/list_item/caption; level 1..6 for
                        headings and null otherwise.
``set_list(i, ordered, list_id, depth)``  the block must be a list item (after set_kind).
``drop_furniture(i)``   the block is a running header, footer or page number.

Guards: per-op validation, per-chunk text-fidelity check, a cap on dropped words, chunk-core
ownership (edge de-duplication), per-document chunk and token caps, and fallback to the
rule-based blocks on any client error.
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Annotated, Any, Callable, Literal, Optional, Protocol, Sequence, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from ..scoring import normalize_text
from .ir import BlockKind, Document, ListInfo, StructBlock

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- prices
# USD per million tokens. ONE place to update. Source: the `claude-api` skill bundled with
# Claude Code (model table "cached: 2026-11-03"; Haiku 5.5 two-tier pricing and cache
# multipliers from its models.md / model-migration.md; cache reads/writes from prompt-caching.md:
# 5-minute cache writes cost 1.25x input; reads 0.1x, except 0.05x on Opus 5.5 / Sonnet 5.5).
# Re-check https://platform.claude.com/docs/en/about-claude/pricing before budgeting on these.
# A model missing from this table gets a token-only report (cost None); never guess a price.
PRICES_PER_MTOK: dict[str, dict[str, float]] = {
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
}
# Haiku 5.5 bills prompts above 100K tokens at a second rate card (5x the rates above).
LONG_PROMPT_PRICES_PER_MTOK: dict[str, tuple[int, dict[str, float]]] = {
    "claude-haiku-5-5": (100_000, {"input": 0.50, "output": 2.50, "cache_write": 0.625,
                                   "cache_read": 0.05}),
}

# Google Gemini API, paid tier, Standard inference, text, USD per million tokens. Source:
# https://aistudio.google.com/docs/pricing (read 2026-12-16; ai.google.dev/gemini-api/docs/pricing
# redirects there). "cache_read" is the published context-caching price. There is no per-token
# cache-write charge for implicit caching, so these entries have no "cache_write" key and the
# Gemini client never reports cache-write tokens. On the FREE tier these models are "Free of
# charge": the client reports cost 0 with a note instead of using this table.
PRICES_PER_MTOK.update({
    "gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50, "cache_read": 0.03},
    "gemini-3.1-flash-lite": {"input": 0.25, "output": 1.50, "cache_read": 0.025},
    "gemini-2.5-flash-lite": {"input": 0.10, "output": 0.40, "cache_read": 0.01},
})

# Cheapest current model in the skill's table that supports structured outputs; the skill
# describes Haiku 5.5 as the fast, low-cost model for "classification, routing, extraction".
DEFAULT_MODEL = "claude-haiku-5-5"


# --------------------------------------------------------------------------- operations

class _OpBase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MergeOp(_OpBase):
    op: Literal["merge"]
    a: int
    b: int


class SetKindOp(_OpBase):
    op: Literal["set_kind"]
    i: int
    kind: Literal["heading", "paragraph", "list_item", "caption"]
    level: Optional[int] = None

    @model_validator(mode="after")
    def _check_level(self) -> "SetKindOp":
        if self.kind == "heading":
            if self.level is None or not 1 <= self.level <= 6:
                raise ValueError("headings need level 1..6")
        elif self.level is not None:
            raise ValueError("level is only allowed for headings")
        return self


class SetListOp(_OpBase):
    op: Literal["set_list"]
    i: int
    ordered: bool
    list_id: int = Field(ge=0)
    depth: int = Field(ge=0, le=5)


class DropFurnitureOp(_OpBase):
    op: Literal["drop_furniture"]
    i: int


Op = Annotated[Union[MergeOp, SetKindOp, SetListOp, DropFurnitureOp], Field(discriminator="op")]
_OP_ADAPTER: TypeAdapter = TypeAdapter(Op)


def parse_op(raw: Any) -> Op:
    """Validate one raw op (dict or JSON-like). Raises pydantic.ValidationError."""
    return _OP_ADAPTER.validate_python(raw)


# JSON schema sent as structured output. Hand-written (anyOf, no numeric constraints) to stay
# inside the structured-outputs subset; Pydantic re-validates ranges client-side.
OPS_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ops": {
            "type": "array",
            "items": {"anyOf": [
                {"type": "object", "additionalProperties": False, "required": ["op", "a", "b"],
                 "properties": {"op": {"const": "merge"}, "a": {"type": "integer"},
                                "b": {"type": "integer"}}},
                {"type": "object", "additionalProperties": False,
                 "required": ["op", "i", "kind", "level"],
                 "properties": {"op": {"const": "set_kind"}, "i": {"type": "integer"},
                                "kind": {"enum": ["heading", "paragraph", "list_item", "caption"]},
                                "level": {"anyOf": [{"type": "integer"}, {"type": "null"}]}}},
                {"type": "object", "additionalProperties": False,
                 "required": ["op", "i", "ordered", "list_id", "depth"],
                 "properties": {"op": {"const": "set_list"}, "i": {"type": "integer"},
                                "ordered": {"type": "boolean"}, "list_id": {"type": "integer"},
                                "depth": {"type": "integer"}}},
                {"type": "object", "additionalProperties": False, "required": ["op", "i"],
                 "properties": {"op": {"const": "drop_furniture"}, "i": {"type": "integer"}}},
            ]},
        },
    },
    "required": ["ops"],
    "additionalProperties": False,
}


# --------------------------------------------------------------------------- text joining

_HYPHENS = "-‐­"   # hyphen-minus, Unicode hyphen, soft hyphen


def join_texts(left: str, right: str) -> tuple[str, bool]:
    """Join two block texts for ``merge``. Returns (text, hyphen_join).

    The ONLY text change any operation can make:
    * Trailing whitespace of ``left`` and leading whitespace of ``right`` are dropped and the
      two are joined with exactly one space; or
    * line-break hyphen join: when ``left`` (stripped) ends with a hyphen character (U+002D,
      U+2010 or soft hyphen U+00AD) directly preceded by a letter, and ``right`` (stripped)
      starts with a lowercase letter, that one hyphen is removed and the texts are joined with
      no space: "radi-" + "ator had" -> "radiator had". This matches the gold convention
      (engine/gold/expected/e_hyphenation.json). A genuine compound split at a line end
      ("well-" + "known") is joined the same way; telling them apart needs a dictionary,
      which belongs in the structure stage, not here.
    """
    a, b = left.rstrip(), right.lstrip()
    if not a:
        return b, False
    if not b:
        return a, False
    if len(a) >= 2 and a[-1] in _HYPHENS and a[-2].isalpha() and b[0].isalpha() and b[0].islower():
        return a[:-1] + b, True
    return a + " " + b, False


def _words(text: str) -> list[str]:
    t = normalize_text(text)
    return t.split(" ") if t else []


# --------------------------------------------------------------------------- request / response

@dataclass(frozen=True)
class EnhanceRequest:
    """One chunk sent to a client. ``blocks`` holds the JSON payload rows (see _payload_row)."""
    chunk_index: int
    core_start: int          # first block index this chunk owns (inclusive)
    core_end: int            # end of owned range (exclusive)
    blocks: tuple[dict, ...]
    meta: dict

    def user_content(self) -> str:
        """Deterministic JSON for the user turn (sorted keys, compact)."""
        body = {"meta": self.meta, "core": [self.core_start, self.core_end - 1],
                "blocks": list(self.blocks)}
        return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass
class Usage:
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    cost_usd: Optional[float] = 0.0          # None once any request had no known price
    estimated: bool = False                  # True when tokens are estimates (simulated client)
    cost_note: Optional[str] = None          # e.g. "free tier: no charge" (shown when set)

    def add(self, other: "Usage") -> None:
        self.requests += other.requests
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_creation_input_tokens += other.cache_creation_input_tokens
        self.cache_read_input_tokens += other.cache_read_input_tokens
        self.cost_usd = (None if self.cost_usd is None or other.cost_usd is None
                         else self.cost_usd + other.cost_usd)
        self.estimated = self.estimated or other.estimated
        self.cost_note = self.cost_note or other.cost_note

    @property
    def total_tokens(self) -> int:
        return (self.input_tokens + self.output_tokens + self.cache_creation_input_tokens
                + self.cache_read_input_tokens)

    def as_dict(self) -> dict:
        out = {"requests": self.requests, "input_tokens": self.input_tokens,
               "output_tokens": self.output_tokens,
               "cache_creation_input_tokens": self.cache_creation_input_tokens,
               "cache_read_input_tokens": self.cache_read_input_tokens,
               "total_tokens": self.total_tokens,
               "cost_usd": None if self.cost_usd is None else round(self.cost_usd, 6),
               "estimated": self.estimated}
        if self.cost_note:
            out["cost_note"] = self.cost_note
        return out


def estimate_cost(model: str, usage: Usage) -> Optional[float]:
    """Cost of ONE request from PRICES_PER_MTOK; None when the model has no price entry."""
    prices = PRICES_PER_MTOK.get(model)
    if prices is None:
        return None
    long = LONG_PROMPT_PRICES_PER_MTOK.get(model)
    prompt = usage.input_tokens + usage.cache_creation_input_tokens + usage.cache_read_input_tokens
    if long is not None and prompt > long[0]:
        prices = long[1]
    return (usage.input_tokens * prices["input"] + usage.output_tokens * prices["output"]
            + usage.cache_creation_input_tokens * prices.get("cache_write", prices["input"])
            + usage.cache_read_input_tokens * prices["cache_read"]) / 1_000_000


@dataclass
class ClientResponse:
    ops: list[Any]           # raw op dicts; validated one by one by enhance_blocks
    usage: Usage


class EnhancerError(RuntimeError):
    """Client failure (API error, timeout, refusal, malformed output). Message has no secrets."""


class EnhancerUnavailable(RuntimeError):
    """The enhancer cannot be built (SDK not installed, no API key)."""


class EnhancerClient(Protocol):
    model: str

    def propose(self, request: EnhanceRequest) -> ClientResponse:
        """Return proposed ops for one chunk. May raise; enhance_blocks falls back."""
        ...


# --------------------------------------------------------------------------- options / result

@dataclass(frozen=True)
class EnhanceOptions:
    chunk_size: int = 40             # blocks owned by each chunk
    context: int = 6                 # neighbour blocks shown on each side (not owned)
    max_text_chars: int = 600        # payload truncation (display only, never used for ops)
    max_drop_share: float = 0.05     # dropped words / words owned by the chunk
    max_drop_block_words: int = 20   # a furniture block is short
    max_chunks: int = 200            # per document
    max_total_tokens: int = 1_500_000  # per document, input + output + cache
    max_consecutive_errors: int = 3  # stop calling a failing client


@dataclass(frozen=True)
class RejectedOp:
    op: Any                  # the raw op (dict) or the parsed op
    reason: str
    chunk_index: Optional[int] = None


@dataclass
class EnhanceResult:
    blocks: list[StructBlock]
    applied: list[Op] = field(default_factory=list)
    rejected: list[RejectedOp] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    warnings: list[str] = field(default_factory=list)
    chunks_sent: int = 0
    chunks_total: int = 0

    def report(self) -> dict:
        return {"chunks_sent": self.chunks_sent, "chunks_total": self.chunks_total,
                "applied": len(self.applied), "rejected": len(self.rejected),
                "usage": self.usage.as_dict(), "warnings": list(self.warnings)}


# --------------------------------------------------------------------------- validation

_TEXT_KINDS = {BlockKind.HEADING, BlockKind.PARAGRAPH, BlockKind.LIST_ITEM, BlockKind.CAPTION}
_MERGEABLE = {
    (BlockKind.PARAGRAPH, BlockKind.PARAGRAPH),
    (BlockKind.HEADING, BlockKind.HEADING),       # same level only (checked separately)
    (BlockKind.LIST_ITEM, BlockKind.PARAGRAPH),   # wrapped continuation of a list item
    (BlockKind.CAPTION, BlockKind.CAPTION),
    (BlockKind.CAPTION, BlockKind.PARAGRAPH),
}


@dataclass
class _Plan:
    """Validated ops in a form that is easy to apply deterministically."""
    kinds: dict[int, tuple[BlockKind, Optional[int]]] = field(default_factory=dict)
    lists: dict[int, tuple[bool, int, int, int]] = field(default_factory=dict)  # +chunk index
    merges: set[int] = field(default_factory=set)        # a (b is a + 1)
    drops: set[int] = field(default_factory=set)
    accepted: list[tuple[Op, int]] = field(default_factory=list)


def _validate(items: Sequence[tuple[Any, int]], blocks: Sequence[StructBlock],
              owned: Optional[Callable[[int, int], bool]], opts: EnhanceOptions,
              rejected: list[RejectedOp]) -> _Plan:
    """Validate ops against ``blocks``. ``items`` = (raw or parsed op, chunk index).

    ``owned(index, chunk)`` says whether a chunk may change a block (None = skip the check).
    Invalid ops go to ``rejected``; nothing raises.
    """
    n = len(blocks)
    plan = _Plan()

    def reject(op, reason, chunk):
        rejected.append(RejectedOp(op, reason, chunk))
        log.info("enhance: rejected %s (%s)", op, reason)

    parsed: list[tuple[Op, int]] = []
    for raw, chunk in items:
        if isinstance(raw, _OpBase):
            parsed.append((raw, chunk))
            continue
        try:
            parsed.append((parse_op(raw), chunk))
        except ValidationError as exc:
            reject(raw, f"schema: {exc.errors()[0].get('msg', 'invalid')}", chunk)

    def check_index(op, idx, chunk) -> bool:
        if not 0 <= idx < n:
            reject(op, f"index {idx} out of range", chunk)
            return False
        if owned is not None and not owned(idx, chunk):
            reject(op, f"block {idx} is outside chunk {chunk}'s core", chunk)
            return False
        if blocks[idx].kind not in _TEXT_KINDS:
            reject(op, f"block {idx} is not a text block", chunk)
            return False
        return True

    # Pass 1: set_kind (first one per block wins).
    for op, chunk in parsed:
        if isinstance(op, SetKindOp) and check_index(op, op.i, chunk):
            if op.i in plan.kinds:
                reject(op, f"duplicate set_kind for block {op.i}", chunk)
                continue
            plan.kinds[op.i] = (BlockKind(op.kind), op.level)
            plan.accepted.append((op, chunk))

    def kind_of(i: int) -> tuple[BlockKind, Optional[int]]:
        if i in plan.kinds:
            return plan.kinds[i]
        return blocks[i].kind, blocks[i].level

    # Pass 2: set_list (target must be a list item after pass 1).
    for op, chunk in parsed:
        if isinstance(op, SetListOp) and check_index(op, op.i, chunk):
            if kind_of(op.i)[0] != BlockKind.LIST_ITEM:
                reject(op, f"set_list on block {op.i}, which is not a list item", chunk)
            elif op.i in plan.lists:
                reject(op, f"duplicate set_list for block {op.i}", chunk)
            else:
                plan.lists[op.i] = (op.ordered, op.list_id, op.depth, chunk)
                plan.accepted.append((op, chunk))

    # Pass 3: merges.
    for op, chunk in parsed:
        if not isinstance(op, MergeOp):
            continue
        if op.b != op.a + 1:
            reject(op, "merge needs b == a + 1", chunk)
            continue
        if not check_index(op, op.a, chunk):
            continue
        if not 0 <= op.b < n:
            reject(op, f"index {op.b} out of range", chunk)
            continue
        if blocks[op.b].kind not in _TEXT_KINDS:
            reject(op, f"block {op.b} is not a text block", chunk)
            continue
        (ka, la), (kb, lb) = kind_of(op.a), kind_of(op.b)
        if (ka, kb) not in _MERGEABLE or (ka == BlockKind.HEADING and la != lb):
            reject(op, f"cannot merge {ka.value} into {kb.value}" if (ka, kb) not in _MERGEABLE
                   else "cannot merge headings of different levels", chunk)
            continue
        if op.a in plan.merges:
            continue  # exact duplicate: silently de-duplicated
        plan.merges.add(op.a)
        plan.accepted.append((op, chunk))

    # Pass 4: drop_furniture, then the per-chunk cap on dropped words.
    drops_by_chunk: dict[int, list[DropFurnitureOp]] = {}
    for op, chunk in parsed:
        if not isinstance(op, DropFurnitureOp) or not check_index(op, op.i, chunk):
            continue
        if op.i in plan.merges or (op.i - 1) in plan.merges:
            reject(op, f"block {op.i} is also part of a merge", chunk)
        elif len(_words(blocks[op.i].text)) > opts.max_drop_block_words:
            reject(op, f"block {op.i} is too long to be furniture", chunk)
        elif op.i in plan.drops or any(d.i == op.i for d in drops_by_chunk.get(chunk, [])):
            continue
        else:
            drops_by_chunk.setdefault(chunk, []).append(op)
    for chunk, ops in drops_by_chunk.items():
        dropped = sum(len(_words(blocks[o.i].text)) for o in ops)
        owned_idx = [i for i in range(n) if owned is None or owned(i, chunk)]
        total = sum(len(_words(blocks[i].text)) for i in owned_idx if blocks[i].kind in _TEXT_KINDS)
        if dropped > opts.max_drop_share * total:
            for o in ops:
                reject(o, f"drop cap: {dropped} of {total} words exceeds "
                          f"{opts.max_drop_share:.0%}", chunk)
            continue
        for o in ops:
            plan.drops.add(o.i)
            plan.accepted.append((o, chunk))

    # Kind / list changes on a dropped block are moot.
    for i in list(plan.kinds):
        if i in plan.drops:
            del plan.kinds[i]
    for i in list(plan.lists):
        if i in plan.drops:
            del plan.lists[i]
    kept: list[tuple[Op, int]] = []
    for op, c in plan.accepted:
        if isinstance(op, (SetKindOp, SetListOp)) and op.i in plan.drops:
            reject(op, f"block {op.i} is dropped as furniture", c)
        else:
            kept.append((op, c))
    plan.accepted = kept
    return plan


# --------------------------------------------------------------------------- application

_WRAPPED_EMPHASIS = re.compile(r"^(\*{1,3})([^*]+)\1$")


def _apply(blocks: Sequence[StructBlock], plan: _Plan,
           list_id_map: Callable[[int, int], int]) -> tuple[list[StructBlock], set[int]]:
    """Apply a validated plan in one left-to-right pass over the ORIGINAL indexes.

    Using original indexes throughout keeps every op's indexes valid regardless of how many
    merges or drops precede it; a chain merge(3,4) + merge(4,5) folds 3,4,5 into one block.
    Returns (new blocks, set of original indexes whose merge with the next was a hyphen join).
    """
    hyphen_joins: set[int] = set()
    updated: list[StructBlock] = []
    for idx, b in enumerate(blocks):
        if idx in plan.kinds:
            kind, level = plan.kinds[idx]
            text = b.text
            if kind == BlockKind.HEADING:
                m = _WRAPPED_EMPHASIS.match(text.strip())
                if m:
                    text = m.group(2)  # headings are plain text (ir.py); only '*' removed
            b = replace(b, kind=kind, level=level if kind == BlockKind.HEADING else None,
                        text=text,
                        list_info=b.list_info if kind == BlockKind.LIST_ITEM else None)
        if idx in plan.lists:
            ordered, model_id, depth, chunk = plan.lists[idx]
            marker = b.list_info.marker if b.list_info else ""
            b = replace(b, list_info=ListInfo(ordered=ordered, list_id=list_id_map(model_id, chunk),
                                              depth=depth, marker=marker))
        updated.append(b)

    out: list[StructBlock] = []
    idx = 0
    while idx < len(updated):
        if idx in plan.drops:
            idx += 1
            continue
        cur = updated[idx]
        last_page = cur.page_end if cur.page_end is not None else cur.page_index
        while idx in plan.merges:
            nxt = updated[idx + 1]
            text, hyph = join_texts(cur.text, nxt.text)
            if hyph:
                hyphen_joins.add(idx)
            last_page = max(last_page, nxt.page_end if nxt.page_end is not None else nxt.page_index)
            cur = replace(cur, text=text)
            idx += 1
        if last_page != cur.page_index:
            cur = replace(cur, page_end=last_page)
        out.append(cur)
        idx += 1

    # List items without list info (new via set_kind, no set_list) get a fresh list per run.
    fresh = _max_list_id(out) + 1
    prev_auto = False
    for k, b in enumerate(out):
        if b.kind == BlockKind.LIST_ITEM and b.list_info is None:
            if not prev_auto:
                fresh += 1
            out[k] = replace(b, list_info=ListInfo(ordered=False, list_id=fresh, depth=0))
            prev_auto = True
        else:
            prev_auto = False
    return out, hyphen_joins


def _max_list_id(blocks: Sequence[StructBlock]) -> int:
    return max((b.list_info.list_id for b in blocks if b.list_info is not None), default=0)


def _fidelity_ok(before: Sequence[StructBlock], after: Sequence[StructBlock], plan: _Plan,
                 hyphen_joins: set[int]) -> tuple[bool, str]:
    """Text-fidelity check, derived independently of _apply's string handling.

    Expected words = the input's normalized word sequence (scoring.normalize_text), skipping
    dropped blocks, where each recorded hyphen join fuses the last word of block a (minus its
    trailing hyphen) with the first word of block a + 1. Image blocks must survive in order.
    """
    expected: list[str] = []
    pending_fuse = False
    for idx, b in enumerate(before):
        if b.kind not in _TEXT_KINDS or idx in plan.drops:
            continue
        words = _words(b.text)
        if pending_fuse and expected and words:
            expected[-1] = expected[-1] + words[0]
            words = words[1:]
        pending_fuse = False
        if idx in hyphen_joins and words:
            if words[-1][-1:] in _HYPHENS:
                words[-1] = words[-1][:-1]
            pending_fuse = True
        expected.extend(words)
    actual = [w for b in after if b.kind in _TEXT_KINDS for w in _words(b.text)]
    if expected != actual:
        for k, (x, y) in enumerate(zip(expected, actual)):
            if x != y:
                return False, f"word {k}: expected {x!r}, got {y!r}"
        return False, f"word count {len(actual)} != {len(expected)}"
    img_before = [id(b.image) for b in before if b.kind == BlockKind.IMAGE]
    img_after = [id(b.image) for b in after if b.kind == BlockKind.IMAGE]
    if img_before != img_after:
        return False, "image blocks changed"
    return True, ""


# --------------------------------------------------------------------------- chunking / payload

def _body_size(blocks: Sequence[StructBlock]) -> Optional[float]:
    weights: Counter = Counter()
    for b in blocks:
        if b.kind == BlockKind.PARAGRAPH and b.font_size:
            weights[round(b.font_size, 1)] += len(b.text)
    return weights.most_common(1)[0][0] if weights else None


def _doc_meta(blocks: Sequence[StructBlock]) -> dict:
    body = _body_size(blocks)
    sizes = sorted({round(b.font_size, 1) for b in blocks
                    if b.font_size and b.kind in _TEXT_KINDS}, reverse=True)
    large = [s for s in sizes if body and s >= body * 1.15]
    return {"blocks_in_document": len(blocks), "body_size": body, "larger_sizes": large[:6]}


def _payload_row(idx: int, b: StructBlock, context: bool, max_chars: int) -> dict:
    text = b.text
    row: dict[str, Any] = {"i": idx, "kind": b.kind.value, "page": b.page_index + 1}
    if b.level is not None:
        row["level"] = b.level
    if b.font_size:
        row["size"] = round(b.font_size, 1)
    if b.list_info is not None:
        row["list"] = {"ordered": b.list_info.ordered, "list_id": b.list_info.list_id,
                       "depth": b.list_info.depth}
    if context:
        row["context"] = True
    if b.kind == BlockKind.IMAGE:
        row["text"] = ""
    elif len(text) > max_chars:
        # Display only: ops never read text from the payload, and merge always joins the
        # full block texts, so truncation cannot leak into the output.
        keep = max_chars // 2
        row["text"] = text[:keep] + " [...] " + text[-keep:]
        row["truncated_chars"] = len(text) - 2 * keep
    else:
        row["text"] = text
    return row


def build_requests(blocks: Sequence[StructBlock], opts: EnhanceOptions) -> list[EnhanceRequest]:
    meta = _doc_meta(blocks)
    n, size = len(blocks), max(1, opts.chunk_size)
    reqs = []
    for k, start in enumerate(range(0, n, size)):
        end = min(n, start + size)
        lo, hi = max(0, start - opts.context), min(n, end + opts.context)
        rows = tuple(_payload_row(i, blocks[i], not start <= i < end, opts.max_text_chars)
                     for i in range(lo, hi))
        reqs.append(EnhanceRequest(chunk_index=k, core_start=start, core_end=end, blocks=rows,
                                   meta=meta))
    return reqs


def _estimate_tokens(req: EnhanceRequest) -> int:
    # Rough upper-ish estimate (~3.5 chars/token) used only for the per-document cap.
    return (len(req.user_content()) + len(SYSTEM_PROMPT)) * 2 // 7 + 1


# --------------------------------------------------------------------------- the stage

def enhance_blocks(blocks: list[StructBlock], doc: Document, client: EnhancerClient,
                   options: Optional[EnhanceOptions] = None) -> EnhanceResult:
    """Ask ``client`` for structural fixes and apply the ones that pass every guard.

    Never raises because of the client: errors, timeouts and malformed output fall back to the
    rule-based blocks for the affected chunk (or the whole document) with a warning.
    ``doc`` is accepted for the stage-signature convention; only ``blocks`` are sent.
    """
    del doc  # not used yet; blocks carry everything the payload needs
    opts = options or EnhanceOptions()
    blocks = list(blocks)
    result = EnhanceResult(blocks=blocks)
    if not blocks:
        return result
    requests = build_requests(blocks, opts)
    result.chunks_total = len(requests)
    core = {r.chunk_index: (r.core_start, r.core_end) for r in requests}
    request_list_ids = {r.chunk_index: {row["list"]["list_id"] for row in r.blocks if "list" in row}
                        for r in requests}

    def owned(idx: int, chunk: int) -> bool:
        lo, hi = core[chunk]
        return lo <= idx < hi

    # Model list ids that were not in the chunk's request are new lists: map them to fresh,
    # document-unique ids so two chunks cannot accidentally join unrelated lists.
    next_id = [_max_list_id(blocks) + 1000]
    id_map: dict[tuple[int, int], int] = {}

    def list_id_map(model_id: int, chunk: int) -> int:
        if model_id in request_list_ids.get(chunk, set()):
            return model_id
        key = (chunk, model_id)
        if key not in id_map:
            id_map[key] = next_id[0]
            next_id[0] += 1
        return id_map[key]

    surviving: list[tuple[Op, int]] = []
    errors_in_row = 0
    for req in requests:
        if result.chunks_sent >= opts.max_chunks:
            result.warnings.append(f"enhance_cap: chunk cap {opts.max_chunks} reached; "
                                   f"{len(requests) - req.chunk_index} chunks left unenhanced")
            break
        if result.usage.total_tokens + _estimate_tokens(req) > opts.max_total_tokens:
            result.warnings.append(f"enhance_cap: token cap {opts.max_total_tokens} reached; "
                                   f"{len(requests) - req.chunk_index} chunks left unenhanced")
            break
        if errors_in_row >= opts.max_consecutive_errors:
            result.warnings.append(f"enhance_failed: {errors_in_row} client errors in a row; "
                                   f"{len(requests) - req.chunk_index} chunks left unenhanced")
            break
        result.chunks_sent += 1
        try:
            resp = client.propose(req)
        except Exception as exc:  # noqa: BLE001 - the enhancer must never fail conversion
            errors_in_row += 1
            result.warnings.append(f"enhance_chunk_failed: chunk {req.chunk_index} "
                                   f"({type(exc).__name__}: {str(exc)[:200]}); kept rule-based blocks")
            continue
        errors_in_row = 0
        result.usage.add(resp.usage)
        if not isinstance(resp.ops, list):
            result.warnings.append(f"enhance_chunk_failed: chunk {req.chunk_index} returned "
                                   "malformed ops; kept rule-based blocks")
            continue
        chunk_rejected: list[RejectedOp] = []
        plan = _validate([(o, req.chunk_index) for o in resp.ops], blocks, owned, opts,
                         chunk_rejected)
        result.rejected.extend(chunk_rejected)
        if not plan.accepted:
            continue
        out, hyph = _apply(blocks, plan, list_id_map)
        ok, why = _fidelity_ok(blocks, out, plan, hyph)
        if not ok:
            result.warnings.append(f"enhance_fidelity: chunk {req.chunk_index} would change text "
                                   f"({why}); discarded its {len(plan.accepted)} ops")
            result.rejected.extend(RejectedOp(op, "chunk failed text-fidelity check", c)
                                   for op, c in plan.accepted)
            continue
        surviving.extend(plan.accepted)

    if not surviving:
        return result
    # Combine chunks: re-validate the union (catches cross-chunk conflicts such as a merge
    # into a block that the next chunk dropped), apply once, and check fidelity again.
    combined_rejected: list[RejectedOp] = []
    plan = _validate(surviving, blocks, None, opts, combined_rejected)
    for r in combined_rejected:
        result.rejected.append(RejectedOp(r.op, f"cross-chunk conflict: {r.reason}", r.chunk_index))
    out, hyph = _apply(blocks, plan, list_id_map)
    ok, why = _fidelity_ok(blocks, out, plan, hyph)
    if not ok:
        result.warnings.append(f"enhance_fidelity: combined result would change text ({why}); "
                               "kept rule-based blocks")
        return result
    result.blocks = out
    result.applied = [op for op, _ in plan.accepted]
    return result


# --------------------------------------------------------------------------- enhancer bundle

class Enhancer:
    """Client + options, callable by ``pipeline.run``. Keeps per-run reports and a total."""

    def __init__(self, client: EnhancerClient, options: Optional[EnhanceOptions] = None):
        self.client = client
        self.options = options or EnhanceOptions()
        self.last_result: Optional[EnhanceResult] = None
        self.total_usage = Usage()
        self.runs = 0

    def __call__(self, blocks: list[StructBlock], doc: Document) -> EnhanceResult:
        res = enhance_blocks(blocks, doc, self.client, self.options)
        self.last_result = res
        self.total_usage.add(res.usage)
        self.runs += 1
        return res


# --------------------------------------------------------------------------- prompt

SYSTEM_PROMPT = """\
You review the block structure of a book that a rule-based converter extracted from a designed \
PDF. Each block was produced from the PDF's text layer. The converter often makes these mistakes:
- one paragraph split into several blocks, usually one block per printed line, sometimes across \
a page or column break;
- a word hyphenated at a line end left split across two blocks ("radi-" then "ator");
- a heading tagged as a paragraph (typically a short line in a larger or bold font), or a long \
paragraph tagged as a heading;
- list items tagged as paragraphs, or a bullet glyph alone in its own block before the item text;
- figure or table captions tagged as paragraphs ("Figure 3. ...");
- running headers, running footers or page numbers left in the text flow.

You fix STRUCTURE ONLY, by returning operations on existing blocks. You never write, correct, \
translate or summarise text, and no operation can carry text. If the structure is already right, \
return {"ops": []}. Prefer no operation over a guess.

Input: JSON with "meta" (document-wide hints: body font size, larger font sizes in use), "core" \
(the first and last block index you are responsible for) and "blocks" in reading order. Each block \
has "i" (its index), "kind", "page" (1-based), "size" (font size in points, a hint), "level" \
(headings), "list" (list items: ordered, list_id, depth) and "text" (inline markdown: **bold**, \
*italic*). Blocks marked "context": true are neighbours shown so you can see across the edges of \
this excerpt; do not propose operations whose target index is a context block (for merge, the \
first block "a" must be in the core). Long texts may be shortened with " [...] "; that is display \
only.

Operations (use the indexes exactly as given):
- {"op": "merge", "a": A, "b": B}: block B (B must equal A + 1) continues block A, so they become \
one block. The joined block keeps A's kind. Allowed: paragraph+paragraph, heading+heading of the \
same level (a heading wrapped onto two lines), list_item+paragraph (a wrapped list item), \
caption+caption, caption+paragraph. To merge three blocks, send merge(A, A+1) and merge(A+1, A+2). \
Texts are joined with one space, or with no space and without the hyphen when A ends with a \
line-break hyphen and B starts with a lowercase letter. Do not merge two separate paragraphs, a \
heading with body text, or text across an image.
- {"op": "set_kind", "i": I, "kind": "heading"|"paragraph"|"list_item"|"caption", "level": L}: \
change a block's kind. "level" is 1-6 for headings (1 = largest, title level) and null for every \
other kind. Use the font size hints: the same size and style should get the same level across the \
book.
- {"op": "set_list", "i": I, "ordered": true|false, "list_id": N, "depth": D}: set list \
properties of a block that is (or that you set to be) a list_item. Consecutive items of one list \
share list_id; reuse a list_id shown in the input to continue that list, or pick a new number for \
a new list. depth is 0 for top level, up to 5. Kinds are applied before merges and list \
properties, so you may set_kind a bullet glyph block to list_item and merge the item text into it.
- {"op": "drop_furniture", "i": I}: block I is a running header, running footer or page number \
(repeated on many pages, or a bare number at a page edge). Never drop body text, headings, \
captions or notes; a short dropped-word budget per excerpt is enforced and an excerpt that \
exceeds it loses all its drops.

Every operation is validated; invalid ones are discarded individually. If applying your \
operations would change the text of the book in any way other than the joins described above, \
all of your operations for the excerpt are discarded.

Answer with the JSON object {"ops": [...]} only.
"""


# --------------------------------------------------------------------------- clients

class AnthropicEnhancerClient:
    """Real client for the Claude API (Messages API + structured outputs + prompt caching).

    The ``anthropic`` SDK is imported lazily here, so the parser works without it. The API key
    is read from ANTHROPIC_API_KEY only and is never logged. UNTESTED against the real API.
    """

    def __init__(self, model: str = DEFAULT_MODEL, *, effort: Optional[str] = "low",
                 max_tokens: int = 16_000, timeout: float = 120.0, max_retries: int = 2):
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise EnhancerUnavailable("ANTHROPIC_API_KEY is not set")
        try:
            import anthropic  # noqa: PLC0415 - optional dependency, see requirements-enhance.txt
        except ImportError as exc:
            raise EnhancerUnavailable(
                "the 'anthropic' package is not installed (pip install -r "
                "engine/requirements-enhance.txt)") from exc
        self._anthropic = anthropic
        self._client = anthropic.Anthropic(api_key=api_key, timeout=timeout, max_retries=max_retries)
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens

    def build_params(self, request: EnhanceRequest) -> dict:
        """Request parameters (no network). The system prompt is static and cached."""
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": OPS_JSON_SCHEMA}}
        if self.effort:
            output_config["effort"] = self.effort
        return {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": [{"type": "text", "text": SYSTEM_PROMPT,
                        "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": request.user_content()}],
            "output_config": output_config,
        }

    def propose(self, request: EnhanceRequest) -> ClientResponse:
        anthropic = self._anthropic
        try:
            response = self._client.messages.create(**self.build_params(request))
        except anthropic.APIStatusError as exc:
            raise EnhancerError(f"API error {exc.status_code}: {type(exc).__name__}") from None
        except anthropic.APIConnectionError as exc:  # includes APITimeoutError
            raise EnhancerError(f"connection error: {type(exc).__name__}") from None
        u = response.usage
        usage = Usage(requests=1, input_tokens=u.input_tokens or 0, output_tokens=u.output_tokens or 0,
                      cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
                      cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0) or 0)
        usage.cost_usd = estimate_cost(self.model, usage)
        if response.stop_reason in ("refusal", "max_tokens"):
            raise EnhancerError(f"stop_reason={response.stop_reason}")
        text = next((b.text for b in response.content if getattr(b, "type", None) == "text"), None)
        if text is None:
            raise EnhancerError("no text block in response")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise EnhancerError("response is not valid JSON") from None
        if not isinstance(data, dict) or not isinstance(data.get("ops"), list):
            raise EnhancerError("response has no 'ops' list")
        return ClientResponse(ops=data["ops"], usage=usage)


# --------------------------------------------------------------------------- Gemini client

# Facts below were read from Google's official docs on 2026-12-16 (see docs/ai_enhancer.md):
# * https://aistudio.google.com/docs/models: gemini-3.5-flash-lite is stable and recommended for
#   new projects; https://aistudio.google.com/docs/pricing: it is on the free tier.
# * https://aistudio.google.com/docs/api-key: the SDK reads GEMINI_API_KEY or GOOGLE_API_KEY;
#   "If both are set, GOOGLE_API_KEY takes precedence."
# * https://aistudio.google.com/docs/pricing and /docs/terms: free-tier ("Unpaid Services")
#   prompts and responses ARE used to improve Google's products and may be read by human
#   reviewers; paid-tier ones are not used to improve products.
GEMINI_DEFAULT_MODEL = "gemini-3.5-flash-lite"
GEMINI_KEY_ENV_VARS = ("GOOGLE_API_KEY", "GEMINI_API_KEY")   # SDK precedence order
GEMINI_TIER_ENV = "CODEX_GEMINI_TIER"                        # "free" (default) or "paid"
GEMINI_MIN_INTERVAL_ENV = "CODEX_GEMINI_MIN_INTERVAL"        # seconds between requests
GEMINI_TIERS = ("free", "paid")
# Google publishes free-tier rate limits only inside AI Studio, not in the docs, so this is a
# conservative pacing default (at most ~10 requests per minute), not a published limit.
GEMINI_FREE_MIN_INTERVAL = 6.0
GEMINI_FREE_TIER_WARNING = (
    "WARNING: --enhance gemini on the FREE tier: Google may use free-tier prompts and responses "
    "to improve its products, and human reviewers may read them. Do not send client or "
    "confidential books on the free tier. Use a paid-tier key (and set CODEX_GEMINI_TIER=paid) "
    "or leave the enhancer off. See docs/ai_enhancer.md."
)
_GEMINI_RETRY_STATUS = {408, 429, 500, 502, 503, 504}
_free_tier_warned = False


def gemini_tier() -> str:
    """Billing tier declared in CODEX_GEMINI_TIER ("free" when unset). Raises on bad values.

    The engine cannot detect the tier from a key: this is the operator's declaration. It only
    controls the privacy warning, the scoring guard and how cost is reported.
    """
    tier = (os.environ.get(GEMINI_TIER_ENV) or "free").strip().lower()
    if tier not in GEMINI_TIERS:
        raise EnhancerUnavailable(f"{GEMINI_TIER_ENV} must be 'free' or 'paid'")
    return tier


def warn_gemini_free_tier() -> None:
    """Print the free-tier privacy warning to stderr once per process."""
    global _free_tier_warned
    if _free_tier_warned:
        return
    _free_tier_warned = True
    log.warning("enhance: %s", GEMINI_FREE_TIER_WARNING)
    print(GEMINI_FREE_TIER_WARNING, file=sys.stderr, flush=True)


def gemini_json_schema(schema: Any) -> Any:
    """OPS_JSON_SCHEMA adapted to the Gemini structured-output subset.

    Gemini's ``response_json_schema`` does not list ``const`` among supported keywords, and
    its docs express nullable values as a type array. So ``{"const": v}`` becomes
    ``{"type": "string", "enum": [v]}``, a bare string ``enum`` gets ``"type": "string"``, and
    ``anyOf [{"type": T}, {"type": "null"}]`` becomes ``{"type": [T, "null"]}``. Everything else
    is unchanged; Pydantic re-validates every op client-side.
    """
    if isinstance(schema, list):
        return [gemini_json_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    if set(schema) == {"const"} and isinstance(schema["const"], str):
        return {"type": "string", "enum": [schema["const"]]}
    alts = schema.get("anyOf")
    if (set(schema) == {"anyOf"} and isinstance(alts, list) and len(alts) == 2
            and all(isinstance(a, dict) and set(a) == {"type"} for a in alts)
            and {"type": "null"} in alts):
        other = next(a["type"] for a in alts if a["type"] != "null")
        return {"type": [other, "null"]}
    out = {k: gemini_json_schema(v) for k, v in schema.items()}
    if "enum" in out and "type" not in out and all(isinstance(e, str) for e in out["enum"]):
        out = {"type": "string", **out}
    return out


GEMINI_OPS_JSON_SCHEMA: dict[str, Any] = gemini_json_schema(OPS_JSON_SCHEMA)


def _retry_after_seconds(exc: Any) -> Optional[float]:
    """A server retry hint, if the error carries one (best effort; not documented by Google).

    Looks for a ``Retry-After`` header on the HTTP response and for a
    ``google.rpc.RetryInfo`` ``retryDelay`` (e.g. "37s") in the error details.
    """
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None)
    if headers is not None:
        try:
            value = headers.get("retry-after") or headers.get("Retry-After")
            if value is not None:
                return max(0.0, float(value))
        except (TypeError, ValueError, AttributeError):
            pass
    details = getattr(exc, "details", None)
    if isinstance(details, dict):
        err = details.get("error", details)
        details = err.get("details") if isinstance(err, dict) else None
    if isinstance(details, list):
        for d in details:
            delay = d.get("retryDelay") if isinstance(d, dict) else None
            if isinstance(delay, str):
                m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)s\s*", delay)
                if m:
                    return float(m.group(1))
    return None


class GeminiEnhancerClient:
    """Real client for the Google Gemini API (``google-genai`` SDK, ``generate_content`` with a
    JSON response schema).

    * The SDK is imported lazily here, so the parser and CI work without it.
    * The key comes from GOOGLE_API_KEY or GEMINI_API_KEY (the SDK's own precedence) and is
      never logged or put in an error message.
    * ``generate_content`` is stateless. Google calls it a legacy API in favour of the
      Interactions API, which stores each interaction server-side by default; stateless calls
      fit one-shot chunks better. UNTESTED against the real API.
    * Rate limits: the SDK's own retries are disabled; this client retries 429 / 408 / 5xx up
      to ``max_retries`` times with exponential backoff and jitter, honouring a server retry
      hint when one is present, then raises EnhancerError so enhance_blocks keeps the
      rule-based blocks. After a persistent 429 it stops calling the API for the rest of the
      run. ``min_interval`` spaces requests (free-tier pacing).
    * ``tier`` ("free" | "paid", default from CODEX_GEMINI_TIER): "free" prints a one-time
      privacy warning and reports cost 0 with a note; "paid" uses PRICES_PER_MTOK.
    """

    def __init__(self, model: str = GEMINI_DEFAULT_MODEL, *, tier: Optional[str] = None,
                 min_interval: Optional[float] = None, max_retries: int = 4,
                 base_delay: float = 2.0, max_delay: float = 60.0,
                 max_output_tokens: int = 16_000, timeout: float = 120.0,
                 thinking_level: Optional[str] = None,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self.tier = tier if tier is not None else gemini_tier()
        if self.tier not in GEMINI_TIERS:
            raise EnhancerUnavailable(f"Gemini tier must be 'free' or 'paid', not {self.tier!r}")
        api_key = next((os.environ[v] for v in GEMINI_KEY_ENV_VARS if os.environ.get(v)), None)
        if not api_key:
            raise EnhancerUnavailable("GEMINI_API_KEY (or GOOGLE_API_KEY) is not set")
        try:
            import importlib  # noqa: PLC0415
            genai = importlib.import_module("google.genai")
            errors = importlib.import_module("google.genai.errors")
        except ImportError as exc:
            raise EnhancerUnavailable(
                "the 'google-genai' package is not installed (pip install -r "
                "engine/requirements-enhance.txt)") from exc
        if min_interval is None:
            env = os.environ.get(GEMINI_MIN_INTERVAL_ENV)
            try:
                min_interval = float(env) if env else (
                    GEMINI_FREE_MIN_INTERVAL if self.tier == "free" else 0.0)
            except ValueError:
                raise EnhancerUnavailable(f"{GEMINI_MIN_INTERVAL_ENV} must be a number") from None
        self._errors = errors
        # vertexai=False: always the Gemini Developer API. attempts=1: the SDK does not retry,
        # this client owns retries (bounded, with fallback). timeout is in milliseconds.
        self._client = genai.Client(api_key=api_key, vertexai=False, http_options={
            "timeout": int(timeout * 1000), "retry_options": {"attempts": 1}})
        self.model = model
        self.min_interval = max(0.0, float(min_interval))
        self.max_retries = max(0, int(max_retries))
        self.base_delay, self.max_delay = base_delay, max_delay
        self.max_output_tokens = max_output_tokens
        self.thinking_level = thinking_level
        self._sleep, self._clock = sleep, clock
        self._last_request: Optional[float] = None
        self._rate_limited = False
        if self.tier == "free":
            warn_gemini_free_tier()

    def build_params(self, request: EnhanceRequest) -> dict:
        """``generate_content`` keyword arguments (no network)."""
        config: dict[str, Any] = {
            "system_instruction": SYSTEM_PROMPT,
            "response_mime_type": "application/json",
            "response_json_schema": GEMINI_OPS_JSON_SCHEMA,
            "max_output_tokens": self.max_output_tokens,
            "temperature": 0.0,
        }
        if self.thinking_level:
            config["thinking_config"] = {"thinking_level": self.thinking_level}
        return {"model": self.model, "contents": request.user_content(), "config": config}

    def _pace(self) -> None:
        if self._last_request is not None and self.min_interval > 0:
            wait = self._last_request + self.min_interval - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last_request = self._clock()

    def _backoff(self, attempt: int, hint: Optional[float]) -> float:
        delay = self.base_delay * (2 ** attempt)
        delay = min(self.max_delay, delay + random.uniform(0, self.base_delay))
        return max(delay, hint) if hint is not None else delay

    def _call(self, params: dict) -> Any:
        """One request with bounded retries. Raises EnhancerError (never with the key)."""
        api_error = self._errors.APIError
        for attempt in range(self.max_retries + 1):
            self._pace()
            try:
                return self._client.models.generate_content(**params)
            except api_error as exc:
                code = getattr(exc, "code", None)
                status = getattr(exc, "status", None)
                if code not in _GEMINI_RETRY_STATUS:
                    raise EnhancerError(f"API error {code} {status or ''}".strip()) from None
                hint = _retry_after_seconds(exc)
                if attempt >= self.max_retries or (hint is not None and hint > self.max_delay):
                    if code == 429:
                        self._rate_limited = True
                        raise EnhancerError(
                            f"rate limited (429 {status or 'RESOURCE_EXHAUSTED'}) after "
                            f"{attempt + 1} attempts; skipping further Gemini requests in this "
                            "run") from None
                    raise EnhancerError(f"API error {code} {status or ''} after "
                                        f"{attempt + 1} attempts".strip()) from None
                delay = self._backoff(attempt, hint)
                log.info("enhance: Gemini %s, retrying in %.1fs (attempt %d of %d)",
                         code, delay, attempt + 2, self.max_retries + 1)
                self._sleep(delay)
            except Exception as exc:  # noqa: BLE001 - timeouts, connection errors (httpx)
                # Only the type name: SDK / transport messages are not echoed into warnings.
                raise EnhancerError(f"request failed: {type(exc).__name__}") from None
        raise EnhancerError("retries exhausted")  # pragma: no cover - loop always returns/raises

    def propose(self, request: EnhanceRequest) -> ClientResponse:
        if self._rate_limited:
            raise EnhancerError("Gemini rate limit persisted earlier in this run; not called")
        response = self._call(self.build_params(request))
        u = getattr(response, "usage_metadata", None)
        prompt = (getattr(u, "prompt_token_count", 0) or 0) if u is not None else 0
        cached = (getattr(u, "cached_content_token_count", 0) or 0) if u is not None else 0
        out = ((getattr(u, "candidates_token_count", 0) or 0)
               + (getattr(u, "thoughts_token_count", 0) or 0)) if u is not None else 0
        # prompt_token_count includes cached tokens; thinking tokens are billed as output.
        usage = Usage(requests=1, input_tokens=max(0, prompt - cached), output_tokens=out,
                      cache_read_input_tokens=cached)
        if self.tier == "free":
            usage.cost_usd, usage.cost_note = 0.0, "Gemini free tier: no charge"
        else:
            usage.cost_usd = estimate_cost(self.model, usage)
        feedback = getattr(response, "prompt_feedback", None)
        if feedback is not None and getattr(feedback, "block_reason", None):
            raise EnhancerError(f"prompt blocked: {_enum_name(feedback.block_reason)}")
        candidates = getattr(response, "candidates", None) or []
        finish = _enum_name(getattr(candidates[0], "finish_reason", None)) if candidates else None
        if finish not in (None, "STOP", "FINISH_REASON_UNSPECIFIED"):
            raise EnhancerError(f"finish_reason={finish}")
        text = getattr(response, "text", None)
        if not text:
            raise EnhancerError("no text in response")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise EnhancerError("response is not valid JSON") from None
        if not isinstance(data, dict) or not isinstance(data.get("ops"), list):
            raise EnhancerError("response has no 'ops' list")
        return ClientResponse(ops=data["ops"], usage=usage)


def _enum_name(value: Any) -> Optional[str]:
    if value is None:
        return None
    return str(getattr(value, "name", None) or getattr(value, "value", None) or value)


_BULLET_ONLY = re.compile(r"^[•◦▪▫●○■□‣⁃\-–]$")
_BULLET_START = re.compile(r"^[•◦▪▫●○■□‣⁃]\s+\S")
_ORDERED_START = re.compile(r"^(?:\d{1,3}|[a-zA-Z])[.)]\s+\S")
_CAPTION_START = re.compile(r"^(?:Figure|Fig\.|Table|Plate)\s+\d+", re.IGNORECASE)
_PAGE_NUMBER = re.compile(r"^(?:page\s+)?\d{1,4}$", re.IGNORECASE)
_TERMINAL = ".!?:;…"


class SimulatedEnhancerClient:
    """Deterministic, offline client for tests and ``./dev score --enhance simulated``.

    * ``canned``: ``ops`` is a list of raw ops (returned for every chunk) or a callable
      ``EnhanceRequest -> list``; ``raise_error`` makes every call raise.
    * ``heuristic`` (default): proposes ops from simple rules over the request payload only.

    Token usage is an ESTIMATE (~4 chars per token, system prompt "cached" after the first
    call) so the usage path is exercised; cost is None (no price for a simulated model).
    """

    def __init__(self, mode: Literal["heuristic", "canned"] = "heuristic",
                 ops: Union[None, list, Callable[[EnhanceRequest], list]] = None,
                 raise_error: Optional[Exception] = None):
        if mode not in ("heuristic", "canned"):
            raise ValueError(f"unknown simulated mode {mode!r}")
        self.mode = mode
        self.model = f"simulated-{mode}"
        self._ops = ops
        self._raise = raise_error
        self.calls: list[EnhanceRequest] = []

    def propose(self, request: EnhanceRequest) -> ClientResponse:
        self.calls.append(request)
        if self._raise is not None:
            raise self._raise
        if self.mode == "canned":
            ops = self._ops(request) if callable(self._ops) else list(self._ops or [])
        else:
            ops = _heuristic_ops(request)
        sys_tokens = len(SYSTEM_PROMPT) // 4
        first = len(self.calls) == 1
        usage = Usage(requests=1, input_tokens=len(request.user_content()) // 4,
                      output_tokens=len(json.dumps({"ops": ops})) // 4,
                      cache_creation_input_tokens=sys_tokens if first else 0,
                      cache_read_input_tokens=0 if first else sys_tokens,
                      cost_usd=None, estimated=True)
        return ClientResponse(ops=ops, usage=usage)


def _plain(text: str) -> str:
    return text.replace("*", "").strip()


def _ends_terminal(text: str) -> bool:
    t = _plain(text).rstrip("\"'”’)]")
    return bool(t) and t[-1] in _TERMINAL


def _heuristic_ops(req: EnhanceRequest) -> list[dict]:
    rows = list(req.blocks)
    body = req.meta.get("body_size") or 0.0
    large = list(req.meta.get("larger_sizes") or [])
    core = range(req.core_start, req.core_end)
    ops: list[dict] = []
    kind: dict[int, str] = {r["i"]: r["kind"] for r in rows}
    level: dict[int, Optional[int]] = {r["i"]: r.get("level") for r in rows}
    by_i = {r["i"]: r for r in rows}

    def same_size(x: dict, y: dict) -> bool:
        return abs((x.get("size") or 0) - (y.get("size") or 0)) < 0.6

    # Furniture: bare page numbers, or short texts repeated on several pages of the window.
    seen: dict[str, set] = {}
    for r in rows:
        key = re.sub(r"\d+", "#", _plain(r["text"]).lower())
        if key and len(key.split()) <= 12:
            seen.setdefault(key, set()).add(r["page"])
    dropped = set()
    for r in rows:
        if r["i"] not in core or r["kind"] == "image":
            continue
        key = re.sub(r"\d+", "#", _plain(r["text"]).lower())
        if _PAGE_NUMBER.match(_plain(r["text"])) or (key and len(seen.get(key, ())) >= 3):
            ops.append({"op": "drop_furniture", "i": r["i"]})
            dropped.add(r["i"])

    # Kinds.
    list_run_id: Optional[int] = None
    next_list = 9000 + req.chunk_index * 100
    for r in rows:
        i, text, plain = r["i"], r["text"], _plain(r["text"])
        if i not in core or r["kind"] == "image" or i in dropped:
            list_run_id = None if r["kind"] != "list_item" else list_run_id
            continue
        words = plain.split()
        size = r.get("size") or 0.0
        new_kind, new_level = None, None
        if r["kind"] == "heading" and len(words) > 20:
            new_kind = "paragraph"
        elif r["kind"] == "paragraph":
            if _BULLET_ONLY.match(plain) or _BULLET_START.match(plain) or _ORDERED_START.match(plain):
                new_kind = "list_item"
            elif _CAPTION_START.match(plain) and len(words) <= 40:
                new_kind = "caption"
            elif body and 0 < len(words) <= 15 and not _ends_terminal(text):
                rounded = round(size, 1)
                if rounded in large:
                    new_kind, new_level = "heading", min(6, large.index(rounded) + 1)
                elif (abs(size - body) < 0.6 and _WRAPPED_EMPHASIS.match(text.strip())
                      and text.strip().startswith("**")):
                    new_kind, new_level = "heading", min(6, len(large) + 1)
        if new_kind:
            ops.append({"op": "set_kind", "i": i, "kind": new_kind, "level": new_level})
            kind[i], level[i] = new_kind, new_level
        if kind[i] == "list_item" and r["kind"] != "list_item":
            ordered = bool(_ORDERED_START.match(plain))
            if list_run_id is None:
                list_run_id, next_list = next_list, next_list + 1
            ops.append({"op": "set_list", "i": i, "ordered": ordered, "list_id": list_run_id,
                        "depth": 0})
        elif kind[i] != "list_item":
            prev = by_i.get(i - 1)
            after_bullet = prev is not None and bool(_BULLET_ONLY.match(_plain(prev["text"])))
            continuation = kind[i] == "paragraph" and plain[:1].islower()
            if not (after_bullet or continuation):
                list_run_id = None

    # Merges between neighbours (a owned by this chunk).
    for r in rows:
        a = r["i"]
        b = a + 1
        if a not in core or b not in by_i or a in dropped or b in dropped:
            continue
        nb = by_i[b]
        ka, kb = kind[a], kind[b]
        ta, tb = _plain(r["text"]), _plain(nb["text"])
        if not ta or not tb or "image" in (ka, kb):
            continue
        starts_item = bool(_BULLET_ONLY.match(tb) or _BULLET_START.match(tb) or _ORDERED_START.match(tb))
        if ka == "list_item" and _BULLET_ONLY.match(ta) and kb == "paragraph" and not starts_item:
            ops.append({"op": "merge", "a": a, "b": b})
            continue
        if starts_item or not same_size(r, nb) or _ends_terminal(r["text"]):
            continue
        lower = tb[0].isalpha() and tb[0].islower()
        if ka == "paragraph" and kb == "paragraph" and (lower or len(ta.split()) >= 8):
            ops.append({"op": "merge", "a": a, "b": b})
        elif ka == "list_item" and kb == "paragraph" and lower:
            ops.append({"op": "merge", "a": a, "b": b})
        elif ka == "heading" and kb == "heading" and level[a] == level[b]:
            ops.append({"op": "merge", "a": a, "b": b})
        elif ka == "caption" and kb in ("caption", "paragraph") and lower:
            ops.append({"op": "merge", "a": a, "b": b})
    return ops


# --------------------------------------------------------------------------- factory

ENHANCE_MODES = ("none", "simulated", "anthropic", "gemini")


def build_enhancer(mode: str, *, model: Optional[str] = None,
                   options: Optional[EnhanceOptions] = None) -> Optional[Enhancer]:
    """"none" -> None (no data leaves the machine); "simulated"; "anthropic" or "gemini"
    (opt-in, need an API key and the optional SDK; raise EnhancerUnavailable otherwise).
    "gemini" on the free tier (CODEX_GEMINI_TIER unset or "free") prints a privacy warning."""
    if mode == "none":
        return None
    if mode == "simulated":
        return Enhancer(SimulatedEnhancerClient("heuristic"), options)
    if mode == "anthropic":
        return Enhancer(AnthropicEnhancerClient(model or DEFAULT_MODEL), options)
    if mode == "gemini":
        return Enhancer(GeminiEnhancerClient(model or GEMINI_DEFAULT_MODEL), options)
    raise ValueError(f"unknown enhance mode {mode!r}; expected one of {ENHANCE_MODES}")
