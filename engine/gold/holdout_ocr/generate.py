"""
Deterministic generator for the OCR HOLDOUT set (engine/gold/holdout_ocr/).

The set measures OCR: every document has at least one page with no text layer. Each case is
laid out as ordinary text with the holdout generator's ``Canvas``/``Flow`` (one spec feeds both
the drawing and the expected JSON, exactly as in ../holdout/generate.py), and then each page is
turned into one of:

* ``text``    - kept as is, with its real text layer (only used for the mixed document);
* ``scan``    - rendered to a greyscale raster at a given DPI, degraded deterministically
                (grey paper, rotation, blur, seeded noise, JPEG compression) and inserted as the
                ONLY content of a new page: a JPEG image, no text layer;
* ``outline`` - re-drawn with every glyph as a vector path (no text layer, no raster), via
                PyMuPDF's SVG export with ``text_as_path`` and MuPDF's SVG reader.

The generator asserts that ``get_text()`` is empty on every ``scan``/``outline`` page.
Running it twice yields byte-identical files (fixed metadata, seeded noise, no new /ID;
JPEG bytes depend on the pinned Pillow/libjpeg in engine/requirements.txt).

Writes (relative to the output directory, default: this directory):
    pdfs/<id>.pdf, expected/<id>.json, index.json

Usage (from the repo root):
    PYTHONPATH=engine venv/bin/python engine/gold/holdout_ocr/generate.py [--out DIR]

All content is original and written for this set; it reproduces no real book or document.
"""
from __future__ import annotations

import argparse
import importlib.util
import io
import json
import random
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import fitz
from PIL import Image, ImageChops, ImageFilter

OCR_DIR = Path(__file__).resolve().parent

# Import the holdout generator by path for its layout engine (Canvas, Flow, Expect, ...).
# A plain ``import generate`` would resolve to this very file. Its output is not affected.
_spec = importlib.util.spec_from_file_location("codex_holdout_generate", OCR_DIR.parent / "holdout" / "generate.py")
ho = importlib.util.module_from_spec(_spec)
sys.modules.setdefault(_spec.name, ho)
_spec.loader.exec_module(ho)

Canvas, Flow, Frame, Expect, R = ho.Canvas, ho.Flow, ho.Frame, ho.Expect, ho.R
A5, A4, LETTER = ho.A5, ho.A4, ho.LETTER
FORMAT_VERSION = ho.FORMAT_VERSION
FIXED_DATE = ho.FIXED_DATE
SOURCE = "synthetic OCR holdout (engine/gold/holdout_ocr/generate.py)"


# --------------------------------------------------------------------------- degradation

@dataclass(frozen=True)
class Scan:
    """How one page is "scanned". All steps are deterministic (``seed`` drives the noise)."""
    dpi: int = 200
    rotate: float = 0.0        # degrees, counter-clockwise; content stays on the same page size
    blur: float = 0.0          # Gaussian radius in pixels
    noise: int = 0             # max per-pixel deviation (0-255) of the seeded noise
    paper: int = 255           # grey level of the paper (255 = white); ink maps to ``ink``
    ink: int = 0
    quality: int = 85          # JPEG quality inside the PDF
    seed: int = 0

    def describe(self) -> dict:
        d = {"dpi": self.dpi, "jpeg_quality": self.quality}
        if self.rotate:
            d["rotate_deg"] = self.rotate
        if self.blur:
            d["blur_px"] = self.blur
        if self.noise:
            d["noise"] = self.noise
        if self.paper != 255 or self.ink:
            d["paper_grey"] = self.paper
            d["ink_grey"] = self.ink
        return d


TEXT, OUTLINE = "text", "outline"


