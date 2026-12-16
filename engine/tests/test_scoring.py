"""Tests for the gold-set scoring harness (metrics on tiny hand-made inputs + smoke test).

These tests deliberately do NOT assert parser quality thresholds.
"""
import json
from pathlib import Path

import pytest

from codex_engine import scoring
from codex_engine.scoring import (
    normalize_block_text, normalize_text, reading_order, score_document, segmentation,
    text_fidelity, typed_blocks,
)

GOLD = Path(__file__).resolve().parent.parent / "gold"


def B(t, text=""):
    return {"type": t, "text": text}


DOC = [
    B("h1", "A Title"),
    B("p", "The first paragraph has several words in it."),
    B("h2", "Second Section"),
    B("p", "Another paragraph follows with different words entirely."),
    B("li", "Buy bread"),
]


# ------------------------------------------------------------------ normalization

def test_normalize_rules():
    assert normalize_text("  **Bold**   and *it*\n\nok ") == "Bold and it ok"
    assert normalize_text("ﬁne of­fice") == "fine office"  # ligature + soft hyphen
    assert normalize_text("Café") == "Café"  # NFC
    assert normalize_text("a b") == "a b"  # NBSP is whitespace
    assert normalize_block_text("• Buy bread") == "Buy bread"
    assert normalize_block_text("12. Step") == "Step"
    assert normalize_block_text("1990. A year") == "1990. A year"  # >3 digits is content
    assert normalize_text("state-of-the-art") == "state-of-the-art"  # real hyphens kept


# ------------------------------------------------------------------ perfect match

def test_perfect_match_scores_one():
    m = score_document(DOC, [dict(b) for b in DOC])
    assert m["text"]["f1"] == 1.0
    assert m["segmentation"]["f1"] == 1.0
    assert m["headings"]["f1"] == 1.0
    assert m["lists"]["f1"] == 1.0
    assert m["order"]["score"] == 1.0


def test_markdown_and_markers_do_not_hurt():
    out = [B("h1", "**A Title**")] + DOC[1:4] + [B("li", "• Buy bread")]
    m = score_document(DOC, out)
    assert m["text"]["f1"] == 1.0
    assert m["headings"]["f1"] == 1.0


# ------------------------------------------------------------------ text fidelity

def test_text_fidelity_dropped_and_invented_words():
    exp = [B("p", "one two three four")]
    dropped = text_fidelity(exp, [B("p", "one two")])
    assert dropped["recall"] == pytest.approx(0.5)
    assert dropped["precision"] == 1.0
    assert set(dropped["missing_examples"]) == {"three", "four"}

    invented = text_fidelity(exp, [B("p", "one two three four five six seven eight")])
    assert invented["recall"] == 1.0
    assert invented["precision"] == pytest.approx(0.5)


def test_text_fidelity_counts_duplicates_and_hyphen_splits():
    exp = [B("p", "the radiator was the problem")]
    out = [B("p", "the radi-"), B("p", "ator was the problem the")]
    r = text_fidelity(exp, out)
    # missing: radiator; extra: radi-, ator, the(duplicate)
    assert r["missing_words"] == 1
    assert r["extra_words"] == 3
    assert r["recall"] == pytest.approx(4 / 5)


# ------------------------------------------------------------------ segmentation

def test_segmentation_line_per_block_has_full_recall_low_precision():
    exp = [B("p", "a b c d"), B("p", "e f g h")]
    out = [B("p", "a b"), B("p", "c d"), B("p", "e f"), B("p", "g h")]
    s = segmentation(exp, out)
    assert s["recall"] == 1.0
    assert s["precision"] == pytest.approx(1 / 3)  # boundaries at c, e, g; only e is gold


def test_segmentation_merged_paragraphs_have_zero_recall():
    exp = [B("p", "a b"), B("p", "c d")]
    s = segmentation(exp, [B("p", "a b c d")])
    assert s["recall"] == 0.0
    assert s["predicted_boundaries"] == 0


def test_segmentation_ignores_boundaries_on_extra_text():
    exp = [B("p", "a b c"), B("p", "d e f")]
    out = [B("p", "a b c"), B("p", "Page 2"), B("p", "d e f")]
    s = segmentation(exp, out)
    assert s["f1"] == 1.0


# ------------------------------------------------------------------ headings / typed blocks

def test_heading_level_must_match():
    exp = [B("h1", "Title"), B("h2", "Section"), B("p", "body text")]
    out = [B("h1", "Title"), B("h3", "Section"), B("p", "body text")]
    h = typed_blocks(exp, out, scoring.HEADING_TYPES)
    assert h["precision"] == pytest.approx(0.5)
    assert h["recall"] == pytest.approx(0.5)
    assert h["type_agnostic_recall"] == 1.0


