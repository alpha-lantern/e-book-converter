"""Structure of OCR'd pages: lists, heading levels, word spaces and columns on scans.

The scans are generated here: a page is laid out with PyMuPDF (headings, paragraphs,
bulleted and numbered lists, one or two columns), rasterized, optionally rotated a
little and sprinkled with noise, and placed as an image-only page, so the pipeline has
to OCR it. Each generated document comes with its expected blocks, so the tests score
the pipeline with the gold-set metrics (``codex_engine.scoring``).

Tests that need Tesseract use the ``requires_tesseract`` marker of test_pipeline_ocr.py
(skipped without Tesseract language data unless ``CODEX_REQUIRE_TESSERACT=1``). The
rest run everywhere: they feed hand-made OCR-like lines (no fonts, noisy sizes, mixed
bullet look-alikes) straight into the structure stage.
"""
from __future__ import annotations

import io
import random
from dataclasses import dataclass, field

import fitz
import pytest
from PIL import Image, ImageFilter

from codex_engine import scoring
from codex_engine.pipeline import extract, furniture, layout, structure
from codex_engine.pipeline.ir import BBox, BlockKind, Document, Line, Page, Span

from .test_pipeline_ocr import _tesseract_ready, requires_tesseract

W, H = 595, 842
MARGIN = 64

# --------------------------------------------------------------------------- scan generator


@dataclass
class Style:
    body_font: str = "tiro"
    head_font: str = "hebo"
    body: float = 11.0
    heads: tuple = (22.0, 16.0, 13.0)        # h1, h2, h3
    leading: float = 1.35
    bullet: str = "dot"                      # "dot" (vector disc), a glyph such as "•", or "mixed"
    justify: bool = False
    tight_space: float = 1.0                 # word-space factor (< 1: tight typesetting)


@dataclass
class Synth:
    """A generated scanned document and the blocks a perfect parser would produce."""
    pdf: bytes
    expected: list = field(default_factory=list)


_FONTS: dict = {}


def _font(name: str) -> fitz.Font:
    if name not in _FONTS:
        _FONTS[name] = fitz.Font(name)
    return _FONTS[name]


def _len(text, font, size):
    return _font(font).text_length(text, fontsize=size)


def _put(page, x, y, text, font, size):
    tw = fitz.TextWriter(page.rect)
    tw.append((x, y), text, font=_font(font), fontsize=size)
    tw.write_text(page)


def _words_width(words, font, size):
    return sum(_len(w, font, size) for w in words)


def _wrap(text, font, size, width, space):
    lines, cur = [], []
    for w in text.split():
        trial = cur + [w]
        if cur and _words_width(trial, font, size) + space * (len(trial) - 1) > width:
            lines.append(cur)
            cur = [w]
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def _draw_words(page, x, y, words, font, size, space):
    for w in words:
        _put(page, x, y, w, font, size)
        x += _len(w, font, size) + space


def _draw_bullet(page, x, y, size, style, n):
    kind = style.bullet
    if kind == "mixed":
        kind = ("dot", "•", "dot", "▪", "•")[n % 5]
    if kind == "dot":
        r = size * (0.16 + 0.05 * (n % 3))
        page.draw_circle((x + r, y - 0.33 * size), r, color=(0, 0, 0), fill=(0, 0, 0))
    elif kind == "▪":
        a = size * 0.3
        page.draw_rect(fitz.Rect(x, y - 0.33 * size - a / 2, x + a, y - 0.33 * size + a / 2),
                       color=(0, 0, 0), fill=(0, 0, 0))
    else:
        _put(page, x, y, kind, "helv", size)