def _noise_layer(size: tuple[int, int], amp: int, rng: random.Random) -> Image.Image:
    """Seeded paper grain: random values at half resolution, upscaled, scaled to 0..amp."""
    lut = [v * amp // 255 for v in range(256)]
    half = (max(1, size[0] // 2), max(1, size[1] // 2))
    grain = Image.frombytes("L", half, rng.randbytes(half[0] * half[1]))
    return grain.resize(size, Image.Resampling.BILINEAR).point(lut)


def scan_image(page: fitz.Page, s: Scan) -> bytes:
    """Render ``page`` and degrade it; return JPEG bytes."""
    pix = page.get_pixmap(dpi=s.dpi, colorspace=fitz.csGRAY, alpha=False)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    if s.paper != 255 or s.ink:
        span = s.paper - s.ink
        img = img.point([s.ink + v * span // 255 for v in range(256)])
    if s.rotate:
        img = img.rotate(s.rotate, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=s.paper)
    if s.blur:
        img = img.filter(ImageFilter.GaussianBlur(s.blur))
    if s.noise:
        rng = random.Random(s.seed)
        img = ImageChops.subtract(img, _noise_layer(img.size, s.noise, rng))
        img = ImageChops.add(img, _noise_layer(img.size, s.noise, rng))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=s.quality, optimize=False, progressive=False,
             dpi=(s.dpi, s.dpi))
    return buf.getvalue()


def outline_page(src: fitz.Document, pno: int) -> fitz.Document:
    """A one-page PDF where every glyph of ``src[pno]`` is a vector path."""
    svg = src[pno].get_svg_image(text_as_path=True)
    with fitz.open("svg", svg.encode("utf-8")) as s:
        return fitz.open("pdf", s.convert_to_pdf())


def build_pdf(text_pdf: bytes, modes: list) -> bytes:
    """Rebuild ``text_pdf`` page by page according to ``modes`` (TEXT, OUTLINE or a Scan)."""
    src = fitz.open("pdf", text_pdf)
    if src.page_count != len(modes):
        raise RuntimeError(f"layout produced {src.page_count} pages, modes cover {len(modes)}")
    out = fitz.open()
    for pno, mode in enumerate(modes):
        if mode == TEXT:
            out.insert_pdf(src, from_page=pno, to_page=pno)
        elif mode == OUTLINE:
            with outline_page(src, pno) as o:
                out.insert_pdf(o)
        else:
            rect = src[pno].rect
            page = out.new_page(width=rect.width, height=rect.height)
            page.insert_image(page.rect, stream=scan_image(src[pno], mode))
    src.close()
    out.set_metadata({
        "title": "", "author": "", "subject": "", "keywords": "",
        "creator": "codex OCR holdout generator", "producer": "codex OCR holdout generator",
        "creationDate": FIXED_DATE, "modDate": FIXED_DATE,
    })
    data = out.tobytes(garbage=4, deflate=True, no_new_id=True)
    out.close()
    return data


# --------------------------------------------------------------------------- cases
# Every case returns dict(id, description, notes, canvas, expect, modes, extra).

def single_column(size, mx, top, bottom):
    return ho.single_column(size, mx, top, bottom)


def case_clean_prose():
    c, e = Canvas(A5), Expect()
    fl = Flow(c, single_column(A5, 50, 50, 50))
    body = 10.5

    def h(level, text):
        fl.heading(e.add(f"h{level}", R(text, "b")), {1: 20.0, 2: 14.0}[level], body=body)

    def p(text):
        fl.para(e.add("p", R(text)), body)

    h(1, "The Hallway Drawer")
    p("Every home has one drawer that collects whatever has no other place: spare keys, takeaway "
      "menus, a tape measure, two batteries of uncertain charge and a warranty card for a toaster "
      "that was replaced years ago.")
    p("Nobody decides to create this drawer. It grows by small acts of convenience, one object at a "
      "time, until opening it becomes a minor expedition.")
    h(2, "Sorting in Ten Minutes")
    p("Empty the drawer onto a towel and make three piles: things that belong elsewhere, things "
      "that can go, and things that genuinely live here. Most objects fall into the first pile, and "
      "returning them takes less time than expected.")
    p("Label the keys before they go back in. A key without a label is a small mystery that costs a "
      "few minutes every time someone needs it.")
    h(2, "Keeping It Useful")
    p("A shallow tray with four compartments is enough. Once each compartment has a purpose, the "
      "drawer stops attracting clutter and starts saving time on busy mornings.")
    return dict(
        id="hoc01_clean_prose",
        description="Clean 300 DPI greyscale scan (A5) of English prose with one h1, two h2 and five "
                    "paragraphs. No text layer.",
        notes="The whole page is a JPEG image with no text layer; every word must come from OCR. "
              "Headings are bold Helvetica (20/14pt) over 10.5pt body text.",
        canvas=c, expect=e, modes=[Scan(dpi=300, quality=80, seed=101)], extra={},
    )


def case_spanish_noise():
    c, e = Canvas(A5), Expect()
    fl = Flow(c, single_column(A5, 50, 50, 50), style="sr")
    body = 11.0

    def h(level, text):
        fl.heading(e.add(f"h{level}", R(text, "sb")), {1: 19.0, 2: 14.0}[level], body=body)

    def p(text):
        fl.para(e.add("p", R(ho.es_hyphenate(text), "sr")), body)

    h(1, "El rincón de las facturas")
    p("¿Dónde guardamos el recibo de la luz? La pregunta aparece cada trimestre y casi nunca tiene "
      "una respuesta rápida. Una carpeta única, colocada siempre en el mismo estante, evita búsquedas "
      "interminables y discusiones innecesarias.")
    h(2, "Un sistema pequeño")
    p("Basta con tres separadores: pendientes, pagadas y garantías. Las facturas pendientes se "
      "revisan cada domingo; las pagadas se archivan al terminar el mes, y las garantías se conservan "
      "mientras el electrodoméstico siga funcionando.")
    p("¡Qué alivio da encontrar el contrato del alquiler en menos de un minuto! Los documentos "
      "importantes, como las escrituras o los certificados del niño, merecen además una copia "
      "digital guardada fuera de casa.")
    h(2, "Señales de que hay que ordenar")
    p("Si la carpeta ya no cierra, o si aparecen sobres sin abrir encima de la nevera, ha llegado el "
      "momento de dedicar media hora a la limpieza. Lo que caducó hace años puede ir directamente al "
      "contenedor de papel, después de romper los datos personales.")
    if len(fl.hyphenated) < 3:
        raise RuntimeError(f"spanish case: expected >= 3 hyphenated breaks, got {fl.hyphenated}")
    return dict(
        id="hoc02_spanish_noise",
        description="Spanish prose (Times) scanned at 200 DPI with light seeded noise: accents, ñ, ¿¡, "
                    "words hyphenated across line ends, h1/h2.",
        notes="Image-only page. Line-final hyphens are soft and must be joined (see "
              "'hyphenated_breaks'). Accents, ñ and the opening marks ¿ ¡ must be recognised exactly; "
              "normalization does not fold accents.",
        canvas=c, expect=e, modes=[Scan(dpi=200, noise=28, quality=80, seed=202)],
        extra={"hyphenated_breaks": fl.hyphenated},
    )


def case_rotated_lists():
    c, e = Canvas(A5), Expect()
    fl = Flow(c, single_column(A5, 50, 50, 50))
    body = 10.5
    fl.heading(e.add("h1", R("Before the Holidays", "b")), 18.0, body=body)
    fl.para(e.add("p", R("A short checklist for the week before everyone leaves the house for more "
                         "than a few days.")), body)
    fl.heading(e.add("h2", R("Pack the Night Before", "b")), 13.0, body=body)
    for t in ["Chargers for every phone and tablet",
              "Medicines for the whole trip, plus two extra days in case of delays",
              "Copies of passports and the booking confirmation",
              "A small bag of snacks for the journey"]:
        fl.para(e.add("li", R(t)), body, indent=lambda i: 22.0, marker="•", marker_x=10.0,
                space_after=3.0)
    fl.gap(4.0)
    fl.heading(e.add("h2", R("On the Morning of Departure", "b")), 13.0, body=body)
    for n, t in enumerate(["Empty the fridge of anything that will spoil and take out the rubbish.",
                           "Turn the heating down and switch off the water heater.",
                           "Close every window, then check the back door twice.",
                           "Leave a spare key with the neighbour who waters the plants."], 1):
        fl.para(e.add("li", R(t)), body, indent=lambda i: 22.0, marker=f"{n}.", marker_x=8.0,
                space_after=3.0)
    return dict(
        id="hoc03_rotated_lists",
        description="Scan rotated about 1 degree (200 DPI, light noise) with a bulleted list and a "
                    "numbered list, including wrapped items.",
        notes="Image-only page rotated 1.1 degrees counter-clockwise. Each list item is one li block "
              "without its marker (bullet or '1.'); wrapped items stay one block.",
        canvas=c, expect=e, modes=[Scan(dpi=200, rotate=1.1, noise=16, quality=80, seed=303)], extra={},
    )


def _two_column_layout(bottom: Optional[float]):
    """Lay out the two-column article; ``bottom=None`` uses one very tall column to measure it."""
    c, e = Canvas(A4), Expect()
    W, mx = A4[0], 50.0
    body = 10.0
    top = Flow(c, [Frame(0, mx, 55, W - mx, 200)])
    top.heading(e.add("h1", R("Sharing the Kitchen Calendar", "b")), 24.0, body=body)
    top.para(e.add("p", R("A report from three households that tried one shared calendar for a season.",
                          "i")), 11.0, space_after=4.0)
    y0 = top.y + 10.0
    gutter = 20.0
    col = (W - 2 * mx - gutter) / 2
    if bottom is None:
        frames = [Frame(0, mx, y0, mx + col, 1.0e6)]
    else:
        frames = [Frame(0, mx, y0, mx + col, bottom), Frame(0, mx + col + gutter, y0, W - mx, bottom)]
    fl = Flow(c, frames)
    paras = []

    def h2(t):
        fl.heading(e.add("h2", R(t, "b")), 13.0, body=body)

    def p(t):
        paras.append((len(e.blocks), fl.para(e.add("p", R(t)), body, space_after=6.0)))

    h2("The Setup")
    p("Each household hung a paper calendar on the kitchen wall and agreed on three colours: one for "
      "appointments, one for school and one for chores. Every adult could write on it, and nobody "
      "was allowed to cross out another person's entry.")
    p("The first week was messy. Entries overlapped, handwriting varied, and one family discovered "
      "that two people had booked the car for the same afternoon. By the second week the colours had "
      "settled and the conflicts were visible days in advance.")
    h2("What Worked")
    p("The calendar made invisible work visible. Collecting a prescription or returning a library "
      "book suddenly had a place and a name next to it, which made it easier to share without long "
      "conversations.")
    p("Children read the calendar more than expected. Several of them began adding their own "
      "football matches and birthday parties, which saved their parents a surprising number of "
      "last-minute phone calls.")
    h2("What Did Not")
    p("Paper does not travel. When plans changed during the day, the calendar on the wall was "
      "already out of date, so two of the households added a photo of it to their family chat every "
      "Sunday evening.")
    p("Space was the other limit. A month has room for only a few words per day, and busy weeks "
      "turned into a crowded grid of initials and arrows that only its author could decode.")
    h2("What Comes Next")
    p("All three households will keep a calendar on the wall, because it is the one place everyone "
      "walks past at breakfast. Two of them will also try a shared digital calendar that mirrors the "
      "paper one, with a single adult responsible for copying entries across each evening.")
    p("The rule about never crossing out someone else's entry will stay. It was the simplest rule "
      "of the experiment and, according to every adult involved, the one that prevented the most "
      "arguments.")
    p("A follow-up report in the spring will compare how many appointments were missed in each "
      "household before and after the change, and whether the children kept adding their own "
      "plans once the novelty had worn off.")
    return c, e, fl, y0, paras


def case_two_column():
    # Balance the columns: measure the body in one tall column, then cut it in half.
    _, _, fl, y0, _ = _two_column_layout(None)
    c, e, fl, _, paras = _two_column_layout(y0 + (fl.y - y0) / 2 + 40.0)
    split = [i for i, info in paras if info["first"][0] != info["last"][0]]
    if not split or fl.i != 1:
        raise RuntimeError(f"two-column case: expected a paragraph split across columns, got {split}")
    return dict(
        id="hoc04_two_column",
        description="Two-column scanned article (A4, 200 DPI, slight blur, light noise) under a "
                    "full-width title and italic standfirst.",
        notes="Image-only page. Read the full-width title and standfirst first, then column 1 top to "
              "bottom, then column 2. The paragraph that crosses from column 1 to column 2 is one "
              "block (see 'split_across_columns').",
        canvas=c, expect=e, modes=[Scan(dpi=200, blur=0.5, noise=12, quality=80, seed=404)],
        extra={"split_across_columns": split},
    )


def case_recipe():
    c, e = Canvas(A5), Expect()
    fl = Flow(c, single_column(A5, 48, 48, 48))
    body = 10.0
    fl.heading(e.add("h1", R("Weeknight Lentil Soup", "b")), 19.0, body=body)
    fl.para(e.add("p", R("Serves four. Ready in about forty minutes, most of which needs no "
                         "attention at all.")), body)
    fl.heading(e.add("h2", R("Ingredients", "b")), 13.0, body=body)
    for t in ["250 g red lentils, rinsed",
              "1 onion and 2 carrots, finely chopped",
              "2 cloves of garlic",
              "1 tin of chopped tomatoes",
              "1.2 litres of vegetable stock",
              "A pinch of cumin, salt and pepper"]:
        fl.para(e.add("li", R(t)), body, indent=lambda i: 20.0, marker="•", marker_x=9.0,
                space_after=2.0)
    fl.gap(4.0)
    fl.heading(e.add("h2", R("Method", "b")), 13.0, body=body)
    for n, t in enumerate([
            "Soften the onion and carrots in a little oil over a medium heat for eight minutes.",
            "Add the garlic and cumin and stir for one minute, until fragrant.",
            "Pour in the lentils, tomatoes and stock, bring to the boil, then simmer for twenty "
            "minutes until the lentils have collapsed.",
            "Season to taste and blend half of the soup if you prefer a thicker texture."], 1):
        fl.para(e.add("li", R(t)), body, indent=lambda i: 20.0, marker=f"{n}.", marker_x=7.0,
                space_after=3.0)
    fl.gap(4.0)
    fl.para(e.add("p", [("Tip:", "b"), (" the soup freezes well for up to three months, so a "
                                        "double batch saves a whole evening later.", "r")]), body)
    return dict(
        id="hoc05_recipe",
        description="Recipe page scanned at 200 DPI with mild blur and JPEG compression: title, "
                    "intro, ingredient bullets, numbered steps and a bold run-in tip.",
        notes="Image-only page. Ingredient lines start with quantities ('250 g', '1 onion', '1.2 "
              "litres'); these are part of the li text, only the bullet and the step numbers '1.' are "
              "markers. 'Tip:' is a bold run-in label inside the final paragraph, not a heading.",
        canvas=c, expect=e, modes=[Scan(dpi=200, blur=0.6, noise=10, quality=55, seed=505)], extra={},
    )


def case_low_quality():
    c, e = Canvas(LETTER), Expect()
    fl = Flow(c, single_column(LETTER, 72, 72, 72), style="sr")
    body = 12.0

    def h(level, text):
        fl.heading(e.add(f"h{level}", R(text, "sb")), {1: 22.0, 2: 15.0}[level], body=body)

    def p(text):
        fl.para(e.add("p", R(text, "sr")), body)

    h(1, "Notes from the Allotment")
    p("The council allotment at the end of our road has forty plots, a shared shed and a water "
      "tank that fills from the roof of the shed. Most plot holders visit twice a week in summer and "
      "hardly at all between November and February.")
    p("This year the committee asked every holder to write down what they planted and when, so "
      "that newcomers could learn from a full season of notes rather than from guesswork.")
    h(2, "Spring")
    p("Potatoes went in during the first warm week of April, followed by broad beans and a row of "
      "onion sets. Two plots lost their early lettuce to a late frost, which is now a standing joke "
      "at the shed.")
    h(2, "Summer")
    p("The water tank ran dry twice in July. After the second time, the holders agreed on a simple "
      "rota for evening watering, and nobody has carried a full can from the street tap since.")
    return dict(
        id="hoc06_low_quality",
        description="Low-quality scan (Letter, 150 DPI) on grey paper with blur, noise and heavy JPEG "
                    "artifacts; 12pt Times body text stays legible.",
        notes="Image-only page. Paper is mid grey and ink dark grey, so binarisation must adapt. "
              "There is no page furniture; every word on the page is content.",
        canvas=c, expect=e,
        modes=[Scan(dpi=150, blur=0.7, noise=30, paper=200, ink=40, quality=30, seed=606)], extra={},
    )


def case_mixed():
    c, e = Canvas(A5), Expect()
    fl = Flow(c, single_column(A5, 50, 50, 80))
    body = 11.5
    paras = []

    def h(level, text):
        fl.heading(e.add(f"h{level}", R(text, "b")), {1: 19.0, 2: 14.0}[level], body=body)

    def p(text):
        paras.append((len(e.blocks), fl.para(e.add("p", R(text)), body)))

    h(1, "Moving House Without Losing Things")
    p("Moving is mostly a problem of memory. Hundreds of objects travel in boxes for a few days, and "
      "the house that receives them has cupboards in all the wrong places.")
    h(2, "Boxes")
    p("Number every box and write the same number in a notebook next to a short list of what is "
      "inside. Room names on the outside are useful, but the notebook is what finds the kettle on "
      "the first night.")
    p("Pack one box last and open it first: bedding, a towel for each person, toilet paper, phone "
      "chargers, a torch, basic tools and something to eat. Label it on every side so it can be "
      "spotted in a hallway full of identical cardboard.")
    p("Heavy books belong in small boxes and light linen in large ones. A box that two people "
      "struggle to lift is a box that will be dropped on the stairs, usually on the one corner that "
      "held the glasses.")
    h(2, "The First Week")
    p("Unpack the kitchen and the beds before anything else. Everything else can wait a few days, "
      "and a working kitchen makes the remaining boxes feel far less urgent.")
    p("Leave the curtains for last. Bare windows on the first evening make a new house feel like a "
      "waiting room, and a single pair of curtains in the bedroom changes that immediately.")
    h(2, "Paperwork")
    p("Change the address with the bank, the doctor and the school before the move, not after. "
      "Post that is redirected for three months catches whatever was forgotten.")
    p("Read the electricity and water meters on the day you arrive and photograph them. The "
      "photographs settle any argument about the first bill.")
    p("Keep the notebook until the last box is empty. It becomes the record of what went missing, "
      "which is useful when talking to the removal company.")
    split = [i for i, info in paras if info["first"][1] != info["last"][1]]
    if c.doc.page_count != 2 or not split:
        raise RuntimeError(f"mixed case: expected 2 pages and a split paragraph, got "
                           f"{c.doc.page_count} pages, split {split}")
    return dict(
        id="hoc07_mixed_layer",
        description="Two pages: page 1 has a real text layer, page 2 is a 200 DPI image-only scan. "
                    "A paragraph crosses from the text page to the scanned page.",
        notes="Only page 2 needs OCR; page 1 text must come from the text layer unchanged. The "
              "paragraph that crosses the page break is one block (see 'split_across_pages').",
        canvas=c, expect=e, modes=[TEXT, Scan(dpi=200, noise=10, quality=80, seed=707)],
        extra={"split_across_pages": split},
    )


def case_outlined():
    c, e = Canvas(A5), Expect()
    fl = Flow(c, single_column(A5, 50, 50, 50))
    body = 10.5
    fl.heading(e.add("h1", R("Winter Checklist", "b")), 20.0, body=body)
    fl.para(e.add("p", R("This page was exported with its fonts converted to outlines, a common "
                         "setting in design tools. It looks like text but contains only drawn "
                         "shapes.")), body)
    fl.heading(e.add("h2", R("Outside", "b")), 13.5, body=body)
    fl.para(e.add("p", R("Clear the gutters after the last leaves have fallen, and check that the "
                         "outside tap is drained and covered before the first frost.")), body)
    fl.heading(e.add("h2", R("Inside", "b")), 13.5, body=body)
    fl.para(e.add("p", R("Bleed the radiators, test the smoke alarms and find the torch before the "
                         "evenings get dark. A spare set of fuses in the kitchen drawer saves a cold "
                         "search during a power cut.")), body)
    return dict(
        id="hoc08_outlined_text",
        description="Vector page where every glyph is a filled path (text converted to outlines): no "
                    "text layer and no raster image.",
        notes="The page has no text layer and no image; it must be rendered and OCRed. Headings are "
              "bold Helvetica (20/13.5pt) over 10.5pt body text.",
        canvas=c, expect=e, modes=[OUTLINE], extra={},
    )


CASES = [case_clean_prose, case_spanish_noise, case_rotated_lists, case_two_column, case_recipe,
         case_low_quality, case_mixed, case_outlined]


# --------------------------------------------------------------------------- rendering

def render(case: dict) -> tuple[bytes, dict]:
    modes = case["modes"]
    data = build_pdf(case["canvas"].finish(), modes)
    ocr_pages = [i + 1 for i, m in enumerate(modes) if m != TEXT]
    with fitz.open("pdf", data) as check:
        for n in ocr_pages:
            if check[n - 1].get_text().strip():
                raise RuntimeError(f"{case['id']}: page {n} still has a text layer")
        for i, m in enumerate(modes):
            if m == TEXT and not check[i].get_text().strip():
                raise RuntimeError(f"{case['id']}: text page {i + 1} lost its text layer")
        pages = check.page_count
    expected = {
        "format_version": FORMAT_VERSION,
        "id": case["id"],
        "pdf": f"pdfs/{case['id']}.pdf",
        "source": SOURCE,
        "description": case["description"],
        "notes": case["notes"],
        "pages": pages,
        "ocr_pages": ocr_pages,
        "page_modes": [m if isinstance(m, str) else {"scan": m.describe()} for m in modes],
        "blocks": case["expect"].blocks,
    }
    for k, v in case["extra"].items():
        if v:
            expected[k] = v
    return data, expected


def generate(out_dir: Path, quiet: bool = False) -> list[dict]:
    pdf_dir, exp_dir = out_dir / "pdfs", out_dir / "expected"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    exp_dir.mkdir(parents=True, exist_ok=True)
    entries = []
    for make in CASES:
        case = make()
        data, expected = render(case)
        (pdf_dir / f"{case['id']}.pdf").write_bytes(data)
        (exp_dir / f"{case['id']}.json").write_text(
            json.dumps(expected, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        entries.append({
            "id": case["id"], "kind": "synthetic", "pdf": expected["pdf"],
            "expected": f"expected/{case['id']}.json", "status": "labelled",
            "description": case["description"],
        })
        if not quiet:
            print(f"wrote {case['id']}: {expected['pages']} page(s), {len(expected['blocks'])} blocks, "
                  f"{len(data)} bytes")
    index = {"format_version": FORMAT_VERSION, "set": "holdout_ocr", "documents": entries}
    (out_dir / "index.json").write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n",
                                        encoding="utf-8")
    return entries


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Generate the OCR holdout set.")
    ap.add_argument("--out", type=Path, default=OCR_DIR, help="output directory")
    args = ap.parse_args(argv)
    generate(args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
