"""
Layout stage: ir.Document -> list[ir.ReadingItem] in reading order.

SKELETON (orchestrator): naive top-to-bottom, left-to-right order per page, one
region per page, single column. Workstream B replaces it (column detection,
full-width elements, region ids).
"""
from __future__ import annotations

from .ir import Document, ReadingItem


def reading_order(doc: Document) -> list[ReadingItem]:
    items: list[ReadingItem] = []
    for page in doc.pages:
        page_items = [ReadingItem(kind="line", page_index=page.index, line=l, region_id=page.index)
                      for l in page.lines]
        page_items += [ReadingItem(kind="image", page_index=page.index, image=im, region_id=page.index)
                       for im in page.images]
        page_items.sort(key=lambda it: (round(it.bbox.y0, 1), it.bbox.x0))
        items.extend(page_items)
    return items
