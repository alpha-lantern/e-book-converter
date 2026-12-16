"""
Gold-set scoring harness for the Codex parser.

Compares parser output (or any other producer of ordered ``{"type", "text"}`` blocks,
e.g. a future AI enhancer pass) against hand-specified ground truth in ``engine/gold``.
See ``engine/gold/README.md`` for the ground-truth format and metric definitions.

Run:  ./dev score [--json] [--doc ID ...] [--no-private] [--set {gold,holdout,holdout_ocr}]
                  [--pipeline {v1,v2}] [--enhance {none,simulated,anthropic,gemini}]
  or  PYTHONPATH=engine python -m codex_engine.scoring [--json]
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable, Optional

GOLD_DIR = Path(__file__).resolve().parent.parent / "gold"
# Local-only folder for client / third-party PDFs. Ignored by git as a whole (only its README is
# committed); see engine/gold/private/README.md.
PRIVATE_DIR = "private"
# Document sets. "gold" is the gold set itself; "holdout" is a harder set in <gold>/holdout/
# that parser authors do not tune against (scored by the orchestrator at phase end);
# "holdout_ocr" (<gold>/holdout_ocr/) is the blind OCR set of image-only and outlined pages.
SETS = ("gold", "holdout", "holdout_ocr")
HOLDOUT_SUBDIR = "holdout"
SET_SUBDIRS = {"holdout": HOLDOUT_SUBDIR, "holdout_ocr": "holdout_ocr"}

HEADING_TYPES = ("h1", "h2", "h3", "h4", "h5", "h6")
LIST_TYPES = ("li",)
IMAGE_TYPES = ("image",)

# --------------------------------------------------------------------------- normalization
# These rules are the single source of truth; engine/gold/README.md documents them.

_LIGATURES = str.maketrans({
    "ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl",
    "ﬅ": "st", "ﬆ": "st",
})
_INVISIBLE = re.compile("[­​‌‍⁠﻿]")
_WHITESPACE = re.compile(r"\s+")
# Leading list marker: a bullet glyph, or a 1-3 digit ordinal followed by "." or ")".
_LIST_MARKER = re.compile(r"^(?:[•◦▪▫●○■□‣⁃\-]|\d{1,3}[.)])\s+")


def normalize_text(text: str) -> str:
    """Normalize a string for comparison (rules N1-N5 in the gold README)."""
    text = unicodedata.normalize("NFC", text or "")          # N1 unicode NFC
    text = text.translate(_LIGATURES)                          # N2 expand ligatures
    text = _INVISIBLE.sub("", text)                            # N2 drop soft hyphen / zero-width
    text = text.replace("*", "")                               # N3 drop markdown emphasis markers
    text = _WHITESPACE.sub(" ", text).strip()                  # N4 collapse whitespace
    return text


def normalize_block_text(text: str) -> str:
    """normalize_text plus N5: strip one leading list marker."""
    return _LIST_MARKER.sub("", normalize_text(text), count=1)


def tokens(text: str) -> list[str]:
    t = normalize_block_text(text)
    return t.split(" ") if t else []


def _manifest_warnings(manifest: Any) -> list[str]:
    """The manifest's ``meta.warnings`` (model or dumped dict); [] when absent."""
    meta = manifest.get("meta") if isinstance(manifest, dict) else getattr(manifest, "meta", None)
    if meta is None:
        return []
    warnings = meta.get("warnings") if isinstance(meta, dict) else getattr(meta, "warnings", None)
    return [str(w) for w in (warnings or [])]


def blocks_from_manifest(manifest: Any) -> list[dict[str, str]]:
    """Convert a CodexManifest (model or dumped dict) into scorer blocks."""
    raw = manifest.get("blocks", []) if isinstance(manifest, dict) else manifest.blocks
    out = []
    for b in raw:
        if isinstance(b, dict):
            btype, content = b.get("type"), b.get("content", "")
        else:
            btype, content = b.type, b.content
        btype = getattr(btype, "value", btype)
        out.append({"type": str(btype), "text": content or ""})
    return out


# --------------------------------------------------------------------------- helpers

