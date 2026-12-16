"""OCR text source of the extract stage (v2).

Two kinds of tests:

* Most tests run everywhere: Tesseract is replaced by a fake (``_find_ocr_engine``
  and ``_ocr_textpage_raw`` are monkeypatched) so the trigger rules, warnings,
  limits, scan-image suppression and style clearing are checked without it.
* Tests marked ``requires_tesseract`` run real OCR. They are skipped when
  Tesseract's language data is missing, unless ``CODEX_REQUIRE_TESSERACT=1``
  (set by the CI "ocr" job), which turns the skip into a failure so CI can't
  silently stop exercising real OCR.

Test PDFs are generated in-test: a text page rendered to a raster image and placed
as an image-only page ("scanned"), and a text page converted to vector outlines
through PyMuPDF's SVG export (``text_as_path=True``) and re-imported ("outlined").
"""
import os
import re

import fitz
import pytest

from codex_engine.pipeline import extract
from codex_engine.pipeline.extract import OcrSettings, extract_document, ocr_settings_from_env
from codex_engine.pipeline.ir import BBox, Line, Span

W, H = 420, 595
TEXT = [
    "The household ledger keeps every bill in one place.",
    "Water the herbs on Monday and Thursday mornings.",
    "Take the recycling down before the truck arrives.",
]


# --------------------------------------------------------------------------- PDF builders

def _text_page(doc: fitz.Document, lines=TEXT, font="helv", size=14, color=(0, 0, 0), x=40, y0=120):
    page = doc.new_page(width=W, height=H)
    for i, t in enumerate(lines):
        page.insert_text((x, y0 + i * size * 1.8), t, fontname=font, fontsize=size, color=color)
    return page


def _render_png(lines=TEXT, dpi=200, **kw) -> bytes:
    src = fitz.open()
    page = _text_page(src, lines, **kw)
    png = page.get_pixmap(dpi=dpi).tobytes("png")
    src.close()
    return png


def _add_scanned_page(doc: fitz.Document, lines=TEXT, rect=None, **kw):
    page = doc.new_page(width=W, height=H)
    page.insert_image(rect or page.rect, stream=_render_png(lines, **kw))
    return page


def _add_outlined_page(doc: fitz.Document, lines=TEXT, **kw):
    src = fitz.open()
    svg = _text_page(src, lines, **kw).get_svg_image(text_as_path=True)
    src.close()
    outlined = fitz.open("pdf", fitz.open("svg", svg.encode()).convert_to_pdf())
    doc.insert_pdf(outlined)
    outlined.close()


def _save(doc: fitz.Document, tmp_path, name="t.pdf"):
    path = tmp_path / name
    doc.save(str(path))
    doc.close()
    return path


def _scanned_pdf(tmp_path, n=1, name="scan.pdf", **kw):
    doc = fitz.open()
    for _ in range(n):
        _add_scanned_page(doc, **kw)
    return _save(doc, tmp_path, name)


def _codes(doc):
    return [w.split(":", 1)[0] for w in doc.warnings]


# --------------------------------------------------------------------------- fake OCR

FAKE_ENGINE = extract._OcrEngine(tessdata="/fake/tessdata", language="eng+spa")


def _rawdict_for(lines=TEXT, font="hebo", color=(0.8, 0.1, 0.1), **kw) -> dict:
    """What a perfect OCR would return for the scanned layout, with styles OCR can't know."""
    src = fitz.open()
    raw = _text_page(src, lines, font=font, color=color, **kw).get_text("rawdict", flags=extract._TEXT_FLAGS)
    src.close()
    return raw


@pytest.fixture
def fake_ocr(monkeypatch):
    """Replace Tesseract: every OCR call returns ``state["raw"]`` (or raises ``state["error"]``)."""
    state = {"raw": _rawdict_for(), "calls": [], "error": None}

    def fake_raw(page, engine, dpi):
        state["calls"].append(page.number)
        if state["error"] is not None:
            raise state["error"]
        return state["raw"]

    monkeypatch.delenv("CODEX_OCR", raising=False)
    monkeypatch.setattr(extract, "_find_ocr_engine", lambda settings: (FAKE_ENGINE, ""))
    monkeypatch.setattr(extract, "_ocr_textpage_raw", fake_raw)
    # The fake rawdict is not a reading of the page raster (other font, other layout in some
    # tests), so re-measuring words on the raster would be meaningless here; that step is
    # tested in test_ocr_structure.py.
    monkeypatch.setattr(extract._OcrRaster, "of", classmethod(lambda cls, page, dpi: None))
    return state


