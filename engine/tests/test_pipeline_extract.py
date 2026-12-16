"""Extract stage (v2): visual lines, word spacing, style hints, images, text-layer detection."""
import io

import fitz
import pytest
from PIL import Image

from codex_engine.pipeline import extract
from codex_engine.pipeline.extract import _clean_meta, _is_bold, _is_italic, extract_document


@pytest.fixture(autouse=True)
def _no_ocr(monkeypatch):
    """These tests cover the text layer; OCR has its own file (test_pipeline_ocr.py).
    Turning OCR off keeps them independent of whether Tesseract is installed."""
    monkeypatch.setenv("CODEX_OCR", "off")


def _save(doc: fitz.Document, tmp_path, name="t.pdf"):
    path = tmp_path / name
    doc.save(str(path))
    doc.close()
    return path


def _texts(page):
    return [ln.text for ln in page.lines]


def _width(text, font="helv", size=11):
    return fitz.get_text_length(text, fontname=font, fontsize=size)


def test_glued_spans_get_a_space(tmp_path):
    doc = fitz.open()
    page = doc.new_page(width=420, height=595)
    x = 50
    page.insert_text((x, 100), "often,", fontname="helv", fontsize=11)
    # Separate text object, different font, 3pt to the right, no space character.
    page.insert_text((x + _width("often,") + 3, 100), "Grandmother", fontname="hebo", fontsize=11)
    doc_ir = extract_document(_save(doc, tmp_path))
    assert _texts(doc_ir.pages[0]) == ["often, Grandmother"]
    spans = doc_ir.pages[0].lines[0].spans
    assert spans[-1].bold and not spans[0].bold


def test_styled_split_word_is_not_spaced(tmp_path):
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 100), "bold", fontname="hebo", fontsize=11)
    page.insert_text((50 + _width("bold", "hebo"), 100), "er text", fontname="helv", fontsize=11)
    line = extract_document(_save(doc, tmp_path)).pages[0].lines[0]
    assert line.text == "bolder text"
    assert [s.bold for s in line.spans] == [True, False]


def test_bullet_glyph_and_text_become_one_line(tmp_path):
    doc = fitz.open()
    page = doc.new_page()
    for i, item in enumerate(["Water the herbs", "Take the recycling down"]):
        y = 100 + i * 16
        page.insert_text((52, y), "\u2022", fontname="helv", fontsize=11)   # base-14 encoding may map it to "·"
        page.insert_text((66, y), item, fontname="helv", fontsize=11)
    texts = _texts(extract_document(_save(doc, tmp_path)).pages[0])
    assert len(texts) == 2
    assert texts[0][0] in "•·" and texts[0][1:] == " Water the herbs"
    assert texts[1][1:] == " Take the recycling down"


def test_aligned_columns_are_not_merged(tmp_path):
    doc = fitz.open()
    page = doc.new_page(width=420, height=595)
    left = ["Small routines, repeated", "tend to outlast plans"]
    right = ["Packing lunches the", "night before helped"]
    for i, (a, b) in enumerate(zip(left, right)):
        y = 120 + i * 15
        page.insert_text((50, y), a, fontname="helv", fontsize=11)
        page.insert_text((220, y), b, fontname="helv", fontsize=11)   # ~20pt gutter
    texts = _texts(extract_document(_save(doc, tmp_path)).pages[0])
    assert sorted(texts) == sorted(left + right)


def test_wide_gap_inside_one_text_line_is_split(tmp_path):
    """Even when the PDF writes both columns in one text run, a gutter-sized gap splits it."""
    doc = fitz.open()
    page = doc.new_page(width=420, height=595)
    page.insert_text((50, 120), "left column" + " " * 12 + "right column", fontname="helv", fontsize=11)
    page.insert_text((50, 135), "one ordinary line of text", fontname="helv", fontsize=11)
    texts = _texts(extract_document(_save(doc, tmp_path)).pages[0])
    assert texts == ["left column", "right column", "one ordinary line of text"]


def test_drop_cap_is_prepended_to_first_line(tmp_path):
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 136), "O", fontname="hebo", fontsize=44)          # cap spans ~3 lines
    x = 50 + _width("O", "hebo", 44) + 3
    page.insert_text((x, 110), "nce upon a time there was", fontname="helv", fontsize=11)
    page.insert_text((x, 124), "a small house by the sea", fontname="helv", fontsize=11)
    page.insert_text((x, 138), "where nobody ever hurried.", fontname="helv", fontsize=11)
    texts = _texts(extract_document(_save(doc, tmp_path)).pages[0])
    assert "Once upon a time there was" in texts
    assert "O" not in texts and len(texts) == 3