def _prf(tp: int, n_pred: int, n_gold: int) -> dict[str, float]:
    """Precision/recall/F1. Empty denominators: 1.0 if both sides are empty, else 0.0."""
    if n_pred == 0 and n_gold == 0:
        return {"precision": 1.0, "recall": 1.0, "f1": 1.0}
    p = tp / n_pred if n_pred else 0.0
    r = tp / n_gold if n_gold else 0.0
    f = 2 * p * r / (p + r) if (p + r) else 0.0
    return {"precision": p, "recall": r, "f1": f}


def _stream(blocks: list[dict]) -> tuple[list[str], set[int], list[tuple[int, int]]]:
    """Token stream of all text blocks, set of block-start indices (>0), and block spans."""
    stream: list[str] = []
    starts: set[int] = set()
    spans: list[tuple[int, int]] = []
    for b in blocks:
        toks = tokens(b.get("text", ""))
        if not toks:
            spans.append((len(stream), len(stream)))
            continue
        if stream:
            starts.add(len(stream))
        spans.append((len(stream), len(stream) + len(toks)))
        stream.extend(toks)
    return stream, starts, spans


def _align(a: list[str], b: list[str]) -> dict[int, int]:
    """Order-preserving token alignment a->b (difflib, junk heuristic disabled)."""
    sm = SequenceMatcher(None, a, b, autojunk=False)
    mapping: dict[int, int] = {}
    for i, j, n in sm.get_matching_blocks():
        for k in range(n):
            mapping[i + k] = j + k
    return mapping


# --------------------------------------------------------------------------- metrics

def text_fidelity(expected: list[dict], output: list[dict], examples: int = 8) -> dict:
    """Word-multiset precision/recall/F1 of normalized text (order-insensitive).

    recall    = share of expected words present in output  (dropped text lowers it)
    precision = share of output words present in expected  (invented/extra text lowers it)
    """
    exp = Counter(t for b in expected for t in tokens(b.get("text", "")))
    out = Counter(t for b in output for t in tokens(b.get("text", "")))
    tp = sum((exp & out).values())
    res = _prf(tp, sum(out.values()), sum(exp.values()))
    missing = exp - out
    extra = out - exp
    res.update({
        "expected_words": sum(exp.values()),
        "output_words": sum(out.values()),
        "missing_words": sum(missing.values()),
        "extra_words": sum(extra.values()),
        "missing_examples": [w for w, _ in missing.most_common(examples)],
        "extra_examples": [w for w, _ in extra.most_common(examples)],
    })
    return res


def segmentation(expected: list[dict], output: list[dict]) -> dict:
    """Block-boundary precision/recall/F1 over the aligned normalized token stream.

    A boundary is the index of the first token of a block (excluding the first block).
    Output tokens are aligned to expected tokens in order; only boundaries that fall on
    aligned tokens are scored (text errors are fidelity's job, not segmentation's).
    """
    e_tok, e_starts, _ = _stream(expected)
    o_tok, o_starts, _ = _stream(output)
    o2e = {j: i for i, j in _align(e_tok, o_tok).items()}
    aligned_e = set(o2e.values())
    pred = {o2e[j] for j in o_starts if j in o2e} - {0}
    gold = {i for i in e_starts if i in aligned_e}
    tp = len(pred & gold)
    res = _prf(tp, len(pred), len(gold))
    res.update({
        "gold_boundaries": len(e_starts),
        "scored_gold_boundaries": len(gold),
        "predicted_boundaries": len(pred),
        "aligned_token_share": (len(aligned_e) / len(e_tok)) if e_tok else 1.0,
    })
    return res


def typed_blocks(expected: list[dict], output: list[dict], types: Iterable[str],
                 compare_text: bool = True) -> dict:
    """Precision/recall/F1 of blocks of the given types.

    A true positive is a one-to-one match between an expected and an output block with
    the same type (so heading level must match) and identical normalized text.
    ``type_agnostic_recall`` also counts matches where the text matches and the output
    block is any of ``types`` but at the wrong level.
    """
    types = set(types)

    def key(b):
        return normalize_block_text(b.get("text", "")) if compare_text else ""

    exp = [b for b in expected if b.get("type") in types]
    out = [b for b in output if b.get("type") in types]
    pool = Counter((b["type"], key(b)) for b in out)
    loose_pool = Counter(key(b) for b in out)
    tp = loose = 0
    for b in exp:
        k = (b["type"], key(b))
        if pool[k] > 0:
            pool[k] -= 1
            tp += 1
        if loose_pool[key(b)] > 0:
            loose_pool[key(b)] -= 1
            loose += 1
    res = _prf(tp, len(out), len(exp))
    res.update({
        "expected": len(exp),
        "output": len(out),
        "matched": tp,
        "type_agnostic_recall": (loose / len(exp)) if exp else 1.0,
    })
    return res


