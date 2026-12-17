"""
Tests for codex_engine/cover.py and the cover output of the parse CLI.

Every PDF is generated here with PyMuPDF; no real documents are used.
"""
from __future__ import annotations

import io
import json
import logging

import fitz
import pytest
from PIL import Image
from typer.testing import CliRunner

from codex_engine import cover as cover_mod
from codex_engine.cover import COVER_FILES, dominant_edge_colour, render_cover, square_icon
from codex_engine.main import app

BLUE = (0.1, 0.2, 0.8)


def _pdf(path, width=400, height=600, fill=None, pages=1, encrypt=None, text="Cover title"):
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page(width=width, height=height)
        if fill is not None:
            page.draw_rect(page.rect, color=fill, fill=fill)
        page.insert_text((40, 80), text, fontsize=24)
    kwargs = {}
    if encrypt == "user":
        kwargs = dict(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner")
    elif encrypt == "owner":
        kwargs = dict(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="", owner_pw="owner")
    doc.save(str(path), **kwargs)
    doc.close()
    return path


def _img(data):
    return Image.open(io.BytesIO(data))


def test_portrait_cover_sizes_formats_and_padding(tmp_path):
    files = render_cover(_pdf(tmp_path / "a.pdf", fill=BLUE))
    assert files is not None
    webp = _img(files.webp)
    assert webp.format == "WEBP" and webp.size == (1067, 1600)
    for data, size in ((files.png_192, 192), (files.png_512, 512)):
        icon = _img(data)
        assert icon.format == "PNG" and icon.size == (size, size)
        # Portrait page: the left/right padding takes the page's edge colour (blue).
        r, g, b = icon.convert("RGB").getpixel((1, size // 2))
        assert b > 150 and r < 60, (r, g, b)


def test_landscape_cover_uses_width_as_the_long_side(tmp_path):
    files = render_cover(_pdf(tmp_path / "a.pdf", width=800, height=500))
    assert _img(files.webp).size == (1600, 1000)
    # White page: white padding above and below.
    assert _img(files.png_512).convert("RGB").getpixel((256, 2)) == (255, 255, 255)


def test_only_page_one_is_rendered(tmp_path):
    files = render_cover(_pdf(tmp_path / "a.pdf", pages=3, fill=BLUE))
    assert files is not None


def test_cover_files_carry_no_metadata(tmp_path):
    path = tmp_path / "a.pdf"
    doc = fitz.open()
    doc.new_page()
    doc.set_metadata({"author": "Somebody", "title": "Private"})
    doc.save(str(path))
    files = render_cover(path)
    for data in files.as_dict().values():
        info = _img(data).info
        assert not {"exif", "xmp", "XML:com.adobe.xmp"} & set(info)
        assert b"Somebody" not in data


def test_password_protected_pdf_gives_no_cover_and_a_warning(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger="codex_engine.cover"):
        assert render_cover(_pdf(tmp_path / "a.pdf", encrypt="user")) is None
    assert "cover not rendered (ValueError)" in caplog.text


def test_pdf_with_only_an_owner_password_still_gets_a_cover(tmp_path):
    assert render_cover(_pdf(tmp_path / "a.pdf", encrypt="owner")) is not None


@pytest.mark.parametrize("content", [b"", b"not a pdf at all", b"%PDF-1.7\n%broken\n"])
def test_broken_files_give_no_cover(tmp_path, content):
    path = tmp_path / "a.pdf"
    path.write_bytes(content)
    assert render_cover(path) is None


def test_missing_file_gives_no_cover(tmp_path):
    assert render_cover(tmp_path / "missing.pdf") is None


def test_unusable_page_size_gives_no_cover(tmp_path, monkeypatch):
    monkeypatch.setattr(cover_mod, "_MAX_PAGE_POINTS", 100.0)
    assert render_cover(_pdf(tmp_path / "a.pdf")) is None


def test_render_errors_never_raise(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("page tree broken: secret text")
    monkeypatch.setattr(cover_mod, "_render_first_page", boom)
    assert render_cover(tmp_path / "a.pdf") is None


def test_dominant_edge_colour():
    assert dominant_edge_colour(Image.new("RGB", (100, 150), (200, 30, 30))) == (200, 30, 30)
    # Half red, half green border: no colour dominates -> white.
    img = Image.new("RGB", (100, 100), (255, 0, 0))
    img.paste((0, 255, 0), (50, 0, 100, 100))
    assert dominant_edge_colour(img) == (255, 255, 255)
    # A dark picture with a thin light frame on most of the border still finds the frame.
    img = Image.new("RGB", (100, 100), (250, 250, 240))
    img.paste((0, 0, 0), (10, 10, 90, 90))
    assert dominant_edge_colour(img) == (250, 250, 240)


def test_square_icon_centres_the_page():
    icon = square_icon(Image.new("RGB", (100, 200), (0, 0, 0)), 192, (255, 255, 255))
    assert icon.size == (192, 192)
    assert icon.getpixel((96, 96)) == (0, 0, 0)
    assert icon.getpixel((2, 96)) == (255, 255, 255)


# ------------------------------------------------------------------ CLI


def test_parse_cli_writes_the_cover_next_to_the_manifest(tmp_path):
    pdf = _pdf(tmp_path / "in.pdf", fill=BLUE)
    out = tmp_path / "out" / "manifest.json"
    out.parent.mkdir()
    result = CliRunner().invoke(app, [str(pdf), "--output", str(out)])
    assert result.exit_code == 0, result.output
    assert json.loads(out.read_text())["blocks"]
    for name in COVER_FILES:
        assert (out.parent / name).stat().st_size > 0


def test_parse_cli_no_cover(tmp_path):
    pdf = _pdf(tmp_path / "in.pdf")
    out = tmp_path / "manifest.json"
    result = CliRunner().invoke(app, [str(pdf), "--output", str(out), "--no-cover"])
    assert result.exit_code == 0, result.output
    assert not any((tmp_path / name).exists() for name in COVER_FILES)


def test_parse_cli_cover_failure_does_not_fail_the_parse(tmp_path, monkeypatch):
    monkeypatch.setattr(cover_mod, "_render_first_page",
                        lambda *_a: (_ for _ in ()).throw(RuntimeError("x")))
    pdf = _pdf(tmp_path / "in.pdf")
    out = tmp_path / "manifest.json"
    result = CliRunner().invoke(app, [str(pdf), "--output", str(out)])
    assert result.exit_code == 0, result.output
    assert out.exists()
    assert "cover not rendered" in result.output
    assert not any((tmp_path / name).exists() for name in COVER_FILES)