@pytest.fixture
def no_tesseract(monkeypatch):
    def missing(tessdata=None):
        raise RuntimeError("No tessdata specified and Tesseract is not installed")

    monkeypatch.delenv("CODEX_OCR", raising=False)
    monkeypatch.delenv("TESSDATA_PREFIX", raising=False)
    monkeypatch.setattr(fitz, "get_tessdata", missing)


# --------------------------------------------------------------------------- configuration

def test_settings_defaults():
    s = ocr_settings_from_env({})
    assert s == OcrSettings(mode="auto", languages="eng+spa", dpi=300, max_pages=300, max_seconds=600.0)


@pytest.mark.parametrize("value", ["off", "OFF", "0", "false", "no", "none", " off "])
def test_settings_off_aliases(value):
    assert ocr_settings_from_env({"CODEX_OCR": value}).mode == "off"


@pytest.mark.parametrize("value", ["auto", "", "on", "yes", "garbage"])
def test_settings_other_values_mean_auto(value):
    assert ocr_settings_from_env({"CODEX_OCR": value}).mode == "auto"


def test_settings_sanitised():
    s = ocr_settings_from_env({"CODEX_OCR_LANG": "eng; rm -rf /", "CODEX_OCR_DPI": "5000",
                               "CODEX_OCR_MAX_PAGES": "-3", "CODEX_OCR_MAX_SECONDS": "abc"})
    assert s.languages == "eng+spa" and s.dpi == 600 and s.max_pages == 0 and s.max_seconds == 600.0
    s = ocr_settings_from_env({"CODEX_OCR_LANG": "deu+fra", "CODEX_OCR_DPI": "10"})
    assert s.languages == "deu+fra" and s.dpi == 72


def test_engine_lookup_uses_tessdata_prefix(tmp_path, monkeypatch):
    (tmp_path / "eng.traineddata").write_bytes(b"x")
    monkeypatch.setenv("TESSDATA_PREFIX", str(tmp_path))
    engine, reason = extract._find_ocr_engine(OcrSettings(languages="eng+spa"))
    assert engine is not None and reason == ""
    assert engine.language == "eng" and engine.missing == ("spa",)
    engine, reason = extract._find_ocr_engine(OcrSettings(languages="deu"))
    assert engine is None and "deu" in reason


def test_engine_lookup_without_tesseract(no_tesseract):
    engine, reason = extract._find_ocr_engine(OcrSettings())
    assert engine is None and "not installed" in reason


def test_ocr_dpi_is_capped_for_huge_pages():
    doc = fitz.open()
    assert extract._ocr_dpi(doc.new_page(width=595, height=842), 300) == 300     # A4
    huge = doc.new_page(width=14400, height=14400)                              # 200 x 200 in
    dpi = extract._ocr_dpi(huge, 300)
    assert dpi < 300 and (200 * dpi) ** 2 <= extract._OCR_MAX_PIXELS


# --------------------------------------------------------------------------- without Tesseract

def test_no_tesseract_keeps_page_textless_and_warns(tmp_path, no_tesseract):
    d = extract_document(_scanned_pdf(tmp_path))
    assert d.pages[0].text_source == "none" and not d.pages[0].lines
    assert d.pages[0].images, "without OCR the scan is the only content: keep it"
    assert _codes(d) == ["no_text_layer", "ocr_unavailable"]
    assert "page 1" in d.warnings[1] and "tesseract" in d.warnings[1].lower()


def test_text_documents_get_no_ocr_warning(tmp_path, no_tesseract):
    doc = fitz.open()
    _text_page(doc)
    d = extract_document(_save(doc, tmp_path))
    assert d.warnings == () and d.pages[0].text_source == "pdf"


def test_ocr_off_never_calls_ocr(tmp_path, fake_ocr, monkeypatch):
    monkeypatch.setenv("CODEX_OCR", "off")
    d = extract_document(_scanned_pdf(tmp_path))
    assert fake_ocr["calls"] == []
    assert d.pages[0].text_source == "none" and d.pages[0].images
    assert _codes(d) == ["no_text_layer"]


def test_explicit_settings_override_environment(tmp_path, fake_ocr, monkeypatch):
    monkeypatch.setenv("CODEX_OCR", "auto")
    d = extract_document(_scanned_pdf(tmp_path), ocr_settings=OcrSettings(mode="off"))
    assert fake_ocr["calls"] == [] and d.pages[0].text_source == "none"


# --------------------------------------------------------------------------- trigger rules (fake OCR)