def _ngram_index(stream: list[str], n: int) -> dict[tuple, list[int]]:
    idx: dict[tuple, list[int]] = defaultdict(list)
    for i in range(len(stream) - n + 1):
        idx[tuple(stream[i:i + n])].append(i)
    return idx


def reading_order(expected: list[dict], output: list[dict], n: int = 4) -> dict:
    """Pairwise order agreement of expected blocks located in the output.

    Each expected text block is located in the output token stream through its word
    n-grams (n = min(4, block length)) that occur exactly once in the expected stream and
    exactly once in the output stream; its position is the median output index of those
    anchors. Score = (concordant pairs + 0.5 * tied pairs) / all pairs, i.e. the share of
    block pairs whose relative order is preserved (= (Kendall tau-a + 1) / 2 without ties).
    Returns score None when fewer than two blocks can be located.
    """
    e_tok, _, spans = _stream(expected)
    o_tok, _, _ = _stream(output)
    cache: dict[int, tuple[dict, dict]] = {}
    located: list[tuple[int, float]] = []
    text_blocks = 0
    for bi, (s, e) in enumerate(spans):
        length = e - s
        if length == 0:
            continue
        text_blocks += 1
        k = min(n, length)
        if k not in cache:
            cache[k] = (_ngram_index(e_tok, k), _ngram_index(o_tok, k))
        e_idx, o_idx = cache[k]
        positions = []
        for i in range(s, e - k + 1):
            g = tuple(e_tok[i:i + k])
            if len(e_idx.get(g, ())) == 1 and len(o_idx.get(g, ())) == 1:
                positions.append(o_idx[g][0])
        if positions:
            located.append((bi, statistics.median(positions)))
    pairs = concordant = ties = 0
    for a in range(len(located)):
        for b in range(a + 1, len(located)):
            pairs += 1
            pa, pb = located[a][1], located[b][1]
            if pa < pb:
                concordant += 1
            elif pa == pb:
                ties += 1
    score = (concordant + 0.5 * ties) / pairs if pairs else None
    return {
        "score": score,
        "located_blocks": len(located),
        "text_blocks": text_blocks,
        "pairs": pairs,
        "discordant_pairs": pairs - concordant - ties,
    }


def score_document(expected: list[dict], output: list[dict]) -> dict:
    """All metrics for one document. ``expected``/``output`` are lists of {type, text}."""
    return {
        "text": text_fidelity(expected, output),
        "segmentation": segmentation(expected, output),
        "headings": typed_blocks(expected, output, HEADING_TYPES),
        "lists": typed_blocks(expected, output, LIST_TYPES),
        "images": typed_blocks(expected, output, IMAGE_TYPES, compare_text=False),
        "order": reading_order(expected, output),
    }


def sanity(output: list[dict], raw_text: Optional[str] = None,
           warnings: Optional[Iterable[str]] = None) -> dict:
    """Label-free checks usable on any document (including unlabelled ones).

    ``warnings``: the manifest's warnings. When they say OCR was used (``ocr_used``), an
    empty text layer is expected and not flagged.
    """
    counts = Counter(b.get("type") for b in output)
    p_words = [len(tokens(b.get("text", ""))) for b in output if b.get("type") == "p"]
    n = len(output)
    headings = sum(counts[t] for t in HEADING_TYPES)
    res: dict[str, Any] = {
        "blocks": n,
        "block_types": dict(sorted(counts.items())),
        "empty_text_blocks": sum(1 for b in output
                                 if b.get("type") not in IMAGE_TYPES and not tokens(b.get("text", ""))),
        "median_words_per_p": statistics.median(p_words) if p_words else 0,
        "heading_share": headings / n if n else 0.0,
    }
    flags = []
    if n == 0:
        flags.append("no_blocks")
    if p_words and res["median_words_per_p"] < 12:
        flags.append("short_paragraphs(line-per-block?)")
    if n and res["heading_share"] > 0.3:
        flags.append("heading_share>30%")
    ocr_used = any(str(w).startswith("ocr_used") for w in (warnings or ()))
    if raw_text is not None and not tokens(raw_text):
        if not ocr_used:
            flags.append("no_text_layer(needs OCR?)")
    elif raw_text is not None:
        # One pseudo-block per raw line so leading list markers are stripped on both sides.
        raw_blocks = [{"type": "p", "text": line} for line in raw_text.splitlines()]
        raw_fid = text_fidelity(raw_blocks, output)
        res["raw_text_recall"] = raw_fid["recall"]
        res["raw_text_precision"] = raw_fid["precision"]
        if raw_fid["recall"] < 0.98:
            flags.append("raw_text_recall<98%")
    res["flags"] = flags
    return res


