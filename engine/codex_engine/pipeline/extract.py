"""
Extract stage: PDF -> ir.Document.

SKELETON (orchestrator): a minimal, working implementation so the pipeline runs
end to end. Workstream A replaces it (word spacing between spans, images ->
WebP, text-layer detection, OCR-ready structure).
"""
from __future__ import annotations

from pathlib import Path

import fitz

from .ir import BBox, Document, Line, Page, Span

_BOLD_FLAG = 16
_ITALIC_FLAG = 2


def _span(raw: dict) -> Span:
    flags = raw.get("flags", 0)
    font = raw.get("font", "") or ""
    low = font.lower()
    return Span(
        text=raw["text"],
        bbox=BBox(*raw["bbox"]),
        size=float(raw["size"]),
        font=font,
        bold=bool(flags & _BOLD_FLAG) or any(w in low for w in ("bold", "black", "heavy")),
        italic=bool(flags & _ITALIC_FLAG) or any(w in low for w in ("italic", "oblique")),
        color=raw.get("color"),
    )


def extract_document(pdf_path: Path | str) -> Document:
    pages: list[Page] = []
    with fitz.open(str(pdf_path)) as pdf:
        meta = pdf.metadata or {}
        for page in pdf:
            lines: list[Line] = []
            for block in page.get_text("dict").get("blocks", []):
                if block.get("type") != 0:
                    continue
                for raw_line in block.get("lines", []):
                    spans = tuple(_span(s) for s in raw_line.get("spans", []) if s["text"])
                    if not any(s.text.strip() for s in spans):
                        continue
                    lines.append(Line(spans=spans, bbox=BBox(*raw_line["bbox"]), page_index=page.number))
            pages.append(Page(index=page.number, width=page.rect.width, height=page.rect.height,
                              lines=tuple(lines), text_source="pdf" if lines else "none"))
    return Document(pages=tuple(pages), title=meta.get("title") or "", author=meta.get("author") or "")