def test_text_layer_pages_are_never_ocrd(tmp_path, fake_ocr):
    doc = fitz.open()
    _text_page(doc)
    p = _text_page(doc)
    p.insert_image(p.rect, stream=_render_png())   # text layer + full-page image
    _add_scanned_page(doc)
    d = extract_document(_save(doc, tmp_path))
    assert fake_ocr["calls"] == [2]
    assert [pg.text_source for pg in d.pages] == ["pdf", "pdf", "ocr"]


def test_blank_pages_are_not_ocrd(tmp_path, fake_ocr):
    doc = fitz.open()
    doc.new_page()
    d = extract_document(_save(doc, tmp_path))
    assert fake_ocr["calls"] == [] and d.warnings == ()


def test_outlined_text_page_is_ocrd(tmp_path, fake_ocr):
    doc = fitz.open()
    _add_outlined_page(doc)
    path = _save(doc, tmp_path)
    with fitz.open(str(path)) as check:   # the builder really produced paths, not text
        assert check[0].get_text().strip() == "" and check[0].get_drawings()
    d = extract_document(path)
    assert fake_ocr["calls"] == [0] and d.pages[0].text_source == "ocr"


def test_scanned_page_becomes_ocr_text(tmp_path, fake_ocr):
    d = extract_document(_scanned_pdf(tmp_path))
    page = d.pages[0]
    assert page.text_source == "ocr"
    assert [ln.text for ln in page.lines] == TEXT
    assert _codes(d) == ["ocr_used"] and "page 1 read with OCR" in d.warnings[0]


def test_ocr_clears_style_hints_and_keeps_sane_sizes(tmp_path, fake_ocr):
    d = extract_document(_scanned_pdf(tmp_path))
    spans = [s for ln in d.pages[0].lines for s in ln.spans]
    assert spans
    for s in spans:
        assert (s.font, s.bold, s.italic, s.color) == ("", False, False, None)
        assert s.size == 14.0      # the source size, rounded to 0.5 pt
    assert not any(ln.is_bold for ln in d.pages[0].lines)


def test_unusable_text_layer_falls_back_to_ocr(monkeypatch, fake_ocr):
    garbage = [Line(spans=(Span(text="� x", bbox=BBox(0, 0, 50, 10), size=10),),
                    bbox=BBox(0, 0, 50, 10), page_index=0)]
    monkeypatch.setattr(extract, "_lines_from_text_layer", lambda page: garbage)
    doc = fitz.open()
    page = _add_scanned_page(doc)
    run = extract._OcrRun(OcrSettings())
    lines, source = extract._text_source_for_page(page, run)
    assert source == "ocr" and [ln.text for ln in lines] == TEXT
    # Without OCR the (garbage) text layer is kept as it is: today's behaviour.
    lines, source = extract._text_source_for_page(page, None)
    assert source == "pdf" and lines == garbage


def test_text_layer_usability_rule():
    def line(t):
        return Line(spans=(Span(text=t, bbox=BBox(0, 0, 10, 10), size=10),), bbox=BBox(0, 0, 10, 10), page_index=0)
    assert not extract._text_layer_unusable([line("Plain text with one �")])
    assert not extract._text_layer_unusable([line("Icons  next to words")])
    assert extract._text_layer_unusable([line(" ab")])
    assert extract._text_layer_unusable([])


# --------------------------------------------------------------------------- scan-image suppression

def test_full_page_scan_is_dropped_after_ocr(tmp_path, fake_ocr):
    d = extract_document(_scanned_pdf(tmp_path))
    assert d.pages[0].images == ()


def test_scan_with_margins_is_dropped_after_ocr(tmp_path, fake_ocr):
    # Scan placed at ~70% of the page; the OCR'd lines sit inside it.
    fake_ocr["raw"] = _rawdict_for(x=80, y0=150)
    doc = fitz.open()
    _add_scanned_page(doc, rect=fitz.Rect(40, 60, 380, 530))
    d = extract_document(_save(doc, tmp_path))
    assert d.pages[0].text_source == "ocr" and d.pages[0].images == ()


def test_photo_away_from_text_is_kept_after_ocr(tmp_path, fake_ocr):
    doc = fitz.open()
    page = doc.new_page(width=W, height=H)
    page.insert_image(fitz.Rect(40, 20, 380, 100), stream=_render_png(["header strip"]))  # scan band 1
    page.insert_image(fitz.Rect(60, 330, 360, 560), stream=_render_png(["a photo"]))       # 28% of page
    d = extract_document(_save(doc, tmp_path))
    assert d.pages[0].text_source == "ocr"
    # Neither image holds half the OCR'd lines (they sit at y=120-190): both are kept.
    assert len(d.pages[0].images) == 2


