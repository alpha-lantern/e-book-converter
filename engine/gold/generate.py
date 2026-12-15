"""
Deterministic generator for the synthetic gold set.

Each case below is ONE spec (a list of logical blocks plus layout options). From that
spec the generator writes both:

  * engine/gold/pdfs/<id>.pdf          - the rendered PDF (PyMuPDF, built-in fonts)
  * engine/gold/expected/<id>.json     - the ground truth (ordered {"type", "text"} blocks)

The expected file is derived from the spec, never from extracting the PDF, so it is
parser-independent. Running the generator twice yields byte-identical files (fixed
metadata, no random document /ID, seeded text selection).

Usage (from the repo root):
    PYTHONPATH=engine venv/bin/python engine/gold/generate.py
"""
from __future__ import annotations

import json
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import fitz

GOLD_DIR = Path(__file__).resolve().parent
PDF_DIR = GOLD_DIR / "pdfs"
EXPECTED_DIR = GOLD_DIR / "expected"
INDEX_PATH = GOLD_DIR / "index.json"

FORMAT_VERSION = 1
FIXED_DATE = "D:20260101000000Z"

# Page geometry (A5 keeps files small and page breaks frequent).
PAGE_W, PAGE_H = 420.0, 595.0
MARGIN_X, MARGIN_TOP, MARGIN_BOTTOM = 50.0, 55.0, 55.0
LEADING = 1.35

BODY = 11.0
SIZES = {"h1": 24.0, "h2": 18.0, "h3": 14.0, "p": BODY, "li": BODY, "caption": 9.0}

FONTS = {
    "regular": fitz.Font("helv"),
    "bold": fitz.Font("hebo"),
    "italic": fitz.Font("heit"),
}

