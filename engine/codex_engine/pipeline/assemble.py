"""
Assemble stage: list[ir.StructBlock] -> CodexManifest (+ asset files).

SKELETON (orchestrator): maps headings/paragraphs onto the existing manifest
model; list items fall back to paragraphs and images are dropped until the
manifest format supports them. Workstream D replaces it (li/caption/image
blocks, asset files, warnings in the manifest).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..models import (CodexBBox, CodexBlock, CodexBlockType, CodexChapter, CodexManifest, CodexMeta,
                      CodexSEO, CodexStyle)
from .ir import BlockKind, Document, StructBlock

_HEADING_TYPES = {1: CodexBlockType.H1, 2: CodexBlockType.H2, 3: CodexBlockType.H3,
                  4: CodexBlockType.H4, 5: CodexBlockType.H5, 6: CodexBlockType.H6}


@dataclass
class Assembled:
    manifest: CodexManifest
    # Asset files referenced by the manifest: relative path (e.g. "assets/p1-img1.webp") -> bytes.
    assets: dict[str, bytes] = field(default_factory=dict)


def _body_size(blocks: list[StructBlock]) -> float:
    counts: dict[float, int] = {}
    for b in blocks:
        if b.kind == BlockKind.PARAGRAPH and b.font_size:
            counts[round(b.font_size, 1)] = counts.get(round(b.font_size, 1), 0) + len(b.text)
    return max(counts.items(), key=lambda kv: kv[1])[0] if counts else 12.0


def to_manifest(blocks: list[StructBlock], doc: Document, source_name: str) -> Assembled:
    out: list[CodexBlock] = []
    chapters: list[CodexChapter] = []
    for b in blocks:
        if b.kind == BlockKind.IMAGE:
            continue
        if b.kind == BlockKind.HEADING:
            btype = _HEADING_TYPES.get(b.level or 2, CodexBlockType.H2)
            chapters.append(CodexChapter(title=re.sub(r"\*+", "", b.text).strip(), page=b.page_index + 1))
        else:
            btype = CodexBlockType.P
        out.append(CodexBlock(
            type=btype, content=b.text, page=b.page_index + 1,
            style=CodexStyle(font_size=b.font_size),
            bbox=CodexBBox(x0=b.bbox.x0, y0=b.bbox.y0, x1=b.bbox.x1, y1=b.bbox.y1),
        ))
    title = doc.title or source_name.replace("_", " ").title()
    manifest = CodexManifest(
        meta=CodexMeta(title=title, author=doc.author or "Unknown Author", base_size=_body_size(blocks),
                       chapters=chapters,
                       seo=CodexSEO(title=doc.title or None, description=f"Digitized version of {source_name}.pdf")),
        blocks=out,
        assets={},
    )
    return Assembled(manifest=manifest)