# --------------------------------------------------------------------------- runner

def _raw_text(pdf_path: Path) -> str:
    import fitz
    with fitz.open(pdf_path) as doc:
        return "\n".join(page.get_text("text") for page in doc)


def discover_private(gold_dir: Path = GOLD_DIR) -> list[dict]:
    """Index entries for every ``<gold_dir>/private/*.pdf`` (never committed).

    Expectations are read from ``private/expected/<stem>.json`` when present; otherwise the
    document is scored on sanity checks only, like an unlabelled committed document.
    """
    private = gold_dir / PRIVATE_DIR
    if not private.is_dir():
        return []
    entries = []
    for pdf in sorted(private.glob("*.pdf")):
        expected = private / "expected" / f"{pdf.stem}.json"
        has_expected = expected.is_file()
        entries.append({
            "id": pdf.stem,
            "kind": "private",
            "pdf": f"{PRIVATE_DIR}/{pdf.name}",
            "expected": f"{PRIVATE_DIR}/expected/{pdf.stem}.json" if has_expected else None,
            "status": "labelled" if has_expected else "awaiting human labelling",
            "description": "Private local document (engine/gold/private/, not committed).",
        })
    return entries


def load_index(gold_dir: Path = GOLD_DIR, include_private: bool = True) -> list[dict]:
    """Committed ``index.json`` entries, plus auto-discovered private documents."""
    entries = json.loads((gold_dir / "index.json").read_text(encoding="utf-8"))["documents"]
    if include_private:
        taken = {e["id"] for e in entries}
        for entry in discover_private(gold_dir):
            if entry["id"] in taken:  # never shadow a committed id
                entry["id"] = f"{PRIVATE_DIR}/{entry['id']}"
            taken.add(entry["id"])
            entries.append(entry)
    return entries


def run_document(entry: dict, gold_dir: Path = GOLD_DIR, converter=None) -> dict:
    """Convert one gold document and score it. Never raises for parser failures."""
    pdf = gold_dir / entry["pdf"]
    result: dict[str, Any] = {
        "id": entry["id"], "kind": entry.get("kind"), "status": entry.get("status"),
        "pdf": entry["pdf"],
    }
    if not pdf.exists():
        result["outcome"] = "missing_pdf"
        return result
    if converter is None:
        from .main import convert as converter
    try:
        manifest = converter(pdf)
        output = blocks_from_manifest(manifest)
    except Exception as exc:  # report, don't gate
        result["outcome"] = "crash"
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    result["outcome"] = "converted"
    result["sanity"] = sanity(output, _raw_text(pdf), _manifest_warnings(manifest))
    if entry.get("expected"):
        exp_doc = json.loads((gold_dir / entry["expected"]).read_text(encoding="utf-8"))
        expected = exp_doc["blocks"]
        result["expected_blocks"] = len(expected)
        result["metrics"] = score_document(expected, output)
    return result


AGG_KEYS = {
    "text_f1": ("text", "f1"),
    "text_recall": ("text", "recall"),
    "text_precision": ("text", "precision"),
    "segmentation_f1": ("segmentation", "f1"),
    "segmentation_precision": ("segmentation", "precision"),
    "segmentation_recall": ("segmentation", "recall"),
    "heading_f1": ("headings", "f1"),
    "list_f1": ("lists", "f1"),
    "image_f1": ("images", "f1"),
    "order": ("order", "score"),
}