# Pool of distinct sentences. Each document draws sentences without replacement, so
# every paragraph is unique within a document (keeps n-gram anchors unambiguous).
SENTENCES = [
    "The kitchen calendar had become a patchwork of sticky notes and half-erased reminders.",
    "Every Sunday evening the family sat down to decide who would handle the week's errands.",
    "A shared list only works when everyone trusts that it reflects reality.",
    "Small routines, repeated often, tend to outlast ambitious plans written in a single burst of energy.",
    "Grocery shopping took longer than expected because nobody remembered what was already in the pantry.",
    "The laundry basket in the hallway served as a quiet signal that the week was running late.",
    "Paying bills on the first of the month removed a surprising amount of background worry.",
    "Some chores are invisible until they are left undone for several days in a row.",
    "The old recipe book was stained with flour, tomato sauce and decades of careful annotations.",
    "Morning light filled the narrow balcony where the herbs grew in mismatched clay pots.",
    "A neighbour offered to water the plants while the family travelled to the coast.",
    "Planning meals in advance meant fewer late-night trips to the corner shop.",
    "The children learned to sort recycling by colour long before they could read the labels.",
    "Every appliance in the house seemed to need servicing during the same rainy month.",
    "Writing tasks down did not make them smaller, but it made them easier to share.",
    "The heating engineer arrived two hours late and left without fixing the radiator.",
    "Saturday mornings were reserved for repairs that had been postponed all week.",
    "An honest look at the budget revealed several subscriptions nobody used any more.",
    "Visitors rarely noticed the clutter, yet it weighed on the people who lived there.",
    "The vegetable garden produced more courgettes than anyone could reasonably eat.",
    "Borrowed tools have a way of disappearing into other people's garages for years.",
    "A simple rota on the fridge ended most arguments about whose turn it was.",
    "The dog insisted on a walk at precisely the moment dinner reached the table.",
    "Spring cleaning became an annual ritual accompanied by loud music and open windows.",
    "Important documents were finally gathered into a single fireproof folder.",
    "Nobody could explain why the spare keys were kept inside an empty biscuit tin.",
    "School holidays required a level of coordination usually reserved for airports.",
    "Leftovers from Tuesday quietly became the foundation of Wednesday's soup.",
    "The broken shelf in the study held exactly the books nobody wanted to read.",
    "Doctor appointments, dentist visits and vaccination dates all lived in different apps.",
    "Grandmother kept a handwritten ledger of every birthday in the extended family.",
    "Rain gutters filled with leaves each autumn despite repeated promises to clear them.",
    "The washing machine announced the end of each cycle with an unreasonably cheerful tune.",
    "Moving house revealed boxes that had remained sealed since the previous move.",
    "A weekly review of open tasks took ten minutes and saved hours of confusion.",
    "The pantry was reorganised so that older tins sat in front of newer ones.",
    "Winter coats migrated from the hallway to the attic and back again each year.",
    "Shared expenses were tracked in a notebook that lived beside the telephone.",
    "The car needed new tyres, an oil change and a thorough cleaning of the back seats.",
    "Packing lunches the night before turned frantic mornings into calm ones.",
    "An evening without screens became a small weekly tradition worth protecting.",
    "The smoke alarm chirped at three in the morning to report a failing battery.",
    "Old paint tins accumulated in the shed waiting for a project that never came.",
    "Lists of gift ideas were collected throughout the year rather than in December.",
    "The cat claimed the warmest chair in the living room as soon as it was vacated.",
    "Receipts for large purchases were photographed and filed the same day.",
    "Fresh bread from the bakery on the corner disappeared before it could cool.",
    "A forgotten parcel waited at the post office for almost three weeks.",
    "Bedtime stories grew longer as the children invented their own endings.",
    "Window boxes of geraniums brightened the grey facade of the apartment block.",
    "The family agreed that good enough, done on time, beat perfect and late.",
    "Batteries of every size rattled around in the drawer beneath the cutlery.",
    "A long weekend gave everyone a chance to rest without any plans at all.",
    "The landlord promised to repair the dripping tap before the end of the month.",
    "Seasonal clothes were swapped between wardrobes on the first warm weekend.",
    "Cooking together on Fridays turned a chore into the highlight of the week.",
    "Plastic containers outnumbered their matching lids by a ratio of three to one.",
    "Library books were returned on time only thanks to a recurring reminder.",
    "The basement flooded once, and since then everything has been stored on shelves.",
    "Taking stock of what already worked was more useful than chasing new systems.",
    "Neighbours exchanged surplus jam, eggs and gossip over the garden fence.",
    "An emergency contact list was taped inside the door of the kitchen cupboard.",
    "The bicycle chain needed oil after every week of riding through puddles.",
    "Quiet evenings were spent sorting photographs into albums by year and season.",
]


# --------------------------------------------------------------------------- spec model

@dataclass
class Block:
    """A logical block of the spec. ``runs`` is a list of (text, font) pairs."""
    type: str
    runs: list[tuple[str, str]] = field(default_factory=list)
    lines: Optional[list[str]] = None  # explicit visual lines (overrides wrapping)
    marker: Optional[str] = None       # list marker drawn but NOT part of expected text
    image_h: float = 0.0               # images only
    size: Optional[float] = None       # override font size

    @property
    def expected_text(self) -> str:
        if self.type == "image":
            return ""
        if self.lines is not None:
            return join_hyphenated_lines(self.lines)
        return "".join(text for text, _ in self.runs).strip()


def join_hyphenated_lines(lines: list[str]) -> str:
    """Join explicit visual lines into logical text.

    Convention for specs: a line ending in "-" is a SOFT line-break hyphen and is joined
    to the next line without the hyphen and without a space. Real compound hyphens must
    therefore never be placed at the end of an explicit line.
    """
    out = ""
    for line in lines:
        if out.endswith("-"):
            out = out[:-1] + line
        elif out:
            out += " " + line
        else:
            out = line
    return out


def P(text: str, font: str = "regular") -> Block:
    return Block("p", [(text, font)])


def H(level: int, text: str, font: str = "bold", size: Optional[float] = None) -> Block:
    return Block(f"h{level}", [(text, font)], size=size)


