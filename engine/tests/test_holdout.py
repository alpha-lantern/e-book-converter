"""Tests for the holdout set (engine/gold/holdout) and the scorer's ``--set`` option.

Like test_scoring.py, these do NOT assert parser quality thresholds.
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
HOLDOUT = GOLD / "holdout"
ALLOWED = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "image", "caption", "table", "code", "quote"}


def _load_generator():
    spec = importlib.util.spec_from_file_location("codex_holdout_generate", HOLDOUT / "generate.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, module)
    spec.loader.exec_module(module)
    return module


def _index():
    return json.loads((HOLDOUT / "index.json").read_text(encoding="utf-8"))


def test_holdout_index_is_well_formed():
    index = _index()
    assert index["format_version"] == 1
    docs = index["documents"]
    assert len(docs) == 12
    ids = [d["id"] for d in docs]
    assert len(set(ids)) == len(ids)
    gold_ids = {d["id"] for d in scoring.load_index(GOLD, include_private=False)}
    assert not gold_ids & set(ids), "holdout ids must not clash with gold ids"
    for d in docs:
        assert set(d) == {"id", "kind", "pdf", "expected", "status", "description"}
        assert d["kind"] == "synthetic" and d["status"] == "labelled"
        assert d["pdf"] == f"pdfs/{d['id']}.pdf"
        assert d["expected"] == f"expected/{d['id']}.json"
        assert (HOLDOUT / d["pdf"]).is_file()
        assert (HOLDOUT / d["expected"]).is_file()


@pytest.mark.parametrize("entry", _index()["documents"], ids=lambda e: e["id"])
def test_holdout_expected_file_validates(entry):
    doc = json.loads((HOLDOUT / entry["expected"]).read_text(encoding="utf-8"))
    assert doc["format_version"] == 1
    assert doc["id"] == entry["id"]
    assert doc["pdf"] == entry["pdf"]
    assert doc["description"] and doc["notes"]
    with fitz.open(HOLDOUT / entry["pdf"]) as pdf:
        assert doc["pages"] == pdf.page_count
        assert 1 <= pdf.page_count <= 3
    assert doc["blocks"]
    for b in doc["blocks"]:
        assert set(b) == {"type", "text"}
        assert b["type"] in ALLOWED
        if b["type"] == "image":
            assert b["text"] == ""
        else:
            assert b["text"].strip() == b["text"] and b["text"]
            assert "|" not in b["text"] and "­" not in b["text"] and "*" not in b["text"]
            # Expected text is already normalized (N1-N4 are no-ops on it).
            assert scoring.normalize_text(b["text"]) == b["text"]


def test_holdout_generator_is_deterministic_and_committed_files_are_current(tmp_path):
    gen = _load_generator()
    first, second = tmp_path / "a", tmp_path / "b"
    gen.generate(first)
    gen.generate(second)
    files = sorted(p.relative_to(first) for p in first.rglob("*") if p.is_file())
    assert files == sorted(p.relative_to(second) for p in second.rglob("*") if p.is_file())
    assert len([f for f in files if f.suffix == ".pdf"]) == 12
    for rel in files:
        assert (first / rel).read_bytes() == (second / rel).read_bytes(), rel
        # The committed holdout set must be what the generator produces today.
        assert (first / rel).read_bytes() == (HOLDOUT / rel).read_bytes(), f"stale: {rel}"


def test_holdout_pdfs_are_allowlisted_in_git():
    if shutil.which("git") is None:
        pytest.skip("git not available")
    pdfs = [str(HOLDOUT / d["pdf"]) for d in _index()["documents"]]
    res = subprocess.run(["git", "check-ignore", "--no-index", *pdfs], cwd=HOLDOUT,
                         capture_output=True, text=True)
    if res.returncode == 128:
        pytest.skip("not a git checkout")
    assert res.stdout.strip() == "", f"ignored by git: {res.stdout}"


def test_set_dir():
    assert scoring.set_dir(GOLD, "gold") == GOLD
    assert scoring.set_dir(GOLD, "holdout") == HOLDOUT
    with pytest.raises(ValueError):
        scoring.set_dir(GOLD, "nope")


def test_run_holdout_set_scores_one_doc():
    report = scoring.run(GOLD, ["ho07_drop_cap"], doc_set="holdout")
    (doc,) = report["documents"]
    assert doc["outcome"] == "converted"
    assert 0.0 <= doc["metrics"]["text"]["f1"] <= 1.0
    assert report["aggregate"]["labelled_scored"] == 1


def test_default_run_does_not_include_holdout_docs():
    ids = {e["id"] for e in scoring.load_index(GOLD, include_private=False)}
    assert not any(i.startswith("ho") and i[2:4].isdigit() for i in ids)


def test_holdout_set_never_discovers_private_docs(tmp_path):
    (tmp_path / "index.json").write_text(json.dumps({"documents": []}))
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "secret.pdf").write_bytes(b"%PDF-fake")
    holdout = tmp_path / "holdout"
    holdout.mkdir()
    (holdout / "index.json").write_text(json.dumps({"documents": []}))
    (holdout / "private").mkdir()
    (holdout / "private" / "other.pdf").write_bytes(b"%PDF-fake")

    def never(_):
        raise AssertionError("nothing should be converted")

    assert scoring.run(tmp_path, converter=never, doc_set="holdout")["documents"] == []
    def fail(_):
        raise RuntimeError("fake pdf")

    gold_docs = scoring.run(tmp_path, converter=fail)["documents"]
    assert [d["id"] for d in gold_docs] == ["secret"]


def test_cli_set_holdout(capsys):
    assert scoring.main(["--set", "holdout", "--doc", "ho09_numbered_headings"]) == 0
    out = capsys.readouterr().out
    assert "set: holdout" in out and "ho09_numbered_headings" in out
    assert scoring.main(["--set", "holdout", "--doc", "ho09_numbered_headings", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["set"] == "holdout"
    assert [d["id"] for d in report["documents"]] == ["ho09_numbered_headings"]