def test_is_scan_of_rule():
    lines = [Line(spans=(Span(text="x", bbox=BBox(100, y, 200, y + 10), size=10),),
                  bbox=BBox(100, y, 200, y + 10), page_index=0) for y in (100, 200, 300, 400)]
    big = BBox(50, 50, 400, 450)
    assert extract._is_scan_of(big, 0.5, lines)
    assert not extract._is_scan_of(big, 0.2, lines)                     # too small to be a scan
    assert not extract._is_scan_of(BBox(50, 50, 400, 150), 0.5, lines)  # holds 1 of 4 lines
    assert not extract._is_scan_of(big, 0.9, [])                        # no OCR'd text


# --------------------------------------------------------------------------- limits, failures, warnings

def test_page_cap(tmp_path, fake_ocr):
    d = extract_document(_scanned_pdf(tmp_path, n=3), ocr_settings=OcrSettings(max_pages=1))
    assert [p.text_source for p in d.pages] == ["ocr", "none", "none"]
    assert fake_ocr["calls"] == [0]
    assert _codes(d) == ["no_text_layer", "ocr_used", "ocr_skipped"]
    assert "pages 2-3" in d.warnings[0] and "pages 2-3" in d.warnings[2]


def test_time_budget(tmp_path, fake_ocr):
    d = extract_document(_scanned_pdf(tmp_path, n=2), ocr_settings=OcrSettings(max_seconds=0))
    assert fake_ocr["calls"] == [] and _codes(d) == ["no_text_layer", "ocr_skipped"]


def test_ocr_error_is_contained(tmp_path, fake_ocr):
    fake_ocr["error"] = RuntimeError("tesseract exploded")
    d = extract_document(_scanned_pdf(tmp_path, n=2))
    assert [p.text_source for p in d.pages] == ["none", "none"]
    assert all(p.images for p in d.pages), "the scan stays when OCR failed"
    assert _codes(d) == ["no_text_layer", "ocr_failed"]
    assert "exploded" not in " ".join(d.warnings)


def test_ocr_without_text(tmp_path, fake_ocr):
    fake_ocr["raw"] = {"blocks": []}
    d = extract_document(_scanned_pdf(tmp_path))
    assert d.pages[0].text_source == "none" and d.pages[0].images
    assert _codes(d) == ["no_text_layer", "ocr_no_text"]


def test_speckle_lines_are_dropped(tmp_path, fake_ocr):
    fake_ocr["raw"] = _rawdict_for(["|  ~", "Real words here", "-- .. --"])
    d = extract_document(_scanned_pdf(tmp_path))
    assert [ln.text for ln in d.pages[0].lines] == ["Real words here"]


def test_missing_language_is_reported(tmp_path, fake_ocr, monkeypatch):
    engine = extract._OcrEngine(tessdata="/fake", language="eng", missing=("spa",))
    monkeypatch.setattr(extract, "_find_ocr_engine", lambda settings: (engine, ""))
    d = extract_document(_scanned_pdf(tmp_path))
    assert _codes(d) == ["ocr_language_missing", "ocr_used"]


def test_low_confidence_heuristic():
    def lines(text):
        return [Line(spans=(Span(text=text, bbox=BBox(0, 0, 10, 10), size=10),), bbox=BBox(0, 0, 10, 10),
                     page_index=0)]
    good = "The quick brown fox, jumps over the lazy dog's back (twice) in 2024; costs 3.50 each - fine. " * 2
    assert not extract._ocr_low_confidence(lines(good))
    bad = "Th3 qu1ck br0wn f#x ju^ps 0v3r t|-|e l@zy d0g ~~ %% $$ " * 3
    assert extract._ocr_low_confidence(lines(bad))
    assert not extract._ocr_low_confidence(lines("x#y z%w"))   # too few words to judge


def test_low_confidence_warning(tmp_path, fake_ocr):
    fake_ocr["raw"] = _rawdict_for(["Th3 qu1ck br0wn f#x ju^ps 0v3r t|-|e l@zy d0g"] * 4)
    d = extract_document(_scanned_pdf(tmp_path))
    assert "ocr_low_confidence" in _codes(d)


def test_sane_ocr_size():
    assert extract._sane_ocr_size(11.2, 14.0) == 11.0
    assert extract._sane_ocr_size(90.0, 12.0) == 12.0   # implausible: use the glyph box height
    assert extract._sane_ocr_size(0.0, 0.0) == 1.0