# --------------------------------------------------------------------------- layout

class Layout:
    """Minimal deterministic flow layout: columns, page breaks, running heads."""

    def __init__(self, doc: fitz.Document, columns: int = 1, gutter: float = 20.0,
                 running_header: Optional[str] = None, page_numbers: bool = False):
        self.doc = doc
        self.columns = columns
        self.gutter = gutter
        self.running_header = running_header
        self.page_numbers = page_numbers
        self.page: Optional[fitz.Page] = None
        self.writer: Optional[fitz.TextWriter] = None
        self.col = 0
        self.y = 0.0
        self.top = MARGIN_TOP
        self.split_blocks: list[int] = []
        self._new_page()

    # geometry -----------------------------------------------------------
    @property
    def col_width(self) -> float:
        total = PAGE_W - 2 * MARGIN_X
        return (total - self.gutter * (self.columns - 1)) / self.columns

    @property
    def x0(self) -> float:
        return MARGIN_X + self.col * (self.col_width + self.gutter)

    @property
    def bottom(self) -> float:
        return PAGE_H - MARGIN_BOTTOM

    # page management ----------------------------------------------------
    def _flush(self):
        if self.writer is not None and self.page is not None:
            self.writer.write_text(self.page)
        self.writer = None

    def _new_page(self):
        self._flush()
        self.page = self.doc.new_page(width=PAGE_W, height=PAGE_H)
        self.writer = fitz.TextWriter(self.page.rect)
        self.col = 0
        self.top = MARGIN_TOP
        self.y = self.top
        number = self.page.number + 1
        if self.running_header:
            self.writer.append((MARGIN_X, 32), self.running_header, font=FONTS["italic"], fontsize=8)
        if self.page_numbers:
            label = str(number)
            w = FONTS["regular"].text_length(label, fontsize=8)
            self.writer.append(((PAGE_W - w) / 2, PAGE_H - 28), label, font=FONTS["regular"], fontsize=8)

    def _advance(self):
        if self.col + 1 < self.columns:
            self.col += 1
            self.y = self.top
        else:
            self._new_page()

    def start_columns_here(self):
        """Columns start below content already placed full-width on this page."""
        self.top = self.y

    def fits(self, height: float) -> bool:
        return self.y + height <= self.bottom

    def gap(self, h: float):
        self.y += h

    # drawing ------------------------------------------------------------
    def draw_line(self, runs: list[tuple[str, str]], size: float, indent: float = 0.0) -> None:
        line_h = size * LEADING
        if not self.fits(line_h):
            self._advance()
        x = self.x0 + indent
        baseline = self.y + size
        for text, font in runs:
            self.writer.append((x, baseline), text, font=FONTS[font], fontsize=size)
            x += FONTS[font].text_length(text, fontsize=size)
        self.y += line_h

    def wrap(self, runs: list[tuple[str, str]], size: float, width: float) -> list[list[tuple[str, str]]]:
        words: list[tuple[str, str]] = []
        for text, font in runs:
            for w in text.split():
                words.append((w, font))
        lines: list[list[tuple[str, str]]] = []
        cur: list[tuple[str, str]] = []
        cur_w = 0.0
        space = FONTS["regular"].text_length(" ", fontsize=size)
        for word, font in words:
            ww = FONTS[font].text_length(word, fontsize=size)
            add = ww if not cur else space + ww
            if cur and cur_w + add > width:
                lines.append(cur)
                cur, cur_w = [(word, font)], ww
            else:
                cur.append((word, font))
                cur_w += add
        if cur:
            lines.append(cur)
        # merge consecutive same-font words into runs, keeping the separating space
        merged: list[list[tuple[str, str]]] = []
        for line in lines:
            runs_out: list[tuple[str, str]] = []
            for i, (word, font) in enumerate(line):
                piece = word if i == len(line) - 1 else word + " "
                if runs_out and runs_out[-1][1] == font:
                    runs_out[-1] = (runs_out[-1][0] + piece, font)
                else:
                    runs_out.append((piece, font))
            merged.append(runs_out)
        return merged

    def block(self, b: Block, index: int):
        size = b.size or SIZES.get(b.type, BODY)
        if b.type == "image":
            if not self.fits(b.image_h):
                self._advance()
            rect = fitz.Rect(self.x0 + 40, self.y, self.x0 + self.col_width - 40, self.y + b.image_h)
            self.page.insert_image(rect, pixmap=_gradient_pixmap(64, 36))
            self.y += b.image_h + 4
            return
        if b.type.startswith("h"):
            self.gap(size * 0.6)
            # keep heading with at least two following body lines
            if not self.fits(size * LEADING + 2 * BODY * LEADING):
                self._advance()
        start_page = self.page.number
        indent = 0.0
        if b.marker:
            indent = 16.0
        if b.lines is not None:
            visual = [[(line, b.runs[0][1] if b.runs else "regular")] for line in b.lines]
        else:
            visual = self.wrap(b.runs, size, self.col_width - indent)
        for i, line in enumerate(visual):
            if i == 0 and b.marker:
                line_h = size * LEADING
                if not self.fits(line_h):
                    self._advance()
                self.writer.append((self.x0 + 2, self.y + size), b.marker,
                                   font=FONTS["regular"], fontsize=size)
            self.draw_line(line, size, indent=indent)
        if self.page.number != start_page:
            self.split_blocks.append(index)
        self.gap(size * 0.5 if b.type != "li" else 1.5)

    def finish(self):
        self._flush()


