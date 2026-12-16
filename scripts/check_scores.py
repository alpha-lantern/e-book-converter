#!/usr/bin/env python3
"""Quality gate: score the parser on the gold / holdout sets and fail on regressions.

Runs the scorer (codex_engine.scoring) in-process for each requested set, without private
documents, and compares the MEAN (labelled) metrics with the minimums in ONE committed file,
engine/gold/thresholds.json. Exits 1 with a table of failures when any metric is below its
minimum (or missing), or when a document crashed or its PDF is missing.

Usage (from the repo root):
    PYTHONPATH=engine venv/bin/python scripts/check_scores.py                  # gold + holdout, v2
    PYTHONPATH=engine venv/bin/python scripts/check_scores.py --set holdout
    PYTHONPATH=engine venv/bin/python scripts/check_scores.py --set gold --pipeline v2

Thresholds sit slightly below the current results, so improvements pass and regressions fail.
When the parser gets better, raise them in thresholds.json in the same change.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "engine"))

THRESHOLDS = REPO_ROOT / "engine" / "gold" / "thresholds.json"
SETS = ("gold", "holdout", "holdout_ocr")
DEFAULT_SETS = ("gold", "holdout")  # holdout_ocr needs Tesseract: CI ocr job
PIPELINES = ("v1", "v2")


def load_thresholds(path: Path = THRESHOLDS) -> dict[str, Any]:
    """Read and validate the thresholds file: every per-set minimum is a number in [0, 1]
    and at least the acceptance target for that metric (when one is given)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    targets = data.get("acceptance_targets", {})
    sets = data.get("sets")
    if not isinstance(sets, dict) or not sets:
        raise ValueError(f"{path}: 'sets' must map set names to metric minimums")
    for name, minimums in sets.items():
        if not isinstance(minimums, dict) or not minimums:
            raise ValueError(f"{path}: set {name!r} has no metric minimums")
        for metric, value in minimums.items():
            if not isinstance(value, (int, float)) or not 0.0 <= value <= 1.0:
                raise ValueError(f"{path}: {name}.{metric} must be a number in [0, 1]")
            floor = targets.get(metric)
            if floor is not None and value < floor:
                raise ValueError(f"{path}: {name}.{metric} = {value} is below the acceptance "
                                 f"target {floor}")
    return data


def check(aggregate: dict[str, Any], minimums: dict[str, float]) -> list[dict[str, Any]]:
    """Compare one set's MEAN metrics with its minimums. Returns one row per check:
    ``{"metric", "value", "minimum", "ok"}``. Crashed or missing documents always fail."""
    rows = []
    for metric, minimum in minimums.items():
        value = aggregate.get(metric)
        ok = value is not None and value >= minimum
        rows.append({"metric": metric, "value": value, "minimum": minimum, "ok": ok})
    for key in ("crashed", "missing_pdf"):
        count = aggregate.get(key, 0) or 0
        rows.append({"metric": key, "value": count, "minimum": None, "ok": count == 0})
    return rows


def _fmt(value: Optional[float], metric: str) -> str:
    if value is None:
        return "n/a"
    if metric in ("crashed", "missing_pdf"):
        return f"{int(value)} (must be 0)"
    return f"{value:.3f}"


def render(results: dict[str, list[dict[str, Any]]], failures_only: bool = False) -> str:
    """Plain-text table of checks per set (all rows, or failures only)."""
    hdr = ["set", "metric", "value", "minimum", "result"]
    lines = ["| " + " | ".join(hdr) + " |", "|" + "|".join("---" for _ in hdr) + "|"]
    for doc_set, rows in results.items():
        for r in rows:
            if failures_only and r["ok"]:
                continue
            minimum = "-" if r["minimum"] is None else f"{r['minimum']:.3f}"
            lines.append(f"| {doc_set} | {r['metric']} | {_fmt(r['value'], r['metric'])} | {minimum} | "
                         f"{'ok' if r['ok'] else 'FAIL'} |")
    return "\n".join(lines)


def score(doc_set: str, pipeline: str) -> dict[str, Any]:
    """Run the scorer in-process (no private documents) and return the MEAN aggregate."""
    from functools import partial

    from codex_engine import scoring
    from codex_engine.main import convert

    report = scoring.run(converter=partial(convert, pipeline=pipeline), include_private=False,
                         doc_set=doc_set)
    return report["aggregate"]


def main(argv: Optional[list[str]] = None, scorer=score) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--set", dest="sets", action="append", choices=SETS,
                    help="document set to check (repeatable; default: gold and holdout; holdout_ocr needs Tesseract)")
    ap.add_argument("--pipeline", choices=PIPELINES, default="v2", help="parser pipeline (default: v2)")
    ap.add_argument("--thresholds", type=Path, default=THRESHOLDS, help="thresholds JSON file")
    args = ap.parse_args(argv)

    try:
        thresholds = load_thresholds(args.thresholds)
    except (OSError, ValueError) as exc:
        print(f"error: cannot use thresholds: {exc}", file=sys.stderr)
        return 2

    results: dict[str, list[dict[str, Any]]] = {}
    for doc_set in args.sets or list(DEFAULT_SETS):
        minimums = thresholds["sets"].get(doc_set)
        if minimums is None:
            print(f"error: no thresholds for set {doc_set!r} in {args.thresholds}", file=sys.stderr)
            return 2
        results[doc_set] = check(scorer(doc_set, args.pipeline), minimums)

    shown = args.thresholds.resolve()
    shown = shown.relative_to(REPO_ROOT) if shown.is_relative_to(REPO_ROOT) else shown
    print(f"pipeline: {args.pipeline}; thresholds: {shown}")
    print(render(results))
    failed = {s: rows for s, rows in results.items() if not all(r["ok"] for r in rows)}
    if failed:
        n = sum(1 for rows in failed.values() for r in rows if not r["ok"])
        print(f"\nQUALITY GATE FAILED: {n} check(s) below the minimum.")
        print(render(failed, failures_only=True))
        print("\nRun `./dev score --no-private` / `./dev score --set holdout` for per-document detail.")
        return 1
    print("\nQuality gate passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
