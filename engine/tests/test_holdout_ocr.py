"""Tests for the OCR holdout set (engine/gold/holdout_ocr) and ``--set holdout_ocr``.

These check the set itself, not parser quality, and never need Tesseract.
"""
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import fitz
import pytest

from codex_engine import scoring

GOLD = Path(__file__).resolve().parent.parent / "gold"
OCR = GOLD / "holdout_ocr"
ALLOWED = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "image", "caption", "table", "code", "quote"}


def _load_generator():
    spec = importlib.util.spec_from_file_location("codex_holdout_ocr_generate", OCR / "generate.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, module)
    spec.loader.exec_module(module)
    return module


def _index():
    return json.loads((OCR / "index.json").read_text(encoding="utf-8"))


def _expected(entry):
    return json.loads((OCR / entry["expected"]).read_text(encoding="utf-8"))


def test_index_is_well_formed():
    index = _index()
    assert index["format_version"] == 1
    assert index["set"] == "holdout_ocr"
    docs = index["documents"]
    assert len(docs) == 8
    ids = [d["id"] for d in docs]
    assert len(set(ids)) == len(ids)
    other = {d["id"] for d in scoring.load_index(GOLD, include_private=False)}
    other |= {d["id"] for d in scoring.load_index(GOLD / "holdout", include_private=False)}
    assert not other & set(ids), "OCR holdout ids must not clash with gold or holdout ids"
    for d in docs:
        assert set(d) == {"id", "kind", "pdf", "expected", "status", "description"}
        assert d["kind"] == "synthetic" and d["status"] == "labelled"
        assert d["pdf"] == f"pdfs/{d['id']}.pdf"
        assert d["expected"] == f"expected/{d['id']}.json"
        assert (OCR / d["pdf"]).is_file()
        assert (OCR / d["expected"]).is_file()


@pytest.mark.parametrize("entry", _index()["documents"], ids=lambda e: e["id"])
def test_expected_file_validates(entry):
    doc = _expected(entry)
    assert doc["format_version"] == 1
    assert doc["id"] == entry["id"]
    assert doc["pdf"] == entry["pdf"]
    assert doc["description"] and doc["notes"]
    with fitz.open(OCR / entry["pdf"]) as pdf:
        assert doc["pages"] == pdf.page_count
        assert 1 <= pdf.page_count <= 2
    assert len(doc["page_modes"]) == doc["pages"]
    assert doc["ocr_pages"], "every OCR holdout document needs at least one page without text"
    assert all(1 <= n <= doc["pages"] for n in doc["ocr_pages"])
    assert doc["blocks"]
    for b in doc["blocks"]:
        assert set(b) == {"type", "text"}
        assert b["type"] in ALLOWED
        if b["type"] == "image":
            assert b["text"] == ""
        else:
            assert b["text"].strip() == b["text"] and b["text"]
            assert "|" not in b["text"] and "­" not in b["text"] and "*" not in b["text"]
            assert scoring.normalize_text(b["text"]) == b["text"]


@pytest.mark.parametrize("entry", _index()["documents"], ids=lambda e: e["id"])
def test_ocr_pages_have_no_text_layer(entry):
    doc = _expected(entry)
    with fitz.open(OCR / entry["pdf"]) as pdf:
        for i, mode in enumerate(doc["page_modes"]):
            page = pdf[i]
            if i + 1 not in doc["ocr_pages"]:
                assert mode == "text"
                assert page.get_text().strip(), f"page {i + 1} should keep its text layer"
                continue
            assert page.get_text().strip() == "", f"page {i + 1} has extractable text"
            assert page.get_fonts() == [], f"page {i + 1} still references a font"
            if mode == "outline":
                assert page.get_images() == []
                assert len(page.get_drawings()) > 50, "outlined glyphs should be vector paths"
            else:
                images = page.get_images()
                assert len(images) == 1 and images[0][-1] == "DCTDecode"
                (rect,) = page.get_image_rects(images[0][0])
                assert abs(rect.width - page.rect.width) < 0.5
                assert abs(rect.height - page.rect.height) < 0.5


def test_generator_is_deterministic_and_committed_files_are_current(tmp_path):
    gen = _load_generator()
    first, second = tmp_path / "a", tmp_path / "b"
    gen.generate(first, quiet=True)
    gen.generate(second, quiet=True)
    files = sorted(p.relative_to(first) for p in first.rglob("*") if p.is_file())
    assert files == sorted(p.relative_to(second) for p in second.rglob("*") if p.is_file())
    assert len([f for f in files if f.suffix == ".pdf"]) == 8
    for rel in files:
        assert (first / rel).read_bytes() == (second / rel).read_bytes(), rel
        # The committed set must be what the generator produces today.
        assert (first / rel).read_bytes() == (OCR / rel).read_bytes(), f"stale: {rel}"


def test_pdfs_are_allowlisted_in_git():
    if shutil.which("git") is None:
        pytest.skip("git not available")
    pdfs = [str(OCR / d["pdf"]) for d in _index()["documents"]]
    res = subprocess.run(["git", "check-ignore", "--no-index", *pdfs], cwd=OCR,
                         capture_output=True, text=True)
    if res.returncode == 128:
        pytest.skip("not a git checkout")
    assert res.stdout.strip() == "", f"ignored by git: {res.stdout}"


def test_set_dir_and_run_use_the_ocr_folder():
    assert scoring.set_dir(GOLD, "holdout_ocr") == OCR
    seen = []

    def fake(pdf):
        seen.append(Path(pdf).name)
        raise RuntimeError("not converting in this test")

    report = scoring.run(GOLD, ["hoc01_clean_prose"], converter=fake, doc_set="holdout_ocr")
    assert [d["id"] for d in report["documents"]] == ["hoc01_clean_prose"]
    assert seen == ["hoc01_clean_prose.pdf"]


def test_existing_sets_are_unchanged():
    assert scoring.SETS[:2] == ("gold", "holdout")
    assert scoring.set_dir(GOLD, "gold") == GOLD
    assert scoring.set_dir(GOLD, "holdout") == GOLD / "holdout"