class _Flow:
    """Lays blocks out top to bottom in one column and records the expected blocks."""

    def __init__(self, page, style, x0, x1, y, expected):
        self.page, self.st, self.x0, self.x1, self.y, self.expected = page, style, x0, x1, y, expected

    def _lines(self, words_lines, font, size, x, width, first_x=None):
        space = _len(" ", font, size) * self.st.tight_space
        for k, words in enumerate(words_lines):
            self.y += size * self.st.leading
            gap = space
            last = k == len(words_lines) - 1
            if self.st.justify and not last and len(words) > 1:
                gap = (width - _words_width(words, font, size)) / (len(words) - 1)
            _draw_words(self.page, x if (k or first_x is None) else first_x, self.y, words, font, size, gap)

    def heading(self, level, text):
        size, font = self.st.heads[level - 1], self.st.head_font
        self.y += size * 0.9
        space = _len(" ", font, size)
        self._lines(_wrap(text, font, size, self.x1 - self.x0, space), font, size, self.x0, self.x1 - self.x0)
        self.y += size * 0.45
        self.expected.append({"type": f"h{level}", "text": text})

    def para(self, text, indent=0.0):
        st = self.st
        space = _len(" ", st.body_font, st.body) * st.tight_space
        width = self.x1 - self.x0
        lines = _wrap(text, st.body_font, st.body, width - indent, space)
        if indent and len(lines) > 1:   # re-wrap the rest at full width
            rest = _wrap(" ".join(w for ln in lines[1:] for w in ln), st.body_font, st.body, width, space)
            lines = lines[:1] + rest
        self._lines(lines, st.body_font, st.body, self.x0, width, self.x0 + indent if indent else None)
        self.y += st.body * 0.75
        self.expected.append({"type": "p", "text": text})

    def items(self, texts, ordered=False):
        st = self.st
        hang = st.body * (1.9 if ordered else 1.6)
        space = _len(" ", st.body_font, st.body) * st.tight_space
        mx = self.x0 + st.body * 0.6
        tx = mx + hang
        for n, text in enumerate(texts):
            lines = _wrap(text, st.body_font, st.body, self.x1 - tx, space)
            y_first = self.y + st.body * st.leading
            if ordered:
                _put(self.page, mx, y_first, f"{n + 1}.", st.body_font, st.body)
            else:
                _draw_bullet(self.page, mx, y_first, st.body, st, n)
            self._lines(lines, st.body_font, st.body, tx, self.x1 - tx)
            self.y += st.body * 0.3
            self.expected.append({"type": "li", "text": text})
        self.y += st.body * 0.45


def _scan(page, dpi=200, angle=0.0, noise=0.0, blur=0.0, seed=1) -> bytes:
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    if angle:
        img = img.rotate(angle, resample=Image.BICUBIC, fillcolor=255)
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(blur))
    if noise:
        rnd = random.Random(seed)
        px = img.load()
        for _ in range(int(noise * img.width * img.height)):
            x, y = rnd.randrange(img.width), rnd.randrange(img.height)
            px[x, y] = rnd.choice((60, 120, 170))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def make_scan(pages, style: Style | None = None, dpi=200, angle=0.0, noise=0.0, blur=0.0) -> Synth:
    """``pages``: one callable per page, ``draw(flow_factory)``; see the documents below."""
    style = style or Style()
    expected: list = []
    out = fitz.open()
    for k, draw in enumerate(pages):
        src = fitz.open()
        page = src.new_page(width=W, height=H)

        def flow(x0=MARGIN, x1=W - MARGIN, y=MARGIN, page=page):
            return _Flow(page, style, x0, x1, y, expected)

        draw(flow)
        png = _scan(page, dpi=dpi, angle=angle * (1 if k % 2 == 0 else -0.7), noise=noise, blur=blur, seed=k + 1)
        src.close()
        out.new_page(width=W, height=H).insert_image(fitz.Rect(0, 0, W, H), stream=png)
    data = out.tobytes()
    out.close()
    return Synth(pdf=data, expected=expected)


# --------------------------------------------------------------------------- documents

def _recipe_pages():
    def p1(flow):
        f = flow()
        f.heading(1, "Sunday Vegetable Soup")
        f.para("This soup feeds a family of four and keeps well in the fridge for three days. "
               "Most of the work happens while the pot simmers, so you can tidy the kitchen meanwhile.")
        f.heading(2, "What you need")
        f.items(["250 g of dried lentils, rinsed under cold water until it runs clear.",
                 "2 cloves of garlic and 1 large onion, finely chopped.",
                 "3 carrots and 2 celery sticks.",
                 "1.5 l of vegetable stock, warmed in a separate pan before you start cooking.",
                 "A handful of fresh parsley."])
        f.heading(2, "Method")
        f.items(["Warm a splash of olive oil in a large pot and soften the onion and garlic for five "
                 "minutes over a low heat, stirring now and then so nothing catches.",
                 "Add the carrots, the celery and the lentils.",
                 "Pour in the stock, bring it to the boil and then let it simmer gently for 35 minutes "
                 "with the lid half on, until the lentils are soft.",
                 "Season to taste and scatter the parsley on top."], ordered=True)
        f.heading(3, "Storing leftovers")
        f.para("Let the soup cool completely before you put it away. A shallow container cools faster "
               "and keeps the texture of the vegetables.")

    def p2(flow):
        f = flow()
        f.heading(2, "Planning the week")
        f.para("A written plan saves time on busy evenings. Pick three dinners that share ingredients "
               "and shop for them in one trip.")
        f.heading(3, "Before you shop")
        f.items(["Check what is already in the pantry.",
                 "Write the list in the order of the shop aisles, so the trip takes less time.",
                 "Bring two reusable bags."])
        f.para("Keep the list on the fridge door so everyone in the household can add to it during the week.")
    return [p1, p2]