def aggregate(results: list[dict]) -> dict:
    """Macro-average (unweighted mean over labelled, converted documents)."""
    scored = [r for r in results if "metrics" in r]
    agg: dict[str, Any] = {
        "documents": len(results),
        "labelled_scored": len(scored),
        "converted": sum(1 for r in results if r.get("outcome") == "converted"),
        "crashed": sum(1 for r in results if r.get("outcome") == "crash"),
        "missing_pdf": sum(1 for r in results if r.get("outcome") == "missing_pdf"),
    }
    for name, (group, key) in AGG_KEYS.items():
        # Typed metrics only average over docs that actually contain that type, so a doc
        # without lists does not contribute a vacuous 1.0 to the list score.
        vals = [r["metrics"][group][key] for r in scored
                if r["metrics"][group][key] is not None
                and r["metrics"][group].get("expected", 1) > 0]
        agg[name] = sum(vals) / len(vals) if vals else None
    return agg


def set_dir(gold_dir: Path = GOLD_DIR, doc_set: str = "gold") -> Path:
    """Directory holding ``index.json`` for ``doc_set`` (holdout sets live in subfolders)."""
    if doc_set not in SETS:
        raise ValueError(f"unknown document set {doc_set!r}; expected one of {SETS}")
    return gold_dir / SET_SUBDIRS[doc_set] if doc_set in SET_SUBDIRS else gold_dir


def run(gold_dir: Path = GOLD_DIR, doc_ids: Optional[list[str]] = None, converter=None,
        include_private: bool = True, doc_set: str = "gold") -> dict:
    """Score the gold set, or a holdout set with ``doc_set="holdout"`` / ``"holdout_ocr"``.

    ``aggregate`` covers committed documents only, so the recorded baseline does not depend on
    which private files happen to be on this machine. When private documents with expectations
    were scored, ``aggregate_with_private`` adds the mean over everything. Private documents are
    discovered for the gold set only.
    """
    gold_dir = set_dir(gold_dir, doc_set)
    include_private = include_private and doc_set == "gold"
    entries = load_index(gold_dir, include_private=include_private)
    if doc_ids:
        entries = [e for e in entries if e["id"] in doc_ids]
    results = [run_document(e, gold_dir, converter) for e in entries]
    committed = [r for r in results if r.get("kind") != "private"]
    report: dict[str, Any] = {"documents": results, "aggregate": aggregate(committed)}
    if any("metrics" in r for r in results if r.get("kind") == "private"):
        report["aggregate_with_private"] = aggregate(results)
    return report


# --------------------------------------------------------------------------- reporting

def _f(x: Optional[float]) -> str:
    return "n/a" if x is None else f"{x:.3f}"


