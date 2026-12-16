"""
Intermediate representation (IR) shared by every stage of the v2 pipeline.

    extract -> furniture -> layout (reading order) -> structure -> assemble
    (an optional "enhance" stage will later sit between structure and assemble)

This module is the CONTRACT between stages, which are developed in parallel.
Changing a field here affects every stage, so changes need the orchestrator's
sign-off: prefer adding optional fields with defaults over changing existing ones.

Conventions
-----------
* Coordinates are PDF points in PyMuPDF's page space: origin top-left, y grows
  downward. Page indexes are 0-based; the manifest converts to 1-based pages.
* Text may come from the PDF's text layer or from OCR (``Page.text_source``;
  see the OCR section of extract.py). OCR font sizes are estimated from glyph
  boxes and rounded to 0.5 pt. OCR text has no reliable font name, bold or italic
  information: stages must treat ``Span.bold`` / ``Span.italic`` / ``Span.font``
  as hints, never as required signals, and must cope with ``color=None``.
* The extract stage is responsible for word spacing: when the spans of a line
  are concatenated (``Line.text``), the result must read correctly ("often,
  Grandmother", not "often,Grandmother"). Later stages never insert spaces
  between spans of the same line.
* Stages are pure functions: they return new objects or lists and do not
  mutate their inputs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Literal, Optional, Union


# --------------------------------------------------------------------------- geometry

@dataclass(frozen=True)
class BBox:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    def union(self, other: "BBox") -> "BBox":
        return BBox(min(self.x0, other.x0), min(self.y0, other.y0),
                    max(self.x1, other.x1), max(self.y1, other.y1))

    @staticmethod
    def union_all(boxes: "list[BBox]") -> "BBox":
        if not boxes:
            raise ValueError("union_all() needs at least one box")
        out = boxes[0]
        for b in boxes[1:]:
            out = out.union(b)
        return out


# --------------------------------------------------------------------------- extraction output

@dataclass(frozen=True)
class Span:
    """A run of text with uniform style, as found in the PDF (or produced by OCR)."""
    text: str
    bbox: BBox
    size: float                      # font size in points (OCR: estimated from glyph height)
    font: str = ""                   # font name; "" when unknown (e.g. OCR)
    bold: bool = False               # hint only
    italic: bool = False             # hint only
    color: Optional[int] = None      # sRGB as 0xRRGGBB; None when unknown


@dataclass(frozen=True)
class Line:
    """One visual line of text on a page: spans in left-to-right order."""
    spans: tuple[Span, ...]
    bbox: BBox
    page_index: int

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans)

    @property
    def size(self) -> float:
        """Dominant font size, weighted by the number of non-space characters."""
        weights: dict[float, int] = {}
        for s in self.spans:
            n = len(s.text.strip())
            if n:
                key = round(s.size, 1)
                weights[key] = weights.get(key, 0) + n
        if not weights:
            return round(self.spans[0].size, 1) if self.spans else 0.0
        return max(weights.items(), key=lambda kv: (kv[1], kv[0]))[0]

    @property
    def is_bold(self) -> bool:
        """True when the visible characters of the line are (almost) all bold."""
        total = sum(len(s.text.strip()) for s in self.spans)
        bold = sum(len(s.text.strip()) for s in self.spans if s.bold)
        return total > 0 and bold / total >= 0.9


@dataclass(frozen=True)
class ImageRef:
    """A raster image placed on a page."""
    image_id: str            # stable within the document, e.g. "p3-img2"; used for asset file names
    bbox: BBox
    page_index: int
    data: bytes              # encoded image bytes (WebP after extraction)
    mime: str = "image/webp"
    width_px: int = 0
    height_px: int = 0

    @property
    def aspect_ratio(self) -> Optional[float]:
        if self.width_px > 0 and self.height_px > 0:
            return self.width_px / self.height_px
        if self.bbox.height > 0:
            return self.bbox.width / self.bbox.height
        return None


@dataclass(frozen=True)
class Page:
    index: int
    width: float
    height: float
    lines: tuple[Line, ...] = ()
    images: tuple[ImageRef, ...] = ()
    # Where the text came from: "pdf" = the text layer, "ocr" = recognised by OCR,
    # "none" = no text from any source (no text layer, and OCR was off, unavailable,
    # skipped, failed or found nothing).
    text_source: Literal["pdf", "ocr", "none"] = "pdf"


@dataclass(frozen=True)
class Document:
    pages: tuple[Page, ...]
    title: str = ""
    author: str = ""
    # Human-readable problems found while processing, e.g.
    # "no_text_layer: pages 1-3 contain no extractable text (scanned?)".
    # Each warning starts with a stable machine-readable code before the colon.
    warnings: tuple[str, ...] = ()
    # Lines removed as page furniture (running headers/footers, page numbers),
    # kept for debugging and scoring; never rendered.
    removed_furniture: tuple[Line, ...] = ()


# --------------------------------------------------------------------------- reading order output

@dataclass(frozen=True)
class ReadingItem:
    """One element of the document in reading order."""
    kind: Literal["line", "image"]
    page_index: int
    line: Optional[Line] = None
    image: Optional[ImageRef] = None
    # Layout context for the structure stage. A new region starts wherever the
    # layout stage decided content flow is interrupted (new column, full-width
    # block between columns, sidebar, new page). Region ids increase in reading
    # order across the whole document.
    region_id: int = 0
    column: int = 0          # 0-based column index within the page; 0 for single-column
    column_count: int = 1    # number of columns detected in this region's band of the page
    # What kind of flow this region belongs to, so the structure stage need not infer it:
    #   "main"     - the main text flow (columns and bands of body text). A paragraph may
    #                continue from one "main" region into the next when the boundary is a
    #                column jump or a page jump.
    #   "sidebar"  - a narrow side column / boxed callout, read after its band's main columns.
    #   "footnote" - a footnote zone at the bottom of a page.
    #   "odd"      - background images, rotated or garbage-geometry text.
    # Paragraphs never continue into or out of a non-"main" region.
    region_role: Literal["main", "sidebar", "footnote", "odd"] = "main"

    @property
    def bbox(self) -> BBox:
        if self.line is not None:
            return self.line.bbox
        if self.image is not None:
            return self.image.bbox
        raise ValueError("ReadingItem has neither line nor image")


# --------------------------------------------------------------------------- structure output

class BlockKind(str, Enum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    IMAGE = "image"
    CAPTION = "caption"


@dataclass(frozen=True)
class ListInfo:
    ordered: bool
    list_id: int             # consecutive items of the same list share an id (unique per document)
    depth: int = 0           # 0 = top level
    marker: str = ""         # original marker as printed, e.g. "•", "3.", "a)"; not part of text


@dataclass(frozen=True)
class StructBlock:
    """A semantic block in reading order, ready to become a manifest block."""
    kind: BlockKind
    text: str                # inline markdown (**bold**, *italic*); headings: plain text; images: alt text or ""
    page_index: int          # page where the block starts
    bbox: BBox               # bbox of the block's first fragment (on page_index)
    level: Optional[int] = None          # headings only: 1..6
    list_info: Optional[ListInfo] = None  # list items only
    image: Optional[ImageRef] = None     # images only
    font_size: Optional[float] = None    # dominant font size, for styling hints
    page_end: Optional[int] = None       # last page index if the block continues across pages


Item = Union[Line, ImageRef]


# --------------------------------------------------------------------------- helpers

def span_to_markdown(span: Span) -> str:
    """Wrap a span's text in inline markdown according to its bold/italic hints.

    Leading/trailing whitespace stays outside the markers so "**word** next"
    renders correctly. Whitespace-only spans are returned unchanged.
    """
    text = span.text
    stripped = text.strip()
    if not stripped:
        return text
    lead = text[: len(text) - len(text.lstrip())]
    trail = text[len(text.rstrip()):]
    if span.bold and span.italic:
        stripped = f"***{stripped}***"
    elif span.bold:
        stripped = f"**{stripped}**"
    elif span.italic:
        stripped = f"*{stripped}*"
    return lead + stripped + trail


def line_to_markdown(line: Line) -> str:
    return "".join(span_to_markdown(s) for s in line.spans)