def _columns_page(gutter=22.0, title="Notes from the Garden"):
    def p(flow):
        top = flow()
        top.heading(1, title)
        mid = (W - 2 * MARGIN - gutter) / 2
        left = flow(MARGIN, MARGIN + mid, top.y + 6)
        right = flow(MARGIN + mid + gutter, W - MARGIN, top.y + 6)
        left.para("Spring arrived early this year and the tomatoes went into the ground two weeks "
                  "before the usual date. The soil was warm and dry, which suits them well.")
        left.heading(2, "Watering")
        left.para("Water deeply twice a week rather than a little every day. Deep watering makes the "
                  "roots grow down, where the soil stays cool during long summer afternoons.")
        left.para("Mulch helps too: a layer of straw keeps the moisture in and the weeds out.")
        right.heading(2, "Harvest")
        right.para("Pick beans every other day so the plants keep producing. Older pods turn tough "
                   "and stringy, and the plant stops flowering once its seeds mature.")
        right.para("Courgettes grow surprisingly fast. Check under the leaves, because a forgotten one "
                   "becomes a marrow within a week of warm weather.")
        right.para("Share what you cannot eat with the neighbours.")
    return [p]


def _spanish_page():
    def p(flow):
        f = flow()
        f.heading(1, "Rutina de limpieza")
        f.para("Limpia primero las superficies altas y después el suelo, porque el polvo siempre cae "
               "hacia abajo y así no repites trabajo.")
        f.para("o bien reparte las tareas entre todos los miembros de la casa: cada persona elige dos "
               "tareas fijas por semana.")
        f.heading(2, "Lista semanal")
        f.items(["Ventila las habitaciones cada mañana durante diez minutos.",
                 "Cambia las sábanas e incluye las toallas de mano en la misma colada del sábado por la tarde.",
                 "Vacía la nevera antes de la compra."])
        f.para("e Isabel se encarga de las plantas cuando el resto de la familia está de viaje.")
    return [p]


DOCS = {
    "recipe": (_recipe_pages, Style()),
    "recipe_mixed": (_recipe_pages, Style(bullet="mixed", body_font="helv", head_font="hebo",
                                          heads=(20.0, 15.0, 12.5), body=10.5)),
    "columns": (_columns_page, Style(justify=True)),
    "spanish": (_spanish_page, Style(bullet="•")),
    "narrow_gutter": (lambda: _columns_page(gutter=13.0, title="Garden Notes"), Style(justify=True)),
}

VARIANTS = {
    "clean": dict(dpi=300),
    "skewed": dict(dpi=200, angle=0.5, noise=0.0004, blur=0.5),
    "tight": dict(dpi=200, angle=-0.3),
}


def build(doc: str, variant: str, **style_kw) -> Synth:
    pages, style = DOCS[doc]
    if style_kw:
        style = Style(**{**style.__dict__, **style_kw})
    return make_scan(pages(), style=style, **VARIANTS[variant])


# --------------------------------------------------------------------------- running the pipeline

def run_scan(synth: Synth, tmp_path, name="scan.pdf"):
    from codex_engine import pipeline
    path = tmp_path / name
    path.write_bytes(synth.pdf)
    out = pipeline.run(path)
    data = out.manifest.model_dump(mode="json") if hasattr(out.manifest, "model_dump") else out.manifest
    return data, scoring.blocks_from_manifest(data)


def score_scan(synth: Synth, tmp_path, name="scan.pdf") -> dict:
    _, blocks = run_scan(synth, tmp_path, name)
    return scoring.score_document(synth.expected, blocks)
