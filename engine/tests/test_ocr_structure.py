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
from codex_engine.pipeline import extract, layout, structure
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


def _magazine_page(title_size=26.0, two_columns=True, title="Bringing Order to the Kitchen"):
    """A display title (large type) above a smaller standfirst and the body."""
    def p(flow):
        top = flow()
        st = top.st
        size, font = title_size, st.head_font
        top.y += size * 0.9
        space = _len(" ", font, size)
        for words in _wrap(title, font, size, top.x1 - top.x0, space):
            top.y += size * 1.15
            _draw_words(top.page, top.x0, top.y, words, font, size, space)
        top.y += size * 0.5
        top.expected.append({"type": "h1", "text": title})
        stand = ("Small habits keep a busy kitchen calm: a place for everything, a weekly plan "
                 "and a list that everyone can read.")
        st_size = 13.0
        sp = _len(" ", st.body_font, st_size)
        for words in _wrap(stand, st.body_font, st_size, top.x1 - top.x0, sp):
            top.y += st_size * 1.35
            _draw_words(top.page, top.x0, top.y, words, st.body_font, st_size, sp)
        top.y += st_size * 0.8
        top.expected.append({"type": "p", "text": stand})
        paras_l = [("h2", "Clear the counters"),
                   ("p", "Keep only the things you use every day on the counter. Everything else goes "
                         "into a cupboard close to where it is used, so putting it away takes seconds.")]
        paras_r = [("h2", "Plan the week"),
                   ("p", "Choose three dinners on Sunday and write them on the board. Shopping becomes "
                         "one short trip and nobody has to decide at six in the evening.")]
        if two_columns:
            gutter = 20
            mid = (W - 2 * MARGIN - gutter) / 2
            flows = [(flow(MARGIN, MARGIN + mid, top.y), paras_l),
                     (flow(MARGIN + mid + gutter, W - MARGIN, top.y), paras_r)]
        else:
            flows = [(flow(MARGIN, W - MARGIN, top.y), paras_l + paras_r)]
        for f, blocks in flows:
            for kind, text in blocks:
                f.heading(2, text) if kind == "h2" else f.para(text)
    return [p]