def test_heading_split_across_two_blocks_does_not_match():
    exp = [B("h1", "A Practical Guide to Errands")]
    out = [B("h1", "A Practical Guide to"), B("h1", "Errands")]
    h = typed_blocks(exp, out, scoring.HEADING_TYPES)
    assert h["f1"] == 0.0


def test_typed_blocks_empty_conventions():
    assert typed_blocks([B("p", "x")], [B("p", "x")], ["li"])["f1"] == 1.0
    missed = typed_blocks([B("li", "x")], [B("p", "x")], ["li"])
    assert missed["recall"] == 0.0 and missed["precision"] == 0.0


def test_images_compare_type_only():
    exp = [B("image"), B("caption", "Figure 1.")]
    assert typed_blocks(exp, [B("image", "alt")], ["image"], compare_text=False)["f1"] == 1.0


# ------------------------------------------------------------------ reading order

COLUMNS = [
    B("p", "alpha bravo charlie delta echo"),
    B("p", "foxtrot golf hotel india juliet"),
    B("p", "kilo lima mike november oscar"),
    B("p", "papa quebec romeo sierra tango"),
]


def test_reading_order_reversed_is_zero():
    r = reading_order(COLUMNS, list(reversed(COLUMNS)))
    assert r["score"] == 0.0
    assert r["located_blocks"] == 4


def test_reading_order_one_swap():
    out = [COLUMNS[0], COLUMNS[2], COLUMNS[1], COLUMNS[3]]
    r = reading_order(COLUMNS, out)
    assert r["score"] == pytest.approx(5 / 6)  # 1 of 6 pairs discordant
    assert r["discordant_pairs"] == 1


def test_reading_order_tolerates_resegmentation():
    joined = " ".join(b["text"] for b in COLUMNS).split()
    out = [B("p", " ".join(joined[i:i + 3])) for i in range(0, len(joined), 3)]
    assert reading_order(COLUMNS, out)["score"] == 1.0


def test_reading_order_unlocatable_is_none():
    assert reading_order(COLUMNS, [B("p", "nothing in common here")])["score"] is None


# ------------------------------------------------------------------ sanity + runner

def test_sanity_flags_line_per_block_and_missing_text():
    out = [B("p", "short line"), B("p", "another short line")]
    s = scoring.sanity(out, raw_text="short line another short line and a lot of dropped words")
    assert "short_paragraphs(line-per-block?)" in s["flags"]
    assert "raw_text_recall<98%" in s["flags"]
    assert "no_text_layer(needs OCR?)" in scoring.sanity(out, raw_text="")["flags"]


def test_sanity_does_not_flag_missing_text_layer_when_ocr_was_used():
    out = [B("p", "text read with OCR from a scanned page, long enough to be a paragraph")]
    ocr = ["ocr_used: page 1 read with OCR (Tesseract, eng+spa)"]
    assert "no_text_layer(needs OCR?)" not in scoring.sanity(out, raw_text="", warnings=ocr)["flags"]
    other = ["ocr_unavailable: Tesseract OCR is not installed"]
    assert "no_text_layer(needs OCR?)" in scoring.sanity(out, raw_text="", warnings=other)["flags"]
    manifest = {"meta": {"warnings": ocr}, "blocks": []}
    assert scoring._manifest_warnings(manifest) == ocr
    assert scoring._manifest_warnings({"blocks": []}) == []


def test_expected_files_are_well_formed():
    index = scoring.load_index(GOLD, include_private=False)
    allowed = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "image", "caption", "table", "code", "quote"}
    for entry in index:
        if not entry.get("expected"):
            assert entry["status"] == "awaiting human labelling"
            continue
        doc = json.loads((GOLD / entry["expected"]).read_text(encoding="utf-8"))
        assert doc["id"] == entry["id"]
        assert doc["blocks"], entry["id"]
        for b in doc["blocks"]:
            assert set(b) == {"type", "text"}
            assert b["type"] in allowed


def test_smoke_scores_one_synthetic_doc():
    report = scoring.run(GOLD, ["a_simple_prose"])
    (doc,) = report["documents"]
    assert doc["outcome"] == "converted"
    for group in ("text", "segmentation", "headings"):
        assert 0.0 <= doc["metrics"][group]["f1"] <= 1.0
    assert "a_simple_prose" in scoring.render_table(report)


def test_runner_reports_crash_and_missing_pdf(tmp_path):
    (tmp_path / "index.json").write_text(json.dumps({"documents": [
        {"id": "gone", "pdf": "pdfs/gone.pdf", "expected": None, "status": "x"},
        {"id": "boom", "pdf": "boom.pdf", "expected": None, "status": "x"},
    ]}))
    (tmp_path / "boom.pdf").write_bytes(b"not a pdf")

    def explode(_):
        raise RuntimeError("kaboom")

    report = scoring.run(tmp_path, converter=explode)
    outcomes = {d["id"]: d["outcome"] for d in report["documents"]}
    assert outcomes == {"gone": "missing_pdf", "boom": "crash"}
    assert scoring.main(["--gold-dir", str(tmp_path), "--json"]) == 0