def test_duplicate_draw_is_kept_once(tmp_path):
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 100), "Shadowed title", fontname="helv", fontsize=14)
    page.insert_text((50.4, 100), "Shadowed title", fontname="helv", fontsize=14)
    lines = extract_document(_save(doc, tmp_path)).pages[0].lines
    assert [ln.text for ln in lines] == ["Shadowed title"]
    assert lines[0].is_bold, "a slightly offset second draw is fake bold"


def test_superscript_stays_on_its_line(tmp_path):
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 100), "A footnoted claim", fontname="helv", fontsize=11)
    page.insert_text((50 + _width("A footnoted claim") + 0.5, 95), "1", fontname="helv", fontsize=6)
    page.insert_text((50 + _width("A footnoted claim") + 5, 100), "continues here.", fontname="helv",
                     fontsize=11)
    assert _texts(extract_document(_save(doc, tmp_path)).pages[0]) == ["A footnoted claim1 continues here."]


def _png(w, h, rgba):
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), rgba).save(buf, "PNG")
    return buf.getvalue()


def test_transparent_png_becomes_webp_with_alpha(tmp_path):
    doc = fitz.open()
    page = doc.new_page(width=420, height=595)
    page.insert_text((50, 60), "Caption text above", fontname="helv", fontsize=11)
    page.insert_image(fitz.Rect(100, 300, 300, 400), stream=_png(80, 40, (255, 0, 0, 128)))
    page.insert_image(fitz.Rect(100, 100, 300, 200), stream=_png(64, 32, (0, 0, 255, 255)))
    p = extract_document(_save(doc, tmp_path)).pages[0]
    assert [im.image_id for im in p.images] == ["p1-img1", "p1-img2"]
    top, bottom = p.images
    assert top.bbox.y0 < bottom.bbox.y0
    assert top.mime == "image/webp" and top.data[:4] == b"RIFF" and top.data[8:12] == b"WEBP"
    assert (bottom.width_px, bottom.height_px) == (80, 40)
    img = Image.open(io.BytesIO(bottom.data))
    assert img.mode == "RGBA" and 100 < img.getpixel((5, 5))[3] < 160
    assert Image.open(io.BytesIO(top.data)).mode == "RGB"   # opaque alpha dropped


def test_tiny_and_background_images_are_skipped(tmp_path):
    doc = fitz.open()
    page = doc.new_page(width=420, height=595)
    page.insert_image(page.rect, stream=_png(100, 140, (240, 240, 220, 255)))      # full-page background
    page.insert_image(fitz.Rect(50, 50, 62, 62), stream=_png(16, 16, (0, 0, 0, 255)))  # icon
    page.insert_text((50, 100), "Body text over a tinted background", fontname="helv", fontsize=11)
    assert extract_document(_save(doc, tmp_path)).pages[0].images == ()


def test_large_image_is_downscaled(tmp_path):
    doc = fitz.open()
    page = doc.new_page(width=420, height=595)
    page.insert_image(fitz.Rect(50, 50, 370, 250), stream=_png(2600, 1300, (10, 200, 10, 255)))
    im = extract_document(_save(doc, tmp_path)).pages[0].images[0]
    assert (im.width_px, im.height_px) == (2000, 1000)


def test_cmyk_image_is_converted(tmp_path):
    buf = io.BytesIO()
    Image.new("CMYK", (60, 60), (0, 255, 255, 0)).save(buf, "JPEG")
    doc = fitz.open()
    page = doc.new_page(width=420, height=595)
    page.insert_image(fitz.Rect(50, 50, 250, 250), stream=buf.getvalue())
    im = extract_document(_save(doc, tmp_path)).pages[0].images[0]
    assert Image.open(io.BytesIO(im.data)).mode == "RGB"


def test_page_without_text_is_flagged(tmp_path):
    doc = fitz.open()
    doc.new_page().insert_text((50, 100), "Some real text", fontname="helv", fontsize=11)
    scan = doc.new_page(width=420, height=595)
    scan.insert_image(scan.rect, stream=_png(210, 300, (200, 200, 200, 255)))
    doc.new_page()   # truly blank: not reported
    d = extract_document(_save(doc, tmp_path))
    assert [p.text_source for p in d.pages] == ["pdf", "none", "none"]
    assert d.pages[1].images, "a scanned page keeps its full-page image"
    assert len(d.warnings) == 1 and d.warnings[0].startswith("no_text_layer: page 2 ")


def test_document_without_any_text(tmp_path):
    doc = fitz.open()
    for _ in range(3):
        p = doc.new_page(width=420, height=595)
        p.insert_image(p.rect, stream=_png(210, 300, (200, 200, 200, 255)))
    d = extract_document(_save(doc, tmp_path))
    assert all(p.text_source == "none" and not p.lines for p in d.pages)
    assert d.warnings[0].startswith("no_text_layer: all 3 page(s)")