def _gradient_pixmap(w: int, h: int) -> fitz.Pixmap:
    data = bytearray()
    for y in range(h):
        for x in range(w):
            data += bytes(((x * 255) // w, (y * 255) // h, 128))
    return fitz.Pixmap(fitz.csRGB, w, h, bytes(data), False)


# --------------------------------------------------------------------------- cases

class Prose:
    """Seeded, non-repeating sentence source for one document."""

    def __init__(self, seed: int):
        self.pool = list(SENTENCES)
        random.Random(seed).shuffle(self.pool)

    def para(self, n: int) -> str:
        if len(self.pool) < n:
            raise RuntimeError("sentence pool exhausted; add sentences or shorten the case")
        out, self.pool = self.pool[:n], self.pool[n:]
        return " ".join(out)


def case_simple_prose():
    t = Prose(1)
    blocks = [
        H(1, "Running a Calm Household"),
        P(t.para(3)),
        H(2, "Why Routines Matter"),
        P(t.para(4)),
        P(t.para(3)),
        H(3, "Starting Small"),
        P(t.para(3)),
        H(2, "Sharing the Load"),
        P(t.para(4)),
        H(3, "Weekly Reviews"),
        P(t.para(3)),
        P(t.para(2)),
    ]
    return dict(
        id="a_simple_prose",
        description="Single-column prose with h1/h2/h3 headings at distinct sizes (24/18/14pt, body 11pt).",
        notes="Baseline case. Headings are bold and larger than body text.",
        blocks=blocks, layout={},
    )


def case_two_column():
    t = Prose(2)
    blocks = [H(1, "Notes From a Busy Kitchen")]
    body = [
        P(t.para(4)), P(t.para(3)), H(2, "Seasonal Habits"), P(t.para(4)), P(t.para(3)),
        P(t.para(4)), H(2, "Keeping Track"), P(t.para(3)), P(t.para(4)), P(t.para(3)),
    ]
    return dict(
        id="b_two_column",
        description="Full-width h1, then a two-column body whose column baselines are aligned.",
        notes=("Reading order: entire left column, then entire right column, then next page. "
               "Aligned baselines mean naive y-clustering merges left and right lines."),
        blocks=blocks + body, layout={"columns": 2, "full_width_prefix": 1},
    )


def case_running_heads():
    t = Prose(3)
    blocks = [H(1, "The Household Ledger")]
    for i in range(1, 4):
        blocks.append(H(2, f"Part {i}: " + ["Income", "Expenses", "Savings"][i - 1]))
        blocks += [P(t.para(3)), P(t.para(4)), P(t.para(3))]
    return dict(
        id="c_running_heads",
        description="Multi-page prose with a running header on every page and centred page numbers.",
        notes=("Running header text 'The Household Ledger · Quarterly Notes' and page numbers "
               "are page furniture and MUST NOT appear in output; they are absent from the expected blocks."),
        blocks=blocks,
        layout={"running_header": "The Household Ledger · Quarterly Notes", "page_numbers": True},
    )


def case_lists():
    t = Prose(4)
    blocks = [
        H(1, "Weekend Checklist"),
        P(t.para(2)),
    ]
    for s in ["Water the balcony herbs", "Take the recycling down to the street",
              "Check the smoke alarm battery and replace it if it chirps",
              "Return the library books"]:
        blocks.append(Block("li", [(s, "regular")], marker="•"))
    blocks.append(P(t.para(2)))
    numbered = [
        "Empty the pantry shelf by shelf.",
        "Move older tins to the front so they are used first, and note anything that has expired.",
        "Write the missing staples on the shared shopping list.",
    ]
    for i, s in enumerate(numbered, 1):
        blocks.append(Block("li", [(s, "regular")], marker=f"{i}."))
    blocks.append(P(t.para(3)))
    return dict(
        id="d_lists",
        description="A bulleted list and a numbered list, including list items that wrap onto a second line.",
        notes=("Each list item is one 'li' block. Markers (bullet glyph, '1.') are drawn in the PDF but "
               "are not part of the expected text; normalization strips leading markers on both sides."),
        blocks=blocks, layout={},
    )


def case_hyphenation():
    blocks = [
        H(1, "Notes on Maintenance"),
        Block("p", [("", "regular")], lines=[
            "The heating engineer explained that the radi-",
            "ator had been installed incorrectly, which ex-",
            "plained the persistent noise and the uneven",
            "warmth in the bedroom. A state-of-the-art",
            "thermostat was recommended, although the land-",
            "lord remained unconvinced about the expense.",
        ]),
        Block("p", [("", "regular")], lines=[
            "Afterwards the family compared several main-",
            "tenance contracts and chose the simplest one.",
            "Its conditions were easy to under-",
            "stand and the monthly fee was reasonable.",
        ]),
    ]
    return dict(
        id="e_hyphenation",
        description="Paragraphs with words hyphenated across line breaks (radi-ator, ex-plained, land-lord, ...).",
        notes=("Line-final hyphens are soft (typesetting) hyphens and must be removed when joining: "
               "'radiator', 'explained', 'landlord', 'maintenance', 'understand'. The mid-line compound "
               "'state-of-the-art' is a real hyphenated word and must be preserved."),
        blocks=blocks, layout={},
    )


def case_bold_heading():
    t = Prose(6)
    blocks = [
        H(1, "A Practical Guide to Errands"),
        P(t.para(3)),
        H(2, "Planning the Route", size=BODY),
        P(t.para(3)),
        Block("p", [("Tip: ", "bold"), (t.para(2), "regular")]),
        H(2, "Handling Returns", size=BODY),
        P(t.para(3)),
    ]
    return dict(
        id="f_bold_heading",
        description="Section headings set in bold at body size (11pt), plus a paragraph with a bold run-in 'Tip:'.",
        notes=("Font size alone cannot detect the h2 headings; they are standalone bold lines followed by "
               "spacing. The 'Tip:' paragraph starts in bold but is a normal paragraph (negative case). "
               "The 24pt h1 title wraps onto two lines and is still ONE expected heading."),
        blocks=blocks, layout={},
    )


def case_page_break():
    t = Prose(7)
    blocks = [H(1, "Across the Page")]
    for _ in range(7):
        blocks.append(P(t.para(4)))
    return dict(
        id="g_page_break",
        description="Single-column prose where at least one paragraph continues from one page to the next.",
        notes=("No running heads or page numbers. A paragraph broken by a page boundary is still ONE "
               "expected block."),
        blocks=blocks, layout={}, require_split=True,
    )


def case_image_caption():
    t = Prose(8)
    blocks = [
        H(1, "The Balcony Garden"),
        P(t.para(3)),
        Block("image", image_h=110),
        Block("caption", [("Figure 1. Herb pots arranged by how often they need watering.", "italic")]),
        P(t.para(3)),
    ]
    return dict(
        id="h_image_caption",
        description="An embedded raster image followed by an italic 9pt caption between two paragraphs.",
        notes=("Expected: one 'image' block (empty text) then one 'caption' block. A parser without a "
               "caption type may emit the caption as 'p'; text and segmentation still score it."),
        blocks=blocks, layout={},
    )


CASES = [
    case_simple_prose, case_two_column, case_running_heads, case_lists,
    case_hyphenation, case_bold_heading, case_page_break, case_image_caption,
]


# --------------------------------------------------------------------------- rendering

def render(case: dict) -> tuple[bytes, dict]:
    doc = fitz.open()
    lay = case["layout"]
    layout = Layout(doc, columns=1, running_header=lay.get("running_header"),
                    page_numbers=lay.get("page_numbers", False))
    prefix = lay.get("full_width_prefix", 0)
    prev_type = None
    for i, b in enumerate(case["blocks"]):
        if i == prefix and lay.get("columns", 1) > 1:
            layout.columns = lay["columns"]
            layout.start_columns_here()
        if prev_type == "li" and b.type != "li":
            layout.gap(BODY * 0.5)  # space after a list, like after a paragraph
        prev_type = b.type
        layout.block(b, i)
    layout.finish()

    if case.get("require_split") and not layout.split_blocks:
        raise RuntimeError(f"{case['id']}: expected a paragraph split across pages, none occurred")

    doc.set_metadata({
        "title": "", "author": "", "subject": "", "keywords": "",
        "creator": "codex gold generator", "producer": "codex gold generator",
        "creationDate": FIXED_DATE, "modDate": FIXED_DATE,
    })
    doc.subset_fonts()  # embed only used glyphs: keeps committed PDFs small
    pages = doc.page_count
    data = doc.tobytes(garbage=4, deflate=True, deflate_images=True, deflate_fonts=True, no_new_id=True)
    doc.close()

    expected = {
        "format_version": FORMAT_VERSION,
        "id": case["id"],
        "pdf": f"pdfs/{case['id']}.pdf",
        "source": "synthetic (engine/gold/generate.py)",
        "description": case["description"],
        "notes": case["notes"],
        "pages": pages,
        "blocks": [{"type": b.type, "text": b.expected_text} for b in case["blocks"]],
    }
    if layout.split_blocks:
        expected["split_across_pages"] = layout.split_blocks
    return data, expected


def update_index(entries: list[dict]) -> None:
    index = {"format_version": FORMAT_VERSION, "documents": []}
    if INDEX_PATH.exists():
        index = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    keep = [d for d in index["documents"] if d.get("kind") != "synthetic"]
    index["documents"] = entries + keep
    INDEX_PATH.write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> int:
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    EXPECTED_DIR.mkdir(parents=True, exist_ok=True)
    entries = []
    for make in CASES:
        case = make()
        data, expected = render(case)
        (PDF_DIR / f"{case['id']}.pdf").write_bytes(data)
        (EXPECTED_DIR / f"{case['id']}.json").write_text(
            json.dumps(expected, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        entries.append({
            "id": case["id"], "kind": "synthetic", "pdf": expected["pdf"],
            "expected": f"expected/{case['id']}.json", "status": "labelled",
            "description": case["description"],
        })
        print(f"wrote {case['id']}: {expected['pages']} page(s), {len(expected['blocks'])} blocks, "
              f"{len(data)} bytes")
    update_index(entries)
    return 0


if __name__ == "__main__":
    sys.exit(main())