DOCS = {
    "recipe": (_recipe_pages, Style()),
    "recipe_mixed": (_recipe_pages, Style(bullet="mixed", body_font="helv", head_font="hebo",
                                          heads=(20.0, 15.0, 12.5), body=10.5)),
    "columns": (_columns_page, Style(justify=True)),
    "spanish": (_spanish_page, Style(bullet="•")),
    "narrow_gutter": (lambda: _columns_page(gutter=13.0, title="Garden Notes"), Style(justify=True)),
    "magazine": (_magazine_page, Style(justify=True)),
    "magazine_single": (lambda: _magazine_page(title_size=24.0, two_columns=False,
                                               title="A Calm Start to the Morning"), Style()),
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


def _section(blocks: list[dict], start: str, end: str) -> list[dict]:
    """Blocks between the heading containing ``start`` and the next one containing ``end``."""
    out, inside = [], False
    for b in blocks:
        text = str(b.get("content") or "")
        if b["type"].startswith("h") and start in text:
            inside = True
            continue
        if inside and b["type"].startswith("h") and end in text:
            break
        if inside:
            out.append(b)
    return out


# --------------------------------------------------------------------------- structure stage, no Tesseract

def _ocr_line(words, x, y, size=11.0, page=0, gaps=None):
    """An OCR-like line: one span per word (its own box), single spaces between them."""
    spans, cx = [], x
    gaps = gaps or {}
    for k, w in enumerate(words):
        if k:
            gap = gaps.get(k, 0.28 * size)
            spans.append(Span(text=" ", bbox=BBox(cx, y, cx + gap, y + size), size=size))
            cx += gap
        width = 0.5 * size * len(w)
        spans.append(Span(text=w, bbox=BBox(cx, y, cx + width, y + size), size=size))
        cx += width
    return Line(spans=tuple(spans), bbox=BBox(x, y, cx, y + size), page_index=page)


def _blocks(lines, source="ocr"):
    doc = Document(pages=(Page(index=0, width=W, height=H, lines=tuple(lines), text_source=source),))
    return structure.build_blocks(layout.reading_order(doc), doc)


BODY = ["The pantry shelf is easier to keep in order when every jar has a label on it and",
        "the oldest packets sit at the front where you will see them first every morning."]


def _list_page(markers, marker_gap=7.0):
    lines, y = [], 100.0
    for t in BODY:
        lines.append(_ocr_line(t.split(), 64, y))
        y += 15
    y += 8
    items = [("Rinse the lentils under cold water until it", "runs clear."),
             ("Chop two onions and two cloves of garlic.", None),
             ("Warm the stock in a separate pan before you", "start cooking."),
             ("Season to taste.", None)]
    for m, (first, wrap) in zip(markers, items):
        lines.append(_ocr_line([m] + first.split(), 70, y, gaps={1: marker_gap}))
        y += 15
        if wrap:
            lines.append(_ocr_line(wrap.split(), 70 + 5.5 + marker_gap, y))
            y += 15
    y += 8
    lines.append(_ocr_line("Keep the list on the fridge door so everyone can add to it.".split(), 64, y))
    return lines


def test_mixed_bullet_lookalikes_form_one_ocr_list():
    blocks = _blocks(_list_page(["e", "©", "«", "o"]))
    items = [b for b in blocks if b.kind == BlockKind.LIST_ITEM]
    assert len(items) == 4, [(b.kind, b.text) for b in blocks]
    assert len({b.list_info.list_id for b in items}) == 1
    assert items[0].text == "Rinse the lentils under cold water until it runs clear."
    assert items[3].text == "Season to taste."
    assert all(not b.list_info.ordered for b in items)


def test_bullet_lookalikes_on_text_layer_pages_are_unchanged():
    blocks = _blocks(_list_page(["e", "©", "«", "o"]), source="pdf")
    assert not any(b.kind == BlockKind.LIST_ITEM for b in blocks)


def test_letter_lookalike_needs_a_wide_gap():
    # "e" / "o" followed by an ordinary word space are words (Spanish "and" / "or").
    blocks = _blocks(_list_page(["e", "o", "e", "o"], marker_gap=0.28 * 11))
    assert not any(b.kind == BlockKind.LIST_ITEM for b in blocks)
    assert any(b.text.startswith("e Rinse") for b in blocks)


def test_wrapped_step_line_with_noisy_size_is_not_a_heading():
    lines = [_ocr_line(BODY[0].split(), 64, 100), _ocr_line(BODY[1].split(), 64, 115),
             _ocr_line("1. Preheat the oven and grease a baking tray with".split(), 70, 138, gaps={1: 8}),
             # wrapped line of step 1, measured too large by OCR
             _ocr_line("a little olive oil".split(), 88, 153, size=13.5),
             _ocr_line("2. Chop the onions finely.".split(), 70, 170, gaps={1: 8}),
             _ocr_line("3. Roast the vegetables.".split(), 70, 185, gaps={1: 8})]
    blocks = _blocks(lines)
    assert not any(b.kind == BlockKind.HEADING for b in blocks), [(b.kind, b.text) for b in blocks]
    steps = [b for b in blocks if b.kind == BlockKind.LIST_ITEM]
    assert [b.list_info.ordered for b in steps] == [True] * 3
    assert any(b.text.endswith("a little olive oil") for b in blocks)


def _heading_page(sizes, source):
    lines, y = [], 80.0
    for k, s in enumerate(sizes):
        lines.append(_ocr_line(["Section", f"{'ABCDEFG'[k]}"], 64, y, size=s))
        y += s + 10
        for t in BODY:
            lines.append(_ocr_line(t.split(), 64, y))
            y += 15
        y += 12
    return _blocks(lines, source=source)


def test_ocr_heading_levels_tolerate_size_noise():
    # One heading style measured at 16.0 and 17.5, another at 13.0.
    heads = [b for b in _heading_page([16.0, 13.0, 17.5, 13.0], "ocr") if b.kind == BlockKind.HEADING]
    assert [b.level for b in heads] == [1, 2, 1, 2]
    # Text-layer sizes are exact: 16 and 17.5 stay distinct styles.
    heads = [b for b in _heading_page([16.0, 13.0, 17.5, 13.0], "pdf") if b.kind == BlockKind.HEADING]
    assert [b.level for b in heads] == [2, 3, 1, 3]


# --------------------------------------------------------------------------- extract stage, no Tesseract
#
# The OCR output is faked with the rawdict of the text page that was scanned, so word
# boxes and the raster agree as they do with real OCR.

def _text_scan(lines, size=14.0, font="helv", x=40, y0=120, columns=None):
    """(scanned image-only page, rawdict of the source text page)."""
    src = fitz.open()
    page = src.new_page(width=W, height=H)
    for i, t in enumerate(lines):
        _put(page, x, y0 + i * size * 1.8, t, font, size)
    for cx, col, width in (columns or []):       # justified columns
        for i, t in enumerate(col):
            words = t.split()
            gap = (width - _words_width(words, font, size)) / max(1, len(words) - 1)
            _draw_words(page, cx, y0 + i * size * 1.8, words, font, size, gap)
    raw = page.get_text("rawdict", flags=extract._TEXT_FLAGS)
    png = page.get_pixmap(dpi=200).tobytes("png")
    src.close()
    doc = fitz.open()
    doc.new_page(width=W, height=H).insert_image(fitz.Rect(0, 0, W, H), stream=png)
    return doc, raw


def _ocr_lines(monkeypatch, doc, raw):
    monkeypatch.setattr(extract, "_ocr_textpage_raw", lambda page, engine, dpi: raw)
    return extract._lines_from_ocr(doc[0], extract._OcrEngine(tessdata="/fake", language="eng"), 200)


def _all_lines(raw):
    return [ln for b in raw["blocks"] if b.get("type") == 0 for ln in b["lines"]]


def test_missed_word_space_is_restored(monkeypatch):
    doc, raw = _text_scan(["Add 250 g of flour and 2 cloves of garlic."])
    for ln in _all_lines(raw):        # Tesseract read "250g" and "2cloves" as single words
        for sp in ln["spans"]:
            chars = sp["chars"]
            text = "".join(c["c"] for c in chars)
            for word in ("250 g", "2 cloves"):
                k = text.find(word)
                if k >= 0:
                    i = k + word.index(" ")
                    del chars[i]
                    text = text[:i] + text[i + 1:]
    assert "250g" in "".join(c["c"] for ln in _all_lines(raw) for sp in ln["spans"] for c in sp["chars"])
    lines = _ocr_lines(monkeypatch, doc, raw)
    assert [ln.text for ln in lines] == ["Add 250 g of flour and 2 cloves of garlic."]


def test_ocr_sizes_come_from_the_ink(monkeypatch):
    doc, raw = _text_scan(["The household ledger keeps every bill in one place.", "Water the herbs."])
    for k, ln in enumerate(_all_lines(raw)):     # Tesseract's width-fitted sizes: noisy
        for j, sp in enumerate(ln["spans"]):
            sp["size"] = (9.0, 18.0)[(k + j) % 2]
    lines = _ocr_lines(monkeypatch, doc, raw)
    assert [ln.text for ln in lines] == ["The household ledger keeps every bill in one place.", "Water the herbs."]
    for ln in lines:
        assert 12.5 <= ln.size <= 15.5, (ln.text, ln.size)
        assert len({s.size for s in ln.spans}) == 1


def test_line_read_across_a_gutter_is_split(monkeypatch):
    left = ["Spring came early this year and the tomatoes", "went into the ground two weeks before the",
            "usual date, which suits them well enough."]
    right = ["Pick beans every other day so the plants", "keep producing. Older pods turn tough and",
             "stringy, and then the plant stops flowering."]
    doc, raw = _text_scan([], size=11.0, columns=[(40, left, 245), (295, right, 245)])
    # Tesseract-style: one line per row, across the 10 pt gutter (narrower than 2 em)
    rows: dict = {}
    for ln in _all_lines(raw):
        rows.setdefault(round(ln["bbox"][3]), []).append(ln)
    blocks = []
    for _, lns in sorted(rows.items()):
        lns.sort(key=lambda l: l["bbox"][0])
        spans = []
        for k, l in enumerate(lns):
            if k:
                c = l["spans"][0]["chars"][0]
                space = {"c": " ", "bbox": (lns[k - 1]["bbox"][2], c["bbox"][1], c["bbox"][0], c["bbox"][3]),
                         "origin": c["origin"]}
                spans.append({**l["spans"][0], "chars": [space]})
            spans.extend(l["spans"])
        bbox = (lns[0]["bbox"][0], min(l["bbox"][1] for l in lns), lns[-1]["bbox"][2], max(l["bbox"][3] for l in lns))
        blocks.append({"type": 0, "bbox": bbox, "lines": [{"dir": (1.0, 0.0), "wmode": 0, "bbox": bbox, "spans": spans}]})
    raw = {**raw, "blocks": blocks}
    assert len(_all_lines(raw)) == 3
    lines = _ocr_lines(monkeypatch, doc, raw)
    assert sorted(ln.text for ln in lines) == sorted(left + right)


def test_ocr_sizes_snap_to_document_classes():
    def line(size, text="word " * 6):
        return Line(spans=(Span(text=text, bbox=BBox(0, 0, 10, 10), size=size),), bbox=BBox(0, 0, 10, 10),
                    page_index=0)
    ocr = Page(index=0, width=W, height=H, text_source="ocr",
               lines=(line(10.5), line(11.0), line(11.0), line(11.0), line(11.5), line(16.0), line(17.0),
                      line(9.9, "one trip.")))
    pdf = Page(index=1, width=W, height=H, lines=(line(10.5),))
    out = extract._snap_ocr_sizes([ocr, pdf])
    sizes = [ln.size for ln in out[0].lines]
    assert sizes[:5] == [11.0] * 5
    assert sizes[5] == sizes[6] and 16.0 <= sizes[5] <= 17.0
    assert sizes[7] == 11.0           # short line: wider tolerance
    assert out[1] is pdf


# --------------------------------------------------------------------------- real OCR (Tesseract)

@pytest.fixture
def real_ocr(monkeypatch):
    monkeypatch.delenv("CODEX_OCR", raising=False)
    assert _tesseract_ready(), "CODEX_REQUIRE_TESSERACT=1 but Tesseract language data is missing"


@requires_tesseract
def test_scan_mixed_bullets_form_one_list(tmp_path, real_ocr):
    synth = build("recipe_mixed", "skewed")
    data, blocks = run_scan(synth, tmp_path)
    section = _section(data["blocks"], "What you need", "Method")
    items = [b for b in section if b["type"] == "li"]
    assert len(items) >= 4, [(b["type"], b["content"]) for b in section]
    assert len({b["list"]["list_id"] for b in items}) == 1
    assert not any(str(b["content"])[:2] in ("e ", "o ", "* ", "+ ", "@ ", "© ") for b in items)


@requires_tesseract
def test_scan_numbered_steps_and_heading_levels(tmp_path, real_ocr):
    synth = build("recipe", "clean")
    data, blocks = run_scan(synth, tmp_path)
    steps = [b for b in _section(data["blocks"], "Method", "Storing") if b["type"] == "li"]
    assert len(steps) == 4 and all(b["list"]["ordered"] for b in steps)
    m = scoring.score_document(synth.expected, blocks)
    assert m["headings"]["f1"] == 1.0, [b for b in blocks if b["type"].startswith("h")]
    assert m["segmentation"]["f1"] >= 0.95


@requires_tesseract
def test_scan_heading_levels_on_a_skewed_noisy_scan(tmp_path, real_ocr):
    synth = build("recipe", "skewed")
    m = score_scan(synth, tmp_path)
    assert m["headings"]["f1"] >= 0.85
    assert m["lists"]["f1"] >= 0.8
    assert m["segmentation"]["f1"] >= 0.9


@requires_tesseract
def test_scan_two_columns_with_a_narrow_gutter(tmp_path, real_ocr):
    synth = build("narrow_gutter", "skewed")
    m = score_scan(synth, tmp_path)
    assert m["order"]["score"] >= 0.95, m["order"]
    assert m["segmentation"]["f1"] >= 0.9
    assert m["headings"]["f1"] == 1.0


@requires_tesseract
def test_scan_word_spaces(tmp_path, real_ocr):
    synth = build("recipe", "tight", tight_space=0.8)
    _, blocks = run_scan(synth, tmp_path)
    text = " ".join(b["text"] for b in blocks)
    for phrase in ("250 g of dried lentils", "2 cloves of garlic", "a large pot"):
        assert phrase in text, text
    assert scoring.score_document(synth.expected, blocks)["text"]["f1"] >= 0.98


@requires_tesseract
def test_scan_spanish_e_and_o_stay_words(tmp_path, real_ocr):
    synth = build("spanish", "clean")
    data, blocks = run_scan(synth, tmp_path)
    paras = [b["text"] for b in blocks if b["type"] == "p"]
    assert any(p.startswith("o bien reparte") for p in paras), paras
    assert any(p.startswith("e Isabel se encarga") for p in paras), paras
    items = [b for b in blocks if b["type"] == "li"]
    assert len(items) == 3


# --------------------------------------------------------------------------- mixed documents, missed text

def _heading_lines(sizes, page, bold=False):
    lines, y = [], 80.0
    for k, s in enumerate(sizes):
        ln = _ocr_line(["Section", f"{'ABCDEFG'[k]}{page}"], 64, y, size=s, page=page)
        if bold:
            ln = Line(spans=tuple(Span(text=sp.text, bbox=sp.bbox, size=sp.size, font="Helvetica-Bold", bold=True)
                                  for sp in ln.spans), bbox=ln.bbox, page_index=page)
        lines.append(ln)
        y += s + 10
        for t in BODY:
            lines.append(_ocr_line(t.split(), 64, y, page=page))
            y += 15
        y += 12
    return lines


def _levels(pages):
    doc = Document(pages=tuple(Page(index=i, width=W, height=H, lines=tuple(lines), text_source=src)
                               for i, (lines, src) in enumerate(pages)))
    blocks = structure.build_blocks(layout.reading_order(doc), doc)
    return [(b.page_index, b.level) for b in blocks if b.kind == BlockKind.HEADING]


def test_heading_levels_merge_across_text_layer_and_ocr_pages():
    # Same two heading styles: bold 18/14 pt in the text layer, measured 17/15 pt (no
    # weight) on the scan.
    text_page = (_heading_lines([18.0, 14.0, 14.0], 0, bold=True), "pdf")
    scan_page = (_heading_lines([17.0, 15.0, 15.0], 1), "ocr")
    assert _levels([text_page, scan_page]) == [(0, 1), (0, 2), (0, 2), (1, 1), (1, 2), (1, 2)]


def test_heading_levels_of_text_layer_documents_are_unchanged():
    # Without OCR pages sizes are exact: 18/17 and 15/14 stay distinct styles, bold counts.
    pages = [(_heading_lines([18.0, 14.0, 14.0], 0, bold=True), "pdf"), (_heading_lines([17.0, 15.0, 15.0], 1), "pdf")]
    assert _levels(pages) == [(0, 1), (0, 4), (0, 4), (1, 2), (1, 3), (1, 3)]


def test_uncovered_text_regions_are_found(tmp_path):
    src = fitz.open()
    page = src.new_page(width=W, height=H)
    _put(page, 60, 110, "Bringing Order to the Kitchen", "hebo", 26)
    for i, t in enumerate(BODY):
        _put(page, 60, 160 + i * 15, t[:60], "tiro", 11)
    raw = page.get_text("rawdict", flags=extract._TEXT_FLAGS)
    png = page.get_pixmap(dpi=200).tobytes("png")
    src.close()
    doc = fitz.open()
    scan = doc.new_page(width=W, height=H)
    scan.insert_image(fitz.Rect(0, 0, W, H), stream=png)
    scan.draw_line((60, 300), (500, 300), width=0.6)              # a rule: not text
    for x, y in ((100, 400), (300, 520), (450, 650)):               # dust
        scan.draw_circle((x, y), 0.4, fill=(0, 0, 0))
    scan.draw_rect(fitz.Rect(100, 600, 300, 760), fill=(0.2, 0.2, 0.2))   # a photo: not text
    doc = fitz.open("pdf", doc.tobytes())
    raster = extract._OcrRaster.of(doc[0], 300)
    # Page OCR that missed the title: drop the line holding it
    raw["blocks"] = [b for b in raw["blocks"] if not any(
        "Kitchen" in "".join(c["c"] for sp in ln["spans"] for c in sp["chars"]) for ln in b.get("lines", []))]
    regions = extract._uncovered_regions(raw, raster, doc[0].rect)
    assert len(regions) == 1, regions
    r = regions[0]
    assert r.y0 < 95 and r.y1 > 112 and r.x0 < 62 and r.x1 > 380
    # With every line covered there is nothing to recover.
    full = fitz.open()
    p2 = full.new_page(width=W, height=H)
    _put(p2, 60, 110, "Bringing Order to the Kitchen", "hebo", 26)
    raw_full = p2.get_text("rawdict", flags=extract._TEXT_FLAGS)
    assert extract._uncovered_regions(raw_full, extract._OcrRaster.of(p2, 300), p2.rect) == []


@requires_tesseract
@pytest.mark.parametrize("doc,variant", [("magazine", "clean"), ("magazine", "skewed"),
                                         ("magazine_single", "skewed"), ("magazine_single", "tight")])
def test_scan_display_title_is_recovered(tmp_path, real_ocr, doc, variant):
    synth = build(doc, variant)
    data, blocks = run_scan(synth, tmp_path)
    heads = [(b["type"], b["text"]) for b in blocks if b["type"].startswith("h")]
    assert heads[0] == ("h1", synth.expected[0]["text"]), heads
    assert [h for h, _ in heads[1:]] == ["h2", "h2"], heads
    m = scoring.score_document(synth.expected, blocks)
    assert m["headings"]["f1"] == 1.0 and m["order"]["score"] >= 0.95


@requires_tesseract
def test_mixed_text_layer_and_scan_share_heading_levels(tmp_path, real_ocr):
    style = Style()
    pdf = fitz.open()
    expected: list = []
    for k, scanned in enumerate((False, True)):
        src = fitz.open()
        page = src.new_page(width=W, height=H)
        f = _Flow(page, style, MARGIN, W - MARGIN, MARGIN, expected)
        f.heading(2, ("Keeping the pantry tidy", "Planning the meals")[k])
        f.para(BODY[0] + " " + BODY[1])
        f.heading(3, ("Labels and jars", "Shopping lists")[k])
        f.para("A short list on the fridge saves arguments and keeps the week calm for everyone.")
        if scanned:
            pdf.new_page(width=W, height=H).insert_image(fitz.Rect(0, 0, W, H), stream=_scan(page, dpi=300))
        else:
            pdf.insert_pdf(src)
        src.close()
    path = tmp_path / "mixed.pdf"
    pdf.save(str(path))
    from codex_engine import pipeline
    out = pipeline.run(path)
    data = out.manifest.model_dump(mode="json") if hasattr(out.manifest, "model_dump") else out.manifest
    heads = [(b["type"], b["content"]) for b in data["blocks"] if b["type"].startswith("h")]
    assert [h for h, _ in heads] == ["h1", "h2", "h1", "h2"], heads
