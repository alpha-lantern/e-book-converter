#!/usr/bin/env python3
"""Build the reader's committed fixture from a synthetic gold PDF.

The reader's default content (reader/src/fixtures/mock_manifest.json) must never be a real
book: this repository is public. The fixture is therefore generated from a synthetic PDF in
engine/gold/pdfs/ (written by engine/gold/generate.py), converted with the real parser so it
exercises the reader with genuine parser output (headings h1-h3, paragraphs, two pages,
chapters).

Block ids are replaced with deterministic UUIDs so that re-running the script produces a
byte-identical file (no noisy diffs).

Usage (from the repo root):
    PYTHONPATH=engine venv/bin/python scripts/make_reader_fixture.py           # rewrite
    PYTHONPATH=engine venv/bin/python scripts/make_reader_fixture.py --check   # exit 1 if stale

To preview your own PDF in the reader, do NOT edit the committed fixture: use
`./dev parse book.pdf` then `./dev reader`, which writes the gitignored
reader/src/fixtures/local_manifest.json instead.
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "engine"))

from codex_engine.main import convert  # noqa: E402
from codex_engine.models import CodexManifest  # noqa: E402

SOURCE_PDF = REPO_ROOT / "engine" / "gold" / "pdfs" / "a_simple_prose.pdf"
FIXTURE = REPO_ROOT / "reader" / "src" / "fixtures" / "mock_manifest.json"
ID_NAMESPACE = uuid.UUID("6f1c0c2e-6d1a-4c55-9a3e-0c0de7f1c5a1")


def build() -> str:
    manifest = convert(SOURCE_PDF)
    for i, block in enumerate(manifest.blocks):
        block.id = str(uuid.uuid5(ID_NAMESPACE, f"{SOURCE_PDF.stem}:{i}"))
    manifest.meta.title = "Running a Calm Household"
    manifest.meta.author = "Codex Sample (synthetic)"
    manifest.meta.description = (
        "Synthetic sample book generated from engine/gold/pdfs/a_simple_prose.pdf "
        "by scripts/make_reader_fixture.py."
    )
    manifest.meta.seo.title = manifest.meta.title
    manifest.meta.seo.description = "A short synthetic sample book for the Codex reader."
    manifest.meta.seo.keywords = ["sample", "synthetic", "codex"]
    data = manifest.model_dump(mode="json")
    CodexManifest.model_validate(data)  # the fixture must round-trip through the models
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if the fixture is stale")
    args = ap.parse_args(argv)
    text = build()
    if args.check:
        current = FIXTURE.read_text(encoding="utf-8") if FIXTURE.exists() else ""
        if current != text:
            print(f"{FIXTURE.relative_to(REPO_ROOT)} is stale; run scripts/make_reader_fixture.py")
            return 1
        print("reader fixture is up to date")
        return 0
    FIXTURE.write_text(text, encoding="utf-8")
    print(f"wrote {FIXTURE.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
