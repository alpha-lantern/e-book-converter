"""
Structure stage: list[ir.ReadingItem] -> list[ir.StructBlock].

SKELETON (orchestrator): one paragraph per line, one image block per image.
Workstream C replaces it (paragraph joining, hyphenation repair, headings,
lists, captions).
"""
from __future__ import annotations

from .ir import BlockKind, Document, ReadingItem, StructBlock, line_to_markdown


def build_blocks(items: list[ReadingItem], doc: Document) -> list[StructBlock]:
    blocks: list[StructBlock] = []
    for it in items:
        if it.kind == "image" and it.image is not None:
            blocks.append(StructBlock(kind=BlockKind.IMAGE, text="", page_index=it.page_index,
                                      bbox=it.image.bbox, image=it.image))
        elif it.line is not None:
            blocks.append(StructBlock(kind=BlockKind.PARAGRAPH, text=line_to_markdown(it.line).strip(),
                                      page_index=it.page_index, bbox=it.line.bbox,
                                      font_size=it.line.size))
    return blocks