# ------------------------------------------------------------------ private documents

def _gold_with_private(tmp_path, committed=(), private_pdfs=(), private_expected=()):
    (tmp_path / "index.json").write_text(json.dumps({"documents": list(committed)}))
    priv = tmp_path / "private"
    priv.mkdir()
    (priv / "README.md").write_text("not a pdf")
    for name in private_pdfs:
        (priv / name).write_bytes(b"%PDF-fake")
    if private_expected:
        (priv / "expected").mkdir()
        for stem, blocks in private_expected:
            (priv / "expected" / f"{stem}.json").write_text(json.dumps(
                {"format_version": 1, "id": stem, "blocks": blocks}))
    return tmp_path


def test_committed_index_has_no_private_documents():
    for entry in scoring.load_index(GOLD, include_private=False):
        assert entry["kind"] != "private"
        assert not entry["pdf"].startswith("private/")


def test_discover_private_absent_folder(tmp_path):
    (tmp_path / "index.json").write_text(json.dumps({"documents": []}))
    assert scoring.discover_private(tmp_path) == []
    assert scoring.load_index(tmp_path) == []


def test_discover_private_with_and_without_expected(tmp_path):
    gold = _gold_with_private(
        tmp_path, private_pdfs=["zeta.pdf", "alpha.pdf"],
        private_expected=[("alpha", [B("p", "hello world")])])
    entries = scoring.discover_private(gold)
    assert [e["id"] for e in entries] == ["alpha", "zeta"]  # sorted, README ignored
    alpha, zeta = entries
    assert alpha == {
        "id": "alpha", "kind": "private", "pdf": "private/alpha.pdf",
        "expected": "private/expected/alpha.json", "status": "labelled",
        "description": alpha["description"],
    }
    assert zeta["expected"] is None and zeta["status"] == "awaiting human labelling"


def test_load_index_appends_private_and_avoids_id_clash(tmp_path):
    gold = _gold_with_private(
        tmp_path, committed=[{"id": "dup", "kind": "synthetic", "pdf": "pdfs/dup.pdf",
                              "expected": None, "status": "x"}],
        private_pdfs=["dup.pdf", "mine.pdf"])
    ids = [e["id"] for e in scoring.load_index(gold)]
    assert ids == ["dup", "private/dup", "mine"]
    assert [e["id"] for e in scoring.load_index(gold, include_private=False)] == ["dup"]


def test_run_scores_private_docs_without_touching_committed_aggregate(tmp_path, monkeypatch):
    committed = [{"id": "pub", "kind": "synthetic", "pdf": "pub.pdf",
                  "expected": "pub.json", "status": "labelled"}]
    gold = _gold_with_private(
        tmp_path, committed=committed, private_pdfs=["lab.pdf", "raw.pdf"],
        private_expected=[("lab", [B("p", "alpha beta gamma")])])
    (gold / "pub.pdf").write_bytes(b"%PDF-fake")
    (gold / "pub.json").write_text(json.dumps({"id": "pub", "blocks": [B("p", "one two three")]}))

    outputs = {"pub": "one two three", "lab": "something else", "raw": "anything"}

    def fake_convert(pdf):
        return {"blocks": [{"type": "p", "content": outputs[Path(pdf).stem]}]}

    monkeypatch.setattr(scoring, "_raw_text", lambda pdf: outputs[Path(pdf).stem])
    report = scoring.run(gold, converter=fake_convert)
    table = scoring.render_table(report)
    no_priv = scoring.run(gold, converter=fake_convert, include_private=False)

    by_id = {d["id"]: d for d in report["documents"]}
    assert set(by_id) == {"pub", "lab", "raw"}
    assert by_id["lab"]["kind"] == "private" and "metrics" in by_id["lab"]
    assert by_id["raw"]["outcome"] == "converted" and "metrics" not in by_id["raw"]
    # The committed mean ignores private docs, so the baseline is machine-independent.
    assert report["aggregate"]["labelled_scored"] == 1
    assert report["aggregate"]["text_f1"] == 1.0
    assert report["aggregate_with_private"]["labelled_scored"] == 2
    assert report["aggregate_with_private"]["text_f1"] < 1.0
    assert "scored (private)" in table and "unlabelled (private)" in table
    assert "MEAN (incl. private)" in table
    assert [d["id"] for d in no_priv["documents"]] == ["pub"]
    assert "aggregate_with_private" not in no_priv
