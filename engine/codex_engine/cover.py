"""
Parsed cover: PDF page 1 rendered to the three cover files of
docs/phase-3/CONTRACTS.md section 4.

    cover.webp      page 1, longest side 1600 px, WebP quality 80
    cover-192.png   page 1 centred on a 192 x 192 square
    cover-512.png   page 1 centred on a 512 x 512 square

The squares are padded with the page's dominant edge colour (the colour most of
the page's outer border shares), or white when no colour clearly dominates.

A cover is optional: ``render_cover`` never raises. Encrypted PDFs that need a
password, empty or broken documents and render errors give ``None`` and a
warning, and the parse goes on without a cover. The output is encoded by Pillow
from raw pixels, so it carries no metadata from the PDF.
"""
from __future__ import annotations

import io
import logging
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import fitz  # PyMuPDF
from PIL import Image

logger = logging.getLogger(__name__)

COVER_WEBP = "cover.webp"
COVER_192 = "cover-192.png"
COVER_512 = "cover-512.png"
COVER_FILES = (COVER_WEBP, COVER_192, COVER_512)

LONG_SIDE = 1600
WEBP_QUALITY = 80
ICON_SIZES = (192, 512)
WHITE = (255, 255, 255)

# A page larger than this (in points, ~14 m) or smaller than 1 pt is not rendered.
_MAX_PAGE_POINTS = 40000.0
_MIN_PAGE_POINTS = 1.0
# Edge colour: border pixels of a small copy, quantized; the most common bucket
# must cover this share of the border to count as "dominant".
_EDGE_SAMPLE_SIDE = 64
_EDGE_QUANT = 16
_EDGE_MIN_SHARE = 0.6


@dataclass(frozen=True)
class CoverFiles:
    webp: bytes
    png_192: bytes
    png_512: bytes

    def as_dict(self) -> dict[str, bytes]:
        return {COVER_WEBP: self.webp, COVER_192: self.png_192, COVER_512: self.png_512}


def _render_first_page(pdf_path: Path) -> Image.Image:
    with fitz.open(str(pdf_path)) as doc:
        if doc.needs_pass and not doc.authenticate(""):
            raise ValueError("the PDF needs a password")
        if doc.page_count < 1:
            raise ValueError("the PDF has no pages")
        page = doc.load_page(0)
        rect = page.rect
        long_side = max(rect.width, rect.height)
        if not (_MIN_PAGE_POINTS <= min(rect.width, rect.height) and long_side <= _MAX_PAGE_POINTS):
            raise ValueError("page 1 has an unusable size")
        zoom = LONG_SIDE / long_side
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csRGB, alpha=False,
                              annots=True)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    # Rounding can leave the long side a pixel off 1600.
    if max(img.size) != LONG_SIDE:
        scale = LONG_SIDE / max(img.size)
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))),
                         Image.LANCZOS)
    return img


def dominant_edge_colour(img: Image.Image) -> tuple[int, int, int]:
    """The colour shared by most of the image's outer border, else white."""
    small = img.convert("RGB").copy()
    small.thumbnail((_EDGE_SAMPLE_SIDE, _EDGE_SAMPLE_SIDE))
    w, h = small.size
    px = small.load()
    border = [px[x, y] for x in range(w) for y in (0, h - 1)]
    border += [px[x, y] for y in range(1, h - 1) for x in (0, w - 1)]
    if not border:
        return WHITE
    buckets = Counter(tuple(c // _EDGE_QUANT for c in p) for p in border)
    bucket, count = buckets.most_common(1)[0]
    if count / len(border) < _EDGE_MIN_SHARE:
        return WHITE
    members = [p for p in border if tuple(c // _EDGE_QUANT for c in p) == bucket]
    return tuple(round(sum(p[i] for p in members) / len(members)) for i in range(3))  # type: ignore[return-value]


def square_icon(img: Image.Image, size: int, background: tuple[int, int, int]) -> Image.Image:
    """``img`` scaled to fit a ``size`` square and centred on ``background``."""
    scale = size / max(img.size)
    fitted = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))),
                        Image.LANCZOS)
    canvas = Image.new("RGB", (size, size), background)
    canvas.paste(fitted, ((size - fitted.width) // 2, (size - fitted.height) // 2))
    return canvas


def _encode(img: Image.Image, fmt: str, **options) -> bytes:
    buf = io.BytesIO()
    img.save(buf, fmt, **options)
    return buf.getvalue()


def render_cover(pdf_path: Path | str) -> Optional[CoverFiles]:
    """The cover files of ``pdf_path``, or None (with a warning) when page 1 cannot be rendered."""
    try:
        page = _render_first_page(Path(pdf_path))
        background = dominant_edge_colour(page)
        return CoverFiles(
            webp=_encode(page, "WEBP", quality=WEBP_QUALITY, method=4),
            png_192=_encode(square_icon(page, 192, background), "PNG", optimize=True),
            png_512=_encode(square_icon(page, 512, background), "PNG", optimize=True),
        )
    except Exception as exc:  # noqa: BLE001 - a cover must never fail the parse
        # Type only: messages can quote document content, and parse logs are public.
        logger.warning("cover not rendered (%s)", type(exc).__name__)
        return None


def write_cover(output_dir: Path | str, cover: CoverFiles) -> list[Path]:
    """Write the three cover files into ``output_dir`` (next to the manifest)."""
    out = Path(output_dir)
    written = []
    for name, data in cover.as_dict().items():
        target = out / name
        target.write_bytes(data)
        written.append(target)
    return written