def test_metadata_is_cleaned(tmp_path):
    doc = fitz.open()
    doc.new_page().insert_text((50, 100), "x", fontname="helv", fontsize=11)
    doc.set_metadata({"title": "  The  Household   Ledger ", "author": "Microsoft Office User"})
    d = extract_document(_save(doc, tmp_path))
    assert d.title == "The Household Ledger" and d.author == ""


@pytest.mark.parametrize("value,expected", [
    ("Microsoft Word - chapter1.docx", ""),
    ("report_final.pdf", ""),
    ("Untitled document", ""),
    ("Sin título", ""),
    ("C:\\Users\\me\\book.indd", ""),
    ("12345", ""),
    ("Recetas básicas", "Recetas básicas"),
    ("María López", "María López"),
])
def test_clean_meta(value, expected):
    assert _clean_meta(value) == expected


@pytest.mark.parametrize("font,flags,bold,italic", [
    ("ABCDEF+Arial-BoldMT", 0, True, False),
    ("MinionPro-It", 0, False, True),
    ("MinionPro-BoldIt", 0, True, True),
    ("Montserrat-SemiBold", 0, True, False),
    ("Roboto-Black", 0, True, False),
    ("Helvetica-Oblique", 0, False, True),
    ("Lato-Regular", 0, False, False),
    ("Titillium-Regular", 0, False, False),
    ("Whatever", 16 | 2, True, True),
])
def test_style_hints(font, flags, bold, italic):
    assert _is_bold(font, flags, 0) is bold
    assert _is_italic(font, flags) is italic


def test_synthetic_bold_from_render_mode():
    assert _is_bold("Arial", 0, 16 | 32)      # filled + stroked
    assert not _is_bold("Arial", 0, 16)


# --------------------------------------------------------------------------- zero-width characters

def _rawdict_line(texts, size=11.0, x=50.0, y=100.0, char_w=5.0, zero_w=0.0):
    """A minimal PyMuPDF rawdict with one line; one span per string in ``texts``.
    Zero-width characters get a zero-width bbox, like in real PDFs."""
    spans = []
    for text in texts:
        chars = []
        for c in text:
            w = zero_w if c in extract._ZERO_WIDTH else char_w
            chars.append({"c": c, "bbox": (x, y - size, x + w, y), "origin": (x, y)})
            x += w
        spans.append({"size": size, "font": "Helvetica", "flags": 0, "char_flags": 16,
                      "color": 0, "bbox": (chars[0]["bbox"][0], y - size, x, y), "chars": chars})
    return {"blocks": [{"type": 0, "lines": [{"dir": (1.0, 0.0), "spans": spans}]}]}


def _line_texts(raw):
    return [ln.text for ln in extract._build_lines(extract._frags_from_rawdict(raw), 0)]


def test_zero_width_characters_are_stripped():
    raw = _rawdict_line(["﻿House​hold ⁠chores‌ and‍ lists​"])
    assert _line_texts(raw) == ["Household chores and lists"]


def test_zero_width_only_span_leaves_no_text():
    raw = _rawdict_line(["Tidy", "​​", " room"])
    assert _line_texts(raw) == ["Tidy room"]


def test_soft_hyphen_is_kept():
    raw = _rawdict_line(["house­hold"])
    assert _line_texts(raw) == ["house­hold"]


@pytest.mark.parametrize("text", [
    "\U0001F468‍\U0001F469‍\U0001F467",          # family: man, woman, girl
    "\U0001F469\U0001F3FD‍\U0001F4BB",                  # woman technologist, skin tone
    "❤️‍\U0001F525",                          # heart on fire (VS16 before ZWJ)
    "\U0001F3F3️‍\U0001F308",                      # rainbow flag
])
def test_zwj_inside_emoji_sequence_is_kept(text):
    raw = _rawdict_line([f"Chores {text} done"])
    assert _line_texts(raw) == [f"Chores {text} done"]


def test_zwj_between_emoji_spans_is_kept():
    raw = _rawdict_line(["\U0001F468", "‍\U0001F469 home"])
    assert _line_texts(raw)[0].replace(" ", "") == "\U0001F468‍\U0001F469home"


@pytest.mark.parametrize("text, expected", [
    ("می‌خواهم", "می‌خواهم"),  # Persian ZWNJ
    ("क्‍ष", "क्‍ष"),                                                  # Devanagari ZWJ
    ("a‍b", "ab"),                                                                                        # Latin: dropped
    ("\U0001F468‍", "\U0001F468"),                                                                        # dangling ZWJ
    ("x‍\U0001F469", "x\U0001F469"),                                                                      # not emoji on the left
])
def test_strip_zero_width_context(text, expected):
    assert extract._strip_zero_width(text) == expected