def render_table(report: dict) -> str:
    """Plain-text (markdown-compatible) table; stable for diffs and BASELINE.md."""
    hdr = ["doc", "status", "blocks exp/out", "text F1 (R/P)", "seg F1 (P/R)",
           "head F1 (P/R)", "list F1", "img F1", "order", "flags"]
    rows = []
    for r in report["documents"]:
        s = r.get("sanity", {})
        out_blocks = s.get("blocks", "-")
        flags = ", ".join(s.get("flags", []))
        suffix = " (private)" if r.get("kind") == "private" else ""
        if r["outcome"] != "converted":
            rows.append([r["id"], r["outcome"] + suffix, "-", "-", "-", "-", "-", "-", "-",
                         r.get("error", "")])
            continue
        if "metrics" not in r:
            extra = f"raw-text R {_f(s.get('raw_text_recall'))}; types {s.get('block_types')}"
            rows.append([r["id"], "unlabelled" + suffix, f"-/{out_blocks}", "-", "-", "-", "-", "-", "-",
                         "; ".join(x for x in [flags, extra] if x)])
            continue
        m = r["metrics"]
        rows.append([
            r["id"], "scored" + suffix, f"{r['expected_blocks']}/{out_blocks}",
            f"{_f(m['text']['f1'])} ({_f(m['text']['recall'])}/{_f(m['text']['precision'])})",
            f"{_f(m['segmentation']['f1'])} ({_f(m['segmentation']['precision'])}/{_f(m['segmentation']['recall'])})",
            (f"{_f(m['headings']['f1'])} ({_f(m['headings']['precision'])}/{_f(m['headings']['recall'])})"
             if m["headings"]["expected"] else "-"),
            _f(m["lists"]["f1"]) if m["lists"]["expected"] else "-",
            _f(m["images"]["f1"]) if m["images"]["expected"] else "-",
            _f(m["order"]["score"]), flags,
        ])
    means = [("MEAN (labelled)", report["aggregate"])]
    if "aggregate_with_private" in report:
        means.append(("MEAN (incl. private)", report["aggregate_with_private"]))
    for label, a in means:
        rows.append([
            label, f"{a['labelled_scored']} docs", "",
            f"{_f(a['text_f1'])} ({_f(a['text_recall'])}/{_f(a['text_precision'])})",
            f"{_f(a['segmentation_f1'])} ({_f(a['segmentation_precision'])}/{_f(a['segmentation_recall'])})",
            _f(a["heading_f1"]), _f(a["list_f1"]), _f(a["image_f1"]), _f(a["order"]),
            f"crashed {a['crashed']}, missing {a['missing_pdf']}",
        ])
    lines = ["| " + " | ".join(hdr) + " |", "|" + "|".join("---" for _ in hdr) + "|"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="score", description="Score the parser against the gold (or holdout) set.")
    ap.add_argument("--json", action="store_true", help="emit the full machine-readable report")
    ap.add_argument("--doc", action="append", metavar="ID", help="only score this document id (repeatable)")
    ap.add_argument("--gold-dir", type=Path, default=GOLD_DIR, help="gold set directory")
    ap.add_argument("--no-private", action="store_true",
                    help="skip documents auto-discovered in <gold-dir>/private/")
    ap.add_argument("--pipeline", choices=["v1", "v2"], default=None,
                    help="parser pipeline to score (default: $CODEX_PIPELINE or v2)")
    from .pipeline.enhance import ENHANCE_MODES
    ap.add_argument("--enhance", choices=list(ENHANCE_MODES), default="none",
                    help="optional AI enhancer stage (v2 only). 'anthropic' / 'gemini' send block text "
                         "to the Claude / Gemini API (private/ docs too, unless --no-private) and need "
                         "an API key; 'gemini' on the free tier requires --no-private (default: none)")
    ap.add_argument("--set", dest="doc_set", choices=SETS, default="gold",
                    help="document set: gold (default), holdout (<gold-dir>/holdout) or holdout_ocr "
                         "(<gold-dir>/holdout_ocr); holdout sets never include private docs")
    args = ap.parse_args(argv)
    converter = None
    if args.pipeline:
        from functools import partial
        from .main import convert
        converter = partial(convert, pipeline=args.pipeline)
    enhancer = None
    if args.enhance != "none":
        if args.pipeline == "v1":
            ap.error("--enhance needs --pipeline v2")
        from .pipeline import run as run_v2
        from .pipeline.enhance import EnhancerUnavailable, build_enhancer, gemini_tier
        try:
            # Free-tier Gemini data may be used by Google: never send private/ docs there.
            if (args.enhance == "gemini" and not args.no_private and args.doc_set == "gold"
                    and gemini_tier() != "paid"):
                ap.error("--enhance gemini on the free tier may let Google use the text it is sent; "
                         "add --no-private (private/ docs hold client books), or set "
                         "CODEX_GEMINI_TIER=paid when using a paid-tier key")
            enhancer = build_enhancer(args.enhance)
        except EnhancerUnavailable as exc:
            ap.error(f"--enhance {args.enhance}: {exc}")
        args.pipeline = "v2"
        converter = lambda pdf: run_v2(pdf, enhancer=enhancer).manifest  # noqa: E731
    report = run(args.gold_dir, args.doc, converter=converter, include_private=not args.no_private,
                 doc_set=args.doc_set)
    report["pipeline"] = args.pipeline or __import__("codex_engine.main", fromlist=["default_pipeline"]).default_pipeline()
    if enhancer is not None:
        report["enhance"] = {"mode": args.enhance, "model": enhancer.client.model,
                             "usage": enhancer.total_usage.as_dict()}
    if args.doc_set != "gold":
        report["set"] = args.doc_set
    if args.json:
        json.dump(report, sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        print(f"pipeline: {report['pipeline']}")
        if args.doc_set != "gold":
            print(f"set: {args.doc_set}")
        if enhancer is not None:
            print(f"enhance: {args.enhance} ({enhancer.client.model}), usage: {report['enhance']['usage']}")
        print(render_table(report))
        print("\nLegend: text = word-multiset F1 (recall/precision); seg = block-boundary F1 "
              "(precision/recall); head = heading F1 with level (precision/recall); order = share "
              "of block pairs in correct order. See engine/gold/README.md.")
    return 0  # a report, not a gate


if __name__ == "__main__":
    sys.exit(main())