def test_extract_is_deterministic_and_writes_nothing(tmp_path, fake_ocr):
    path = _scanned_pdf(tmp_path)
    before = sorted(os.listdir(tmp_path))
    assert extract_document(path) == extract_document(path)
    assert sorted(os.listdir(tmp_path)) == before


def test_pipeline_completes_with_ocr_text(tmp_path, fake_ocr):
    from codex_engine import pipeline
    out = pipeline.run(_scanned_pdf(tmp_path))
    data = out.manifest.model_dump(mode="json") if hasattr(out.manifest, "model_dump") else out.manifest
    text = " ".join(str(b.get("content") or "") for b in data["blocks"])
    assert "household ledger" in text
    assert not any(b.get("type") == "image" for b in data["blocks"])
    assert any(w.startswith("ocr_used:") for w in data["meta"]["warnings"])


# --------------------------------------------------------------------------- real Tesseract

def _tesseract_ready() -> bool:
    try:
        tessdata = fitz.get_tessdata()
    except Exception:
        return False
    return bool(tessdata) and os.path.isfile(os.path.join(tessdata, "eng.traineddata"))


_REQUIRED = os.environ.get("CODEX_REQUIRE_TESSERACT") == "1"
requires_tesseract = pytest.mark.skipif(
    not _tesseract_ready() and not _REQUIRED,
    reason="Tesseract language data not installed (apt install tesseract-ocr tesseract-ocr-spa)")


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-záéíóúñü]+", text.lower()))


def _recall(expected: list[str], got: str) -> float:
    want = _words(" ".join(expected))
    return len(want & _words(got)) / len(want)


@pytest.fixture
def real_ocr(monkeypatch):
    monkeypatch.delenv("CODEX_OCR", raising=False)
    assert _tesseract_ready(), "CODEX_REQUIRE_TESSERACT=1 but Tesseract language data is missing"


@requires_tesseract
def test_real_ocr_scanned_page(tmp_path, real_ocr):
    d = extract_document(_scanned_pdf(tmp_path))
    page = d.pages[0]
    assert page.text_source == "ocr"
    got = " ".join(ln.text for ln in page.lines)
    assert _recall(TEXT, got) >= 0.9, got
    assert page.images == ()
    assert "ocr_used" in _codes(d) and "no_text_layer" not in _codes(d)
    for s in (s for ln in page.lines for s in ln.spans):
        assert (s.font, s.bold, s.italic, s.color) == ("", False, False, None)
        assert 8.0 <= s.size <= 24.0, s.size   # 14 pt source text


@requires_tesseract
def test_real_ocr_outlined_text(tmp_path, real_ocr):
    doc = fitz.open()
    _add_outlined_page(doc)
    d = extract_document(_save(doc, tmp_path))
    assert d.pages[0].text_source == "ocr"
    assert _recall(TEXT, " ".join(ln.text for ln in d.pages[0].lines)) >= 0.9


@requires_tesseract
def test_real_ocr_spanish_accents(tmp_path, real_ocr):
    spanish = ["La señora Muñoz guardó las facturas del año pasado.",
               "Él riega las plantas aromáticas los miércoles."]
    src = fitz.open()
    page = src.new_page(width=W, height=H)
    font = fitz.Font("tiro")   # a font with Latin-1 glyphs
    tw = fitz.TextWriter(page.rect)
    for i, t in enumerate(spanish):
        tw.append((40, 120 + i * 26), t, font=font, fontsize=14)
    tw.write_text(page)
    png = page.get_pixmap(dpi=200).tobytes("png")
    src.close()
    doc = fitz.open()
    doc.new_page(width=W, height=H).insert_image(fitz.Rect(0, 0, W, H), stream=png)
    d = extract_document(_save(doc, tmp_path), ocr_settings=OcrSettings(languages="spa+eng"))
    got = " ".join(ln.text for ln in d.pages[0].lines)
    assert _recall(spanish, got) >= 0.8, got


@requires_tesseract
def test_real_ocr_full_pipeline(tmp_path, real_ocr):
    from codex_engine import pipeline
    out = pipeline.run(_scanned_pdf(tmp_path, n=2))
    data = out.manifest.model_dump(mode="json") if hasattr(out.manifest, "model_dump") else out.manifest
    text = " ".join(str(b.get("content") or "") for b in data["blocks"])
    assert _recall(TEXT, text) >= 0.9
    assert not any(b.get("type") == "image" for b in data["blocks"])
