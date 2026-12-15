"""
Assemble stage: list[ir.StructBlock] -> CodexManifest (+ asset files).

Mapping (pages become 1-based):

    HEADING    -> h1..h6 (from ``level``; missing/out-of-range levels are clamped)
    PARAGRAPH  -> p
    LIST_ITEM  -> li, with ``list`` = {ordered, list_id, depth} (the marker is dropped)
    CAPTION    -> caption
    IMAGE      -> image, ``src`` = "assets/<image_id>.webp" (relative to the manifest),
                  ``alt``, ``aspect_ratio``; the bytes go to Assembled.assets[src]

Chapters (table of contents) come from h1/h2 headings; a document without any
h1/h2 uses its h3 headings instead. ``meta.base_size`` is the dominant body
(paragraph) font size and ``meta.warnings`` copies ``doc.warnings``.

Asset paths are built only from image ids that match a strict pattern
(letters, digits, "-" and "_"; never "/", "\\", "." or ".."), and only WebP
images are emitted. Images that fail these checks are dropped with an
``image_skipped`` warning instead of failing the whole conversion.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from ..models import (CodexBBox, CodexBlock, CodexBlockType, CodexChapter, CodexListInfo, CodexManifest,
                      CodexMeta, CodexSEO, CodexStyle)
from .ir import BlockKind, Document, StructBlock

_HEADING_TYPES = {1: CodexBlockType.H1, 2: CodexBlockType.H2, 3: CodexBlockType.H3,
                  4: CodexBlockType.H4, 5: CodexBlockType.H5, 6: CodexBlockType.H6}

# Image ids become file names: keep them boring. Must stay in sync with
# scripts/pipeline_security.py (ASSET_NAME_PATTERN), which re-validates on upload.
IMAGE_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
ASSET_DIR = "assets"
ASSET_EXT = ".webp"
ASSET_MIME = "image/webp"

# Default chapter levels, and the fallback when the document has no h1/h2.
CHAPTER_LEVELS = (1, 2)
FALLBACK_CHAPTER_LEVELS = (3,)


@dataclass
class Assembled:
    manifest: CodexManifest
    # Asset files referenced by the manifest: relative path (e.g. "assets/p1-img1.webp") -> bytes.
    assets: dict[str, bytes] = field(default_factory=dict)


def asset_path(image_id: str) -> str:
    """Manifest-relative path for an image id; raises ValueError on unsafe ids."""
    if not isinstance(image_id, str) or not IMAGE_ID_RE.match(image_id):
        raise ValueError("unsafe image id")
    return f"{ASSET_DIR}/{image_id}{ASSET_EXT}"


def _plain(text: str) -> str:
    return re.sub(r"\*+", "", text or "").strip()


def _body_size(blocks: list[StructBlock]) -> float:
    counts: dict[float, int] = {}
    for b in blocks:
        if b.kind == BlockKind.PARAGRAPH and b.font_size:
            key = round(b.font_size, 1)
            counts[key] = counts.get(key, 0) + len(b.text)
    return max(counts.items(), key=lambda kv: kv[1])[0] if counts else 12.0


def _heading_level(b: StructBlock) -> int:
    level = b.level if isinstance(b.level, int) else 2
    return min(6, max(1, level))


def _chapters(blocks: list[StructBlock]) -> list[CodexChapter]:
    headings = [(b, _heading_level(b)) for b in blocks if b.kind == BlockKind.HEADING and _plain(b.text)]
    levels = CHAPTER_LEVELS if any(lvl in CHAPTER_LEVELS for _, lvl in headings) else FALLBACK_CHAPTER_LEVELS
    return [CodexChapter(title=_plain(b.text), page=b.page_index + 1) for b, lvl in headings if lvl in levels]


def _image_block(b: StructBlock, assets: dict[str, bytes], warnings: list[str]) -> Optional[CodexBlock]:
    img = b.image
    if img is None or not img.data:
        warnings.append(f"image_skipped: image on page {b.page_index + 1} has no data")
        return None
    if img.mime != ASSET_MIME:
        warnings.append(f"image_skipped: image on page {b.page_index + 1} is not WebP")
        return None
    try:
        src = asset_path(img.image_id)
    except ValueError:
        warnings.append(f"image_skipped: image on page {b.page_index + 1} has an unsafe id")
        return None
    existing = assets.get(src)
    if existing is not None and existing != img.data:
        warnings.append(f"image_skipped: duplicate image id on page {b.page_index + 1}")
        return None
    assets[src] = img.data
    ratio = img.aspect_ratio
    alt = _plain(b.text)
    return CodexBlock(
        type=CodexBlockType.IMAGE, content=alt, page=b.page_index + 1,
        bbox=CodexBBox(x0=b.bbox.x0, y0=b.bbox.y0, x1=b.bbox.x1, y1=b.bbox.y1),
        src=src, alt=alt,
        aspect_ratio=ratio if ratio and ratio > 0 else None,
    )


def to_manifest(blocks: list[StructBlock], doc: Document, source_name: str) -> Assembled:
    out: list[CodexBlock] = []
    assets: dict[str, bytes] = {}
    warnings: list[str] = list(doc.warnings)

    for b in blocks:
        bbox = CodexBBox(x0=b.bbox.x0, y0=b.bbox.y0, x1=b.bbox.x1, y1=b.bbox.y1)
        style = CodexStyle(font_size=b.font_size)
        page = b.page_index + 1
        if b.kind == BlockKind.IMAGE:
            block = _image_block(b, assets, warnings)
            if block is not None:
                out.append(block)
            continue
        if b.kind == BlockKind.HEADING:
            out.append(CodexBlock(type=_HEADING_TYPES[_heading_level(b)], content=b.text, page=page,
                                  style=style, bbox=bbox))
        elif b.kind == BlockKind.LIST_ITEM:
            info = b.list_info
            list_meta = (CodexListInfo(ordered=info.ordered, list_id=max(0, info.list_id),
                                       depth=min(8, max(0, info.depth)))
                         if info is not None else None)
            out.append(CodexBlock(type=CodexBlockType.LI if list_meta else CodexBlockType.P,
                                  content=b.text, page=page, style=style, bbox=bbox, list=list_meta))
        elif b.kind == BlockKind.CAPTION:
            out.append(CodexBlock(type=CodexBlockType.CAPTION, content=b.text, page=page, style=style, bbox=bbox))
        else:
            out.append(CodexBlock(type=CodexBlockType.P, content=b.text, page=page, style=style, bbox=bbox))

    title = doc.title or source_name.replace("_", " ").title()
    manifest = CodexManifest(
        meta=CodexMeta(title=title, author=doc.author or "Unknown Author", base_size=_body_size(blocks),
                       chapters=_chapters(blocks), warnings=warnings,
                       seo=CodexSEO(title=doc.title or None, description=f"Digitized version of {source_name}.pdf")),
        blocks=out,
        assets={},
    )
    return Assembled(manifest=manifest, assets=assets)
