"""
Deterministic generator for the HOLDOUT set (engine/gold/holdout/).

The holdout set is a second, harder collection of synthetic documents in the same
ground-truth format as the gold set (see ../README.md, "Holdout set"). Parser authors do
not tune against it; the orchestrator scores it at the end of a phase to detect
overfitting to the gold set.

As in ../generate.py, each case is ONE spec: the same runs of text are drawn into the PDF
and written to the expected JSON, so the expected output never comes from extracting the
PDF. Running the generator twice yields byte-identical files.

Writes (relative to the output directory, default: this directory):
    pdfs/<id>.pdf, expected/<id>.json, index.json

Usage (from the repo root):
    PYTHONPATH=engine venv/bin/python engine/gold/holdout/generate.py [--out DIR]

Spec conventions used below:
  * A run is ``(text, style)``. Styles: r/b/i/bi (Helvetica), sr/sb/si (Times). A style
    ending in ``^`` is a superscript (footnote marker) of that style.
  * ``|`` inside a word marks an allowed hyphenation point. If the wrapper breaks there,
    the PDF shows ``head-`` at the line end; the expected text never contains ``|`` or the
    soft hyphen. Real compound hyphens (``calidad-precio``) carry no ``|`` and are never
    broken.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Union

import fitz

HOLDOUT_DIR = Path(__file__).resolve().parent

# Import the gold generator by path for its constants and image helper. (A plain
# ``import generate`` would resolve to this very file.) Its output is not affected.
_spec = importlib.util.spec_from_file_location("codex_gold_generate", HOLDOUT_DIR.parent / "generate.py")
gold = importlib.util.module_from_spec(_spec)
sys.modules.setdefault(_spec.name, gold)
_spec.loader.exec_module(gold)

FORMAT_VERSION = gold.FORMAT_VERSION
FIXED_DATE = gold.FIXED_DATE
SOURCE = "synthetic holdout (engine/gold/holdout/generate.py)"

A5 = (420.0, 595.0)
A4 = (595.0, 842.0)
LETTER = (612.0, 792.0)
LEADING = 1.35

FONTS = {
    "r": fitz.Font("helv"), "b": fitz.Font("hebo"), "i": fitz.Font("heit"), "bi": fitz.Font("hebi"),
    "sr": fitz.Font("tiro"), "sb": fitz.Font("tibo"), "si": fitz.Font("tiit"),
}
SUP_SCALE, SUP_RISE = 0.62, 0.38
GRAY = (0.45, 0.45, 0.45)

Run = tuple[str, str]
Word = list[Run]


def _font(style: str) -> tuple[fitz.Font, bool]:
    sup = style.endswith("^")
    return FONTS[style.rstrip("^")], sup


def text_width(text: str, style: str, size: float) -> float:
    font, sup = _font(style)
    return font.text_length(text, fontsize=size * (SUP_SCALE if sup else 1.0))


def clean(runs: list[Run]) -> str:
    """Expected logical text of a list of runs: drop hyphenation marks, collapse spaces."""
    text = "".join(t for t, _ in runs).replace("|", "")
    return re.sub(r"\s+", " ", text).strip()


def words_of(runs: list[Run]) -> list[Word]:
    """Split runs into words. A run that starts without whitespace glues onto the previous
    word (e.g. a superscript footnote marker after ``fridge.``)."""
    words: list[Word] = []
    cur: Word = []
    for text, style in runs:
        for piece in re.split(r"(\s+)", text):
            if not piece:
                continue
            if piece.isspace():
                if cur:
                    words.append(cur)
                    cur = []
            else:
                cur.append((piece, style))
    if cur:
        words.append(cur)
    return words


_ES_VOWELS = set("aeiouáéíóúü")
_ES_KEEP = {"bl", "br", "cl", "cr", "dr", "fl", "fr", "gl", "gr", "pl", "pr", "tr", "ch", "ll", "rr"}


def es_hyphenate(text: str) -> str:
    """Mark Spanish hyphenation points with ``|`` (simple V-CV and VC-CV syllable rules).

    Only words of 6+ letters without explicit marks or real hyphens are marked, and both
    parts keep at least two letters. Used to make line-end hyphenation realistic and
    frequent; the expected text is unaffected because ``|`` is removed by ``clean``.
    """
    def word(w: str) -> str:
        if "|" in w or "-" in w or sum(ch.isalpha() for ch in w) < 6:
            return w
        low = w.lower()
        cuts = []
        for i in range(2, len(w) - 2):
            a, b, c = low[i - 1], low[i], low[i + 1]
            if not (a.isalpha() and b.isalpha() and c.isalpha()):
                continue
            if a in _ES_VOWELS and b not in _ES_VOWELS and c in _ES_VOWELS:
                cuts.append(i)
            elif (a in _ES_VOWELS and b not in _ES_VOWELS and c not in _ES_VOWELS
                  and i + 2 < len(w) and low[i + 2] in _ES_VOWELS):
                cuts.append(i if low[i:i + 2] in _ES_KEEP else i + 1)
        cuts = [k for k in sorted(set(cuts)) if k >= 2 and len(w.rstrip(".,;:!?")) - k >= 2]
        for k in reversed(cuts):
            w = w[:k] + "|" + w[k:]
        return w

    return re.sub(r"\S+", lambda m: word(m.group(0)), text)


def word_width(word: Word, size: float) -> float:
    return sum(text_width(t.replace("|", ""), s, size) for t, s in word)


def pattern_pixmap(w: int, h: int, variant: int) -> fitz.Pixmap:
    """Small deterministic raster; ``variant`` changes colours so images differ."""
    data = bytearray()
    for y in range(h):
        for x in range(w):
            a = (x * 255) // w
            b = (y * 255) // h
            stripe = 40 if ((x + y * variant) // 6) % 2 else 0
            data += bytes(((a + 60 * variant) % 256, (b + stripe) % 256, (200 - 30 * variant) % 256))
    return fitz.Pixmap(fitz.csRGB, w, h, bytes(data), False)


# --------------------------------------------------------------------------- canvas

class Canvas:
    """A document with lazily created pages and layered text writers.

    Text is collected per (page, layer, colour) and written at ``finish`` in sorted order,
    so a case can control the content-stream order independently of the reading order
    (e.g. a masthead written after the body, furniture written first). Shapes and images
    are written immediately, i.e. before all text.
    """

    def __init__(self, size: tuple[float, float]):
        self.w, self.h = size
        self.doc = fitz.open()
        self.writers: dict[tuple, fitz.TextWriter] = {}

    def page(self, n: int) -> fitz.Page:
        while self.doc.page_count <= n:
            self.doc.new_page(width=self.w, height=self.h)
        return self.doc[n]

    def text(self, page: int, x: float, baseline: float, text: str, style: str, size: float,
             layer: int = 0, color: tuple = (0, 0, 0)) -> float:
        """Draw ``text`` with its baseline at ``baseline``; return the x where it ends."""
        p = self.page(page)
        key = (page, layer, color)
        if key not in self.writers:
            self.writers[key] = fitz.TextWriter(p.rect, color=color)
        font, sup = _font(style)
        fs = size * (SUP_SCALE if sup else 1.0)
        y = baseline - (size * SUP_RISE if sup else 0.0)
        _, end = self.writers[key].append((x, y), text, font=font, fontsize=fs)
        return end.x

    def centered(self, page: int, baseline: float, text: str, style: str, size: float, **kw) -> None:
        w = text_width(text, style, size)
        self.text(page, (self.w - w) / 2, baseline, text, style, size, **kw)

    def image(self, page: int, rect: fitz.Rect, variant: int) -> None:
        self.page(page).insert_image(rect, pixmap=pattern_pixmap(48, 32, variant))

    def box(self, page: int, rect: fitz.Rect, fill=None, stroke=None, width: float = 0.6) -> None:
        self.page(page).draw_rect(rect, color=stroke, fill=fill, width=width)

    def rule(self, page: int, x0: float, x1: float, y: float, width: float = 0.5) -> None:
        self.page(page).draw_line((x0, y), (x1, y), color=(0, 0, 0), width=width)

    def finish(self) -> bytes:
        for (page, _layer, _color), writer in sorted(self.writers.items(), key=lambda kv: kv[0]):
            writer.write_text(self.doc[page])
        self.doc.set_metadata({
            "title": "", "author": "", "subject": "", "keywords": "",
            "creator": "codex holdout generator", "producer": "codex holdout generator",
            "creationDate": FIXED_DATE, "modDate": FIXED_DATE,
        })
        self.doc.subset_fonts()
        _fix_non_bmp_tounicode(self.doc)
        data = self.doc.tobytes(garbage=4, deflate=True, deflate_images=True, deflate_fonts=True,
                                no_new_id=True)
        self.doc.close()
        return data


_CMAP_ENTRY = re.compile(r"<([0-9a-fA-F]+)>[ \t]*<([0-9a-fA-F]+)>(?:[ \t]*<([0-9a-fA-F]+)>)?")


def _fix_non_bmp_tounicode(doc: fitz.Document) -> None:
    """Rewrite ToUnicode CMaps that map to code points above U+FFFF.

    MuPDF's emoji fallback font is written with destinations such as ``<1f33f>``, which
    is not valid UTF-16BE, so extractors read a wrong character. A real Google Docs export
    maps emoji correctly, so the CMap is rewritten with surrogate pairs.
    """
    for xref in range(1, doc.xref_length()):
        if doc.xref_get_key(xref, "Subtype")[1] != "/Type0":
            continue
        kind, ref = doc.xref_get_key(xref, "ToUnicode")
        if kind != "xref":
            continue
        tu = int(ref.split()[0])
        cmap = doc.xref_stream(tu).decode("latin-1")
        mapping: dict[int, int] = {}
        bad = False
        for section in re.findall(r"beginbf(char|range)(.*?)endbf\1", cmap, flags=re.S):
            kind_, body = section
            for m in _CMAP_ENTRY.finditer(body):
                if kind_ == "char":
                    src, dst = int(m.group(1), 16), m.group(2)
                    if len(dst) > 4 and len(dst) % 4:
                        bad = True
                        mapping[src] = int(dst, 16)
                    else:
                        mapping[src] = ord(bytes.fromhex(dst).decode("utf-16-be")[0])
                else:
                    lo, hi, dst = int(m.group(1), 16), int(m.group(2), 16), m.group(3)
                    if len(dst) > 4 and len(dst) % 4:
                        bad = True
                        start = int(dst, 16)
                    else:
                        start = ord(bytes.fromhex(dst).decode("utf-16-be")[0])
                    for k in range(hi - lo + 1):
                        mapping[lo + k] = start + k
        if not bad:
            continue
        items = sorted(mapping.items())
        out = ["/CIDInit /ProcSet findresource begin", "12 dict begin", "begincmap",
               "/CIDSystemInfo <</Registry(Adobe)/Ordering(UCS)/Supplement 0>> def",
               "/CMapName /Adobe-Identity-UCS def", "/CMapType 2 def",
               "1 begincodespacerange", "<0000> <FFFF>", "endcodespacerange"]
        for i in range(0, len(items), 100):
            chunk = items[i:i + 100]
            out.append(f"{len(chunk)} beginbfchar")
            out += [f"<{src:04x}> <{chr(cp).encode('utf-16-be').hex()}>" for src, cp in chunk]
            out.append("endbfchar")
        out += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
        doc.update_stream(tu, ("\n".join(out) + "\n").encode("ascii"))


# --------------------------------------------------------------------------- flow layout

@dataclass
class Frame:
    page: int
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0


FrameSource = Union[list[Frame], Callable[[int], Frame]]


class Flow:
    """Flows paragraphs line by line through a sequence of frames (columns / pages).

    A paragraph that does not fit continues in the next frame and is re-wrapped to that
    frame's width, which is how a column or page break splits a paragraph.
    """

    def __init__(self, canvas: Canvas, frames: FrameSource, style: str = "r"):
        self.c = canvas
        self._frames = frames
        self.i = 0
        self.y = self.frame.y0
        self.style = style
        self.hyphenated: list[str] = []

    def _get(self, i: int) -> Frame:
        if callable(self._frames):
            return self._frames(i)
        if i >= len(self._frames):
            raise RuntimeError("content overflows the last frame; shorten the case or add frames")
        return self._frames[i]

    @property
    def frame(self) -> Frame:
        return self._get(self.i)

    def advance(self) -> None:
        self.i += 1
        self.y = self.frame.y0

    def fits(self, h: float) -> bool:
        return self.y + h <= self.frame.y1 + 0.01

    def gap(self, h: float) -> None:
        self.y += h

    # ------------------------------------------------------------------
    def para(self, runs: list[Run], size: float, *, leading: float = LEADING, align: str = "left",
             indent: Callable[[int], float] = lambda i: 0.0, space_after: Optional[float] = None,
             marker: Optional[str] = None, marker_x: float = 0.0, marker_style: Optional[str] = None,
             keep_with: float = 0.0, layer: int = 0) -> dict:
        """Draw one paragraph; return where it started/ended (frame index, page)."""
        words = words_of(runs)
        line_h = size * leading
        space = text_width(" ", "r", size)
        first = last = None
        n_line = 0
        idx = 0
        while idx < len(words):
            if not self.fits(line_h + (keep_with if n_line == 0 else 0.0)):
                self.advance()
            f = self.frame
            ind = indent(n_line)
            width = f.width - ind
            line: list[Word] = []
            w = 0.0
            while idx < len(words):
                word = words[idx]
                sp = space if line else 0.0
                ww = word_width(word, size)
                if w + sp + ww <= width:
                    line.append(word)
                    w += sp + ww
                    idx += 1
                    continue
                if len(word) == 1 and "|" in word[0][0]:
                    text, st = word[0]
                    pieces = text.split("|")
                    for k in range(len(pieces) - 1, 0, -1):
                        head = "".join(pieces[:k]) + "-"
                        hw = text_width(head, st, size)
                        if w + sp + hw <= width:
                            line.append([(head, st)])
                            w += sp + hw
                            words[idx] = [("|".join(pieces[k:]), st)]
                            self.hyphenated.append(head + "".join(pieces[k:]))
                            break
                if not line:
                    raise RuntimeError(f"word too long for frame: {word}")
                break
            last_line = idx >= len(words)
            baseline = self.y + size
            if marker and n_line == 0:
                self.c.text(f.page, f.x0 + marker_x, baseline, marker, marker_style or self.style, size,
                            layer=layer)
            x = f.x0 + ind
            if align == "center":
                x = f.x0 + (f.width - w) / 2
            if align == "justify" and not last_line and len(line) > 1:
                extra = (width - sum(word_width(wd, size) for wd in line)) / (len(line) - 1)
                for wd in line:
                    xx = x
                    for t, st in wd:
                        xx = self.c.text(f.page, xx, baseline, t.replace("|", ""), st, size, layer=layer)
                    x += word_width(wd, size) + extra
            else:
                self._draw_left(line, x, baseline, size, layer)
            first = first or (self.i, f.page)
            last = (self.i, f.page)
            self.y += line_h
            n_line += 1
        if space_after is None:
            space_after = size * 0.5
        self.y += space_after
        return {"first": first, "last": last, "lines": n_line}

    def _draw_left(self, line: list[Word], x: float, baseline: float, size: float, layer: int) -> None:
        """Draw a line as same-style segments with real space glyphs between words."""
        segs: list[list] = []
        for wi, wd in enumerate(line):
            for pi, (t, st) in enumerate(wd):
                if wi > 0 and pi == 0:
                    segs[-1][0] += " "
                if segs and segs[-1][1] == st:
                    segs[-1][0] += t
                else:
                    segs.append([t, st])
        f = self.frame
        for t, st in segs:
            x = self.c.text(f.page, x, baseline, t.replace("|", ""), st, size, layer=layer)

    def heading(self, runs: list[Run], size: float, *, before: Optional[float] = None,
                after: Optional[float] = None, body: float = 11.0, align: str = "left") -> dict:
        if self.y > self.frame.y0 + 0.01:
            self.gap(size * 0.6 if before is None else before)
        return self.para(runs, size, leading=1.2, keep_with=2 * body * LEADING, align=align,
                         space_after=size * 0.45 if after is None else after)


# --------------------------------------------------------------------------- case plumbing

class Expect:
    """Ordered expected blocks, recorded next to the drawing calls that produce them."""

    def __init__(self):
        self.blocks: list[dict] = []

    def add(self, type_: str, runs: Union[list[Run], str] = "") -> list[Run]:
        if isinstance(runs, str):
            runs = [(runs, "r")] if runs else []
        self.blocks.append({"type": type_, "text": "" if type_ == "image" else clean(runs)})
        return runs


def R(text: str, style: str = "r") -> list[Run]:
    return [(text, style)]


def single_column(size: tuple[float, float], mx: float, top: float, bottom: float,
                  first_page: int = 0) -> Callable[[int], Frame]:
    w, h = size
    return lambda i: Frame(first_page + i, mx, top, w - mx, h - bottom)


# --------------------------------------------------------------------------- cases
# Every case returns dict(id, description, notes, canvas, expect, extra).


def case_spanish_prose():
    c, e = Canvas(A5), Expect()
    fl = Flow(c, single_column(A5, 60, 55, 55), style="sr")
    body = 11.0

    def h(level, text):
        fl.heading(e.add(f"h{level}", R(text, "sb")), {1: 20.0, 2: 14.0}[level])

    def p(text):
        fl.para(e.add("p", R(es_hyphenate(text), "sr")), body)

    h(1, "Cómo organizar la semana sin agobios")
    p("Organizar una casa no consiste en hacerlo todo, sino en decidir qué es impor|tante esta semana "
      "y qué puede esperar. Cuando las tareas viven solo en la cabeza de una persona, el can|sancio "
      "aparece mucho antes de que termine el lunes.")
    h(2, "¿Por qué planificar?")
    p("¿Cuántas veces hemos llegado al viernes con la sensación de no haber avan|zado? Una plani|fica|ción "
      "sencilla, escrita en un papel o en una apli|cación compar|tida, reduce esa sensación porque hace "
      "visibles las respon|sabi|lidades de cada miembro de la familia.")
    p("¡No hace falta un sistema perfecto! Basta con reservar quince minutos el domingo por la tarde, "
      "revisar el calen|dario de la semana y anotar las citas médicas, los cumple|años y las reuniones "
      "del colegio.")
    h(2, "La compra y la despensa")
    p("Antes de ir al mercado conviene revisar la despensa y el frigo|rífico. Una lista organi|zada por "
      "secciones, como frutería, pana|dería y limpieza, evita recorrer los pasillos dos veces, ahorra "
      "dinero a final de mes y mejora la relación calidad-precio de cada compra.")
    p("En muchas casas el año se divide en temporadas: en otoño se preparan conservas de tomate y en "
      "diciembre se compran con antelación los ingre|dientes del turrón. Pequeñas deci|siones como "
      "estas hacen que la cocina funcione con menos prisas.")
    h(2, "Pequeños hábitos que ayudan")
    p("Dejar la ropa del día siguiente preparada, vaciar el lava|vajillas por la mañana o apuntar "
      "enseguida lo que se acaba son gestos mínimos. Sin embargo, repetidos cada día, liberan tiempo y "
      "atención para lo que de verdad importa.")
    p("Los niños también pueden participar: regar las plantas del balcón, poner la mesa o clasi|ficar el "
      "reci|claje son tareas adecuadas para su edad. Lo importante es que nadie sienta que carga en "
      "solitario con el peso de la casa, ni siquiera durante las semanas más compli|cadas del año.")
    if len(fl.hyphenated) < 5:
        raise RuntimeError(f"spanish case: expected >= 5 hyphenated breaks, got {fl.hyphenated}")
    return dict(
        id="ho01_spanish_prose",
        description="Spanish prose (Times) with accents, ñ, ¿¡, Spanish words hyphenated across line "
                    "breaks, and h1/h2 headings.",
        notes=("Line-final hyphens are soft and must be joined (listed in 'hyphenated_breaks'); "
               "'calidad-precio' is a real compound and keeps its hyphen. Accents, ñ and the opening "
               "marks ¿ ¡ are part of the words they precede."),
        canvas=c, expect=e, extra={"hyphenated_breaks": fl.hyphenated},
    )


def case_gdocs_recipe():
    c, e = Canvas(LETTER), Expect()
    fl = Flow(c, single_column(LETTER, 72, 72, 72), style="r")
    body = 11.0

    def label(emoji, text):
        fl.heading(e.add("h2", [(f"{emoji} {text}", "r")]), 20.0, before=14.0, after=6.0)

    def bullet(text):
        fl.para(e.add("li", R(text)), body, indent=lambda i: 36.0, marker="•", marker_x=18.0,
                space_after=2.0)

    def step(n, text):
        fl.para(e.add("li", R(text)), body, indent=lambda i: 36.0, marker=f"{n}.", marker_x=16.0,
                space_after=2.0)

    def p(runs):
        fl.para(e.add("p", runs), body, space_after=8.0)

    fl.heading(e.add("h1", R("Crema de calabaza asada")), 26.0, after=10.0)
    label("🌿", "Introducción")
    p(R("Esta crema es nuestra cena favorita de otoño: se prepara con verduras de temporada, se puede "
        "dejar hecha el domingo y aguanta bien en la nevera para las noches con menos tiempo."))
    label("📝", "Ingredientes")
    for t in ["1 kg de calabaza pelada y cortada en dados", "2 zanahorias medianas", "1 cebolla dulce",
              "750 ml de caldo de verduras", "100 ml de nata para cocinar o bebida de avena",
              "Sal, pimienta negra y una pizca de nuez moscada"]:
        bullet(t)
    fl.gap(6.0)
    fl.heading(e.add("h3", R("Para servir", "b")), 14.0, before=6.0, after=4.0)
    for t in ["Pipas de calabaza tostadas", "Un chorrito de aceite de oliva virgen extra"]:
        bullet(t)
    label("🍲", "Preparación")
    steps = [
        "Precalienta el horno a 200 °C y forra una bandeja grande con papel de hornear.",
        "Reparte la calabaza, las zanahorias y la cebolla en la bandeja, riégalas con un poco de aceite "
        "y ásalas durante 35 minutos, hasta que los bordes estén bien dorados.",
        "Pasa las verduras a una olla, añade el caldo caliente y cocina a fuego medio otros diez "
        "minutos para que los sabores se mezclen.",
        "Tritura con la batidora, incorpora la nata y ajusta de sal, pimienta y nuez moscada.",
    ]
    for n, t in enumerate(steps, 1):
        step(n, t)
    fl.gap(6.0)
    p([("Consejo: ", "b"), ("si la crema queda demasiado espesa, añade caldo poco a poco mientras "
                             "trituras; si queda líquida, déjala reducir unos minutos sin tapa.", "r")])
    label("💡", "Variaciones")
    p([("Nota: ", "b"), ("puedes sustituir la calabaza por boniato o añadir una manzana asada para "
                         "darle un toque dulce. La crema se conserva tres días en la nevera y se "
                         "congela sin problema en raciones individuales.", "r")])
    return dict(
        id="ho02_gdocs_recipe",
        description="Google-Docs-style Spanish recipe export: 26pt title, emoji-led 20pt section labels, "
                    "• ingredient lists, wrapped '1.' steps, bold run-in 'Consejo:'/'Nota:' paragraphs.",
        notes=("Emoji are real characters in the text layer and stay in the heading text, separated "
               "from the label by one space ('🌿 Introducción'). Headings are NOT bold (Google Docs "
               "default styles): title h1 26pt, section labels h2 20pt, 'Para servir' h3 14pt bold. "
               "Each ingredient and each step is one 'li' (markers stripped); the run-in 'Consejo:' "
               "and 'Nota:' paragraphs are 'p', not headings."),
        canvas=c, expect=e, extra={},
    )


def case_newsletter():
    c, e = Canvas(LETTER), Expect()
    W, mx, gutter = LETTER[0], 40.0, 16.0
    colw = (W - 2 * mx - 2 * gutter) / 3
    body = 9.5

    def cols(y0, y1):
        return [Frame(0, mx + k * (colw + gutter), y0, mx + k * (colw + gutter) + colw, y1) for k in range(3)]

    # Masthead (full width). Written on layer 1, i.e. AFTER the body in the content stream.
    e.add("h1", R("The Maple Court Bulletin", "b"))
    c.centered(0, 78, "The Maple Court Bulletin", "b", 30.0, layer=1)
    e.add("p", R("News and notes for the residents of Maple Court", "i"))
    c.centered(0, 100, "News and notes for the residents of Maple Court", "i", 11.0, layer=1)
    c.rule(0, mx, W - mx, 112, width=1.2)

    top = Flow(c, cols(126, 388))

    def h2(flow, text):
        flow.heading(e.add("h2", R(text, "b")), 13.0, body=body)

    def p(flow, text):
        flow.para(e.add("p", R(text)), body, space_after=5.0)

    h2(top, "Courtyard Garden Opens in May")
    p(top, "After two winters of planning, the shared garden in the inner courtyard will open on the "
           "first Saturday of May. Twelve raised beds have been built from reclaimed timber, and each "
           "household that signed up last autumn will receive a key to the tool shed.")
    p(top, "Beds are allocated for one season at a time. If you would rather share a bed with a "
           "neighbour, let the garden group know before the end of April so that the plan for the "
           "watering rota can take both households into account.")
    p(top, "A tap has been fitted next to the bike racks, and a rain barrel collects water from the "
           "roof of the shed. Please close the tap after use, because the pipe runs through the "
           "basement storage rooms.")
    h2(top, "New Recycling Schedule")
    p(top, "From the first of April the paper and cardboard collection moves from Tuesday to "
           "Thursday morning. Glass is still collected every second Monday, and the bins will be "
           "placed by the side gate on the evening before.")
    p(top, "Flattened boxes take up much less space. Large cardboard from deliveries can also be "
           "left in the marked cage in the basement, which the caretaker empties once a week.")
    h2(top, "Lost and Found")
    p(top, "A child's blue scooter, a set of three keys on a red ring and a folding umbrella with a "
           "wooden handle have been handed in since January. They are kept in the cupboard next to "
           "the caretaker's office.")
    p(top, "Anything not collected by the end of June will be donated to the charity shop on the "
           "high street, apart from keys, which are kept for a full year.")
    p(top, "If you lose something in the building, a short note on the board by the lifts is "
           "usually the fastest way to get it back.")

    # Full-width image band with caption.
    e.add("image")
    c.image(0, fitz.Rect(mx, 400, W - mx, 518), variant=1)
    cap = R("The courtyard beds after the March work day, before the soil was delivered.", "i")
    e.add("caption", cap)
    c.centered(0, 532, cap[0][0], "i", 8.5)

    bottom = Flow(c, cols(552, 742))
    h2(bottom, "Meet the Building Committee")
    p(bottom, "The committee has five members this year, elected at the winter meeting. They meet on "
              "the last Wednesday of each month in the community room, and every resident is welcome "
              "to attend and raise a topic for the agenda.")
    p(bottom, "Minutes are pinned to the notice board by the lifts within a week of each meeting. "
              "Questions can also be posted in the letterbox marked with the committee logo.")
    h2(bottom, "Dates for Your Calendar")
    p(bottom, "The spring clean of the shared stairwells takes place on the second Sunday of April, "
              "starting at ten. Gloves, bags and coffee will be provided, and the afternoon ends with "
              "soup in the courtyard if the weather allows.")
    p(bottom, "The window cleaners visit during the third week of May. Please clear your window sills "
              "the evening before.")
    h2(bottom, "From the Caretaker")
    p(bottom, "The lift in the east stairwell will be serviced on the morning of the twelfth. It "
              "should be back in use by lunchtime, but please allow extra time if you have heavy "
              "shopping or a pram.")
    p(bottom, "Thank you to everyone who has been closing the courtyard gate at night.")
    c.centered(0, 772, "Maple Court Residents' Association · Page 1", "r", 8.0, color=GRAY)
    return dict(
        id="ho03_newsletter",
        description="Three-column newsletter page (Letter): full-width masthead, three columns, a "
                    "full-width image band with caption in the middle, three more columns below.",
        notes=("Reading order: masthead (h1 + tagline p), then the upper band column 1 -> 2 -> 3, then "
               "the image and its caption, then the lower band column 1 -> 2 -> 3. Paragraphs that "
               "continue into the next column are one block. The masthead is written LAST in the "
               "content stream, so stream order is not reading order. The footer "
               "'Maple Court Residents' Association · Page 1' is furniture and is not expected."),
        canvas=c, expect=e, extra={},
    )


def case_mixed_columns():
    c, e = Canvas(A4), Expect()
    W, mx = A4[0], 56.0
    body = 10.5
    intro = Flow(c, [Frame(0, mx, 60, W - mx, 360)])
    intro.heading(e.add("h1", R("A Year of Shared Chores", "b")), 24.0)
    for t in [
        "Twelve months ago our household of four adults agreed to try something modest: every task "
        "that kept the flat running would be written down once, given an owner, and reviewed on the "
        "first Sunday of each month. This report describes what happened.",
        "None of us expected the list to be finished, and it never was. The point was to see the work "
        "clearly, so that nobody had to carry an invisible share of it.",
    ]:
        intro.para(e.add("p", R(t)), body, space_after=6.0)
    y0 = intro.y + 8.0
    c.rule(0, mx, W - mx, y0 - 6.0, width=0.4)
    total = W - 2 * mx
    gutter = 22.0
    wide = (total - gutter) * 0.62
    frames = [Frame(0, mx, y0, mx + wide, 760), Frame(0, mx + wide + gutter, y0, W - mx, 760)]
    fl = Flow(c, frames)
    paras = []

    def h2(text):
        fl.heading(e.add("h2", R(text, "b")), 14.0, body=body)

    def p(text):
        paras.append((len(e.blocks), fl.para(e.add("p", R(text)), body, space_after=6.0)))

    h2("What Changed")
    p("The first surprise was how many tasks had never been spoken about at all. Renewing the "
      "building insurance, descaling the kettle, checking the date on the fire extinguisher and "
      "booking the chimney sweep had each been quietly handled by one person for years, and writing "
      "them down made that person visibly relieved.")
    p("The second surprise was that ownership mattered more than fairness. Splitting every task in "
      "equal parts produced endless negotiation, while giving each task a single owner, and letting "
      "owners swap freely, settled most disagreements within the first month.")
    p("By the spring the list had grown to ninety items. Roughly a third of them happen weekly, a "
      "third monthly, and the rest only once or twice a year, which is exactly the group that used to "
      "be forgotten until something broke.")
    p("Not every change stuck. A colour-coded wall chart lasted six weeks before it was quietly taken "
      "down, and a reward system for the teenagers was dropped after a single month because it "
      "created more bookkeeping than it saved. Both experiments taught us that the simplest format, "
      "a plain printed list on the fridge door, was the one people actually read and kept up to date "
      "without being reminded.")
    h2("What We Learned")
    p("Reviews work best when they are short. Ten minutes over breakfast, with the list printed on "
      "one page, kept the habit alive long after the novelty faded. Longer meetings were tried twice "
      "and abandoned both times because they turned into arguments about the past rather than plans "
      "for the next month.")
    p("A task without a date is a wish. Every recurring item now carries the month it is due, and "
      "the printed list is sorted by that month rather than by room or by person.")
    p("Finally, it helped to celebrate removing tasks. Cancelling an unused subscription or giving away "
      "a rarely used appliance shortened the list for good, and those small wins were noted in the "
      "margin each month.")
    p("We will keep the list for another year. The next experiment is to share it with the "
      "neighbours who look after our plants and post while we travel, so that they know which jobs "
      "cannot wait until we are back.")
    split = [i for i, info in paras if info["first"][0] != info["last"][0]]
    if not split:
        raise RuntimeError("mixed columns case: expected a paragraph to cross the column break")
    return dict(
        id="ho04_mixed_columns",
        description="A4 page: full-width single-column intro, then a two-column body with unequal "
                    "column widths (62% / 38%) and a paragraph continuing into the narrow column.",
        notes=("Reading order: title and intro, then the wide left column top to bottom, then the "
               "narrow right column. The paragraph broken at the bottom of the left column continues "
               "at the top of the right column at a different line width; it is ONE block."),
        canvas=c, expect=e, extra={"split_across_columns": split},
    )


def case_sidebar():
    c, e = Canvas(A4), Expect()
    W, mx = A4[0], 56.0
    body = 10.5
    head = Flow(c, [Frame(0, mx, 60, W - mx, 140)])
    head.heading(e.add("h1", R("Keeping a Home Inventory", "b")), 22.0)
    main_x1 = mx + 300
    fl = Flow(c, [Frame(0, mx, head.y + 4, main_x1, 786)])

    def h2(text):
        fl.heading(e.add("h2", R(text, "b")), 14.0, body=body)

    def p(text):
        fl.para(e.add("p", R(text)), body, space_after=6.0)

    p("A home inventory is a plain record of what you own, where it is and roughly what it would cost "
      "to replace. Most households only think about one after a burst pipe or a burglary, when it is "
      "far harder to remember what was in each cupboard.")
    p("The good news is that an inventory does not need to be complete to be useful. A list that "
      "covers the expensive items and the things that would be hard to replace already makes an "
      "insurance claim much simpler.")
    h2("Room by Room")
    p("Start with the room you use most and work clockwise from the door. Photograph each wall, then "
      "open the cupboards and photograph the shelves. Note serial numbers for electronics and keep "
      "receipts for anything bought in the last few years.")
    p("Bedrooms and the kitchen usually take longest. Storage rooms and the attic can wait for a "
      "second weekend, as long as the boxes are labelled clearly enough to be listed later.")
    h2("Keeping It Current")
    p("Once the first version exists, keeping it current is a matter of habit. Add new purchases on "
      "the day they arrive, and remove items when they are sold or given away. A quick review once a "
      "year, perhaps when the insurance is renewed, catches anything that slipped through.")
    p("Store one copy outside the home, for example with a relative or in an encrypted online folder, "
      "so that the record survives the same event that damages the house.")

    # Sidebar box, anchored beside the second half of the main column. Drawn after the main
    # text, and its content follows the main column in the expected reading order.
    bx0, bx1, by0 = main_x1 + 24, W - mx, 250.0
    sb = Flow(c, [Frame(0, bx0 + 10, by0 + 12, bx1 - 10, 780)])
    sb.heading(e.add("h3", R("At a Glance", "b")), 11.5, body=9.0)
    sb.para(e.add("p", R("An inventory protects you when something goes wrong, and it takes less "
                         "time than most people expect.")), 9.0, space_after=5.0)
    for t in ["Photograph every room and cupboard", "Record serial numbers and receipts",
              "Keep a copy outside the home"]:
        sb.para(e.add("li", R(t)), 9.0, indent=lambda i: 10.0, marker="•", marker_x=1.0, space_after=2.0)
    sb.gap(3.0)
    sb.para(e.add("p", R("Review the list once a year, when the policy renews.", "i")), 9.0,
            space_after=0.0)
    c.box(0, fitz.Rect(bx0, by0, bx1, sb.y + 10), fill=(0.93, 0.93, 0.93), stroke=(0.6, 0.6, 0.6))
    return dict(
        id="ho05_sidebar",
        description="A4 page with a main column and a grey boxed sidebar ('At a Glance') beside its "
                    "middle; sidebar lines share baselines with main-column lines.",
        notes=("Convention: a sidebar / boxed callout is read AFTER all main-column text of the page "
               "on which it appears (like an aside that a screen reader reaches after the main flow). "
               "Its title is h3, its paragraphs p, its bullets li. The main-column paragraphs that run "
               "beside the box are each one block and are not interrupted by sidebar text."),
        canvas=c, expect=e, extra={},
    )


def case_footnotes():
    c, e = Canvas(A5), Expect()
    W, H = A5
    mx, body, fn = 50.0, 10.5, 8.0
    fn_top = 470.0  # footnote area starts here on each page
    fl = Flow(c, single_column(A5, mx, 55, H - fn_top + 12), style="sr")
    starts = []

    def p(runs):
        info = fl.para(e.add("p", runs), body)
        if info["first"][1] != info["last"][1]:
            raise RuntimeError("footnote case: a paragraph crossed a page; adjust the text")
        starts.append(info)

    def footnotes(page, notes):
        c.rule(page, mx, mx + 90, fn_top, width=0.5)
        ff = Flow(c, [Frame(page, mx, fn_top + 6, W - mx, H - 40)], style="sr")
        for num, text in notes:
            runs = [(f"{num} ", "sr"), (text, "sr")]
            ff.para(e.add("p", runs), fn, space_after=3.0)

    fl.heading(e.add("h1", R("A Short History of the Chore Chart", "sb")), 18.0)
    p([("Long before shared calendars, families relied on a sheet of paper pinned to the kitchen "
        "wall. Each column held a name, each row a day, and a tick meant the job was done.", "sr"),
       ("1", "sr^"),
       (" The format survived because anyone could read it at a glance, including children who "
        "could not yet read full sentences.", "sr")])
    p([("In the nineteen-fifties, magazines began printing ready-made charts with cheerful "
        "illustrations.", "sr"), ("2", "sr^"),
       (" They were meant to be cut out and filled in by hand, and many households kept using the "
        "same chart for years, crossing out names as children left home and adding new ones as "
        "grandchildren arrived for the holidays.", "sr")])
    footnotes(0, [
        ("1", "The oldest example in our small collection dates from 1931 and is drawn on the back "
              "of a calendar page."),
        ("2", "Several of these magazine charts are reproduced in the appendix with the publishers' "
              "permission."),
    ])
    fl.advance()  # page 2
    p([("Today the chart is more often an app than a sheet of paper, yet the underlying idea has "
        "hardly changed.", "sr"), ("3", "sr^"),
       (" What matters is that the work is visible and that everyone agrees on what done means.", "sr")])
    fl.heading(e.add("h2", R("What the Old Charts Teach", "sb")), 13.0, body=body)
    p(R("The most durable charts were simple. They listed few tasks, used large handwriting and were "
        "placed where everybody passed several times a day.", "sr"))
    footnotes(1, [("3", "A survey of thirty families in our neighbourhood found paper charts in "
                        "eleven kitchens.")])
    return dict(
        id="ho06_footnotes",
        description="Two A5 pages of Times prose with superscript footnote markers and 8pt footnotes "
                    "under a short rule at the bottom of each page.",
        notes=("Convention: footnote markers stay in the text as plain digits glued to the preceding "
               "character ('hand.1 The format'). Each footnote is a 'p' block placed after the body "
               "text of the page it belongs to and before the next page's body; its own number is "
               "kept as a plain leading digit ('1 The oldest example ...'). No paragraph crosses a "
               "page break in this document."),
        canvas=c, expect=e, extra={},
    )


def case_drop_cap():
    c, e = Canvas(A5), Expect()
    mx, body = 50.0, 11.0
    fl = Flow(c, single_column(A5, mx, 70, 55), style="sr")
    line_h = body * LEADING
    cap_size = 44.0

    def chapter(title, letter, rest, paras):
        fl.heading(e.add("h1", R(title, "sb")), 20.0, after=14.0)
        cap_w = text_width(letter, "sr", cap_size) + 5.0
        f = fl.frame
        # Letter spans three lines: its baseline sits on the third body line's baseline.
        c.text(f.page, f.x0, fl.y + body + 2 * line_h, letter, "sr", cap_size)
        info = fl.para(R(rest, "sr"), body, indent=lambda i: cap_w if i < 3 else 0.0)
        if info["lines"] < 4:
            raise RuntimeError("drop cap paragraph must run past the drop cap")
        e.add("p", R(letter + rest, "sr"))
        for t in paras:
            fl.para(e.add("p", R(t, "sr")), body, indent=lambda i: 0.0)

    chapter("The Spare Room", "T",
            "he spare room had been many things over the years: a study, a nursery, a place for "
            "drying laundry in winter and, for one long summer, a workshop where a bicycle was "
            "slowly rebuilt from parts collected at weekend markets. By the time Ana moved in, it "
            "was mostly boxes.",
            ["She sorted them one evening at a time. Paperwork went into a single folder, books onto "
             "the shelf by the window, and everything else into three piles labelled keep, give and "
             "unsure.",
             "The unsure pile was the largest, and it stayed in the corner for almost a month before "
             "she admitted that nobody would miss any of it."])
    fl.advance()
    chapter("The Long Winter", "W",
            "inter arrived early that year. The first frost came in October, and by November the "
            "household had settled into a rhythm of short days, long evenings and soup on the stove "
            "most nights of the week.",
            ["Firewood was ordered twice, the draught excluders came out of the cupboard, and the "
             "thermostat became the subject of a polite but persistent negotiation."])
    return dict(
        id="ho07_drop_cap",
        description="Two chapters (Times, A5), each starting with a 44pt drop cap spanning three "
                    "indented body lines.",
        notes=("Convention: the drop cap letter is joined to the rest of its first word with no space "
               "('T' + 'he spare room' -> 'The spare room'); the paragraph is one 'p' block. The drop "
               "cap is not a heading and not a separate block."),
        canvas=c, expect=e, extra={},
    )


def case_nested_lists():
    c, e = Canvas(A5), Expect()
    fl = Flow(c, single_column(A5, 50, 55, 55))
    body = 10.5

    def p(text):
        fl.para(e.add("p", R(text)), body, space_after=6.0)

    def item(marker, text, level):
        ind = 18.0 if level == 1 else 38.0
        fl.para(e.add("li", R(text)), body, indent=lambda i: ind, marker=marker,
                marker_x=ind - 16.0, space_after=2.0)

    fl.heading(e.add("h1", R("Moving Day Plan", "b")), 20.0)
    p("Moving house goes more smoothly when the work is split into a few clear stages. This plan "
      "covers the last two weeks before the keys are handed over.")
    item("1.", "Book the van and confirm the time with the driver.", 1)
    item("•", "Ask whether blankets and straps are included.", 2)
    item("•", "Reserve a parking space outside both buildings.", 2)
    item("2.", "Start packing the rooms you use least, such as the attic, the guest room and the "
               "storage cupboard under the stairs.", 1)
    item("•", "Label each box with its room and a short list of what is inside.", 2)
    item("•", "Keep a separate box for chargers, medicines and documents.", 2)
    item("3.", "Clean the old flat once the last box has left.", 1)
    fl.gap(5.0)
    p("Before signing the new lease, check these points with the landlord:")
    for m, t in [("a)", "Who is responsible for repairs to the boiler and the windows."),
                 ("b)", "How the deposit will be returned and within what period."),
                 ("c)", "Whether bicycles in the hallway or a washing line on the balcony are "
                        "allowed under the house rules.")]:
        item(m, t, 1)
    fl.gap(5.0)
    p("Keep the signed lease and the handover report together with the inventory of the old flat.")
    return dict(
        id="ho08_nested_lists",
        description="A numbered list with nested bullet sub-items (two levels, wrapped items) and a "
                    "lettered list 'a)' 'b)' 'c)'.",
        notes=("Every item at either level is one 'li' block, in visual order (parent, then its "
               "children). Nesting is not represented in the format. Markers '1.', '•' and the "
               "letters 'a)' 'b)' 'c)' are not part of the expected text (N5 strips the first two "
               "kinds; the parser must drop letter markers itself)."),
        canvas=c, expect=e, extra={},
    )


def case_numbered_headings():
    c, e = Canvas(A5), Expect()
    W, H = A5
    fl = Flow(c, single_column(A5, 50, 55, 55))
    body = 10.5

    def h(level, text):
        fl.heading(e.add(f"h{level}", R(text, "b")), {1: 20.0, 2: 14.0, 3: body}[level], body=body)

    def p(text):
        fl.para(e.add("p", R(text)), body, space_after=6.0)

    h(1, "Household Records Policy")
    h(2, "1 Introduction")
    p("This short policy describes how our household keeps important records: what is kept, where it "
      "is stored and for how long. It is reviewed every January.")
    h(3, "1.1 Scope")
    p("The policy covers contracts, insurance documents, tax papers, medical records, warranties and "
      "the receipts for large purchases. Everyday letters and leaflets are out of scope and are "
      "recycled once read.")
    h(3, "1.2 Terms")
    p("A record is any document we may need to show to somebody else later. An original is the paper "
      "or file we received; a copy is a scan or photograph of it.")
    p("The archive is the labelled box in the hall cupboard. The shared folder is the encrypted "
      "online folder that both adults can open from their phones.")
    # Orphaned heading: the last thing on page 1, its content starts on page 2.
    size = 14.0
    f = fl.frame
    y = f.y1 - size * 1.2
    if fl.y + size * 0.6 > y:
        raise RuntimeError("numbered headings case: page 1 content too long for the orphan heading")
    runs = e.add("h2", R("2 Keeping Records", "b"))
    c.text(f.page, f.x0, y + size, runs[0][0], "b", size)
    fl.advance()
    h(3, "2.1 Paper Documents")
    p("Originals go into the archive in the month they arrive. Each year has its own folder, and "
      "anything older than seven years is reviewed and, where allowed, shredded.")
    h(3, "2.2 Digital Copies")
    p("Every original is scanned before it is filed. Scans are named with the date first, so that "
      "the shared folder sorts them in the order they arrived.")
    return dict(
        id="ho09_numbered_headings",
        description="Numbered headings ('1 Introduction', '1.1 Scope', ...) at three levels, with a "
                    "level-2 heading orphaned at the bottom of page 1 and its content on page 2.",
        notes=("Heading numbers are part of the heading text ('1.1 Scope'). Levels: title h1 20pt, "
               "'N Title' h2 14pt bold, 'N.N Title' h3 bold at body size (10.5pt). '2 Keeping "
               "Records' is the last line of page 1; it is still one h2 directly followed by "
               "'2.1 Paper Documents' on page 2."),
        canvas=c, expect=e, extra={},
    )


def case_title_page():
    c, e = Canvas(A5), Expect()
    W, H = A5
    mx, body = 55.0, 11.0
    total_pages = 3
    # Title page: centred, no furniture.
    c.centered(0, 210, "The Quiet Ledger", "sb", 30.0)
    e.add("h1", R("The Quiet Ledger", "sb"))
    c.centered(0, 245, "Notes on keeping a home in order", "si", 14.0)
    e.add("p", R("Notes on keeping a home in order", "si"))
    c.centered(0, 330, "Marta Ilves", "sr", 12.0)
    e.add("p", R("Marta Ilves", "sr"))

    fl = Flow(c, single_column(A5, mx, 70, 62, first_page=1), style="sr")
    paras = []

    def p(text):
        paras.append((len(e.blocks), fl.para(e.add("p", R(text, "sr")), body)))

    fl.heading(e.add("h2", R("Beginnings", "sb")), 16.0, body=body)
    for t in [
        "Every household keeps a ledger of some kind, even if it is never written down. It records who "
        "remembered the birthday, who noticed the leaking tap and who stayed up to finish the school "
        "costume the night before the play.",
        "This book is about making that ledger visible without turning it into a scoreboard. The aim "
        "is not to count every minute spent on chores, but to notice the work that tends to disappear "
        "and to share it on purpose rather than by accident.",
        "The chapters that follow are short and can be read in any order. Each one ends with a small "
        "exercise that takes less than a quarter of an hour, because advice that needs a free weekend "
        "is advice that rarely gets used in a busy home.",
        "Some of the ideas will not suit your household, and that is fine. Take what helps, leave the "
        "rest, and come back to a chapter when your circumstances change, as they always do when "
        "children grow, jobs move or parents need more care.",
        "Above all, be patient with the people you live with and with yourself. A quiet ledger is "
        "built slowly, one honest conversation at a time.",
        "The first exercise is simple. For one ordinary week, keep a notebook in the kitchen and "
        "write down every task that keeps the home running, however small, together with the name "
        "of whoever did it. Do not judge or compare yet; only collect.",
        "At the end of the week, read the list aloud together. Most households are surprised by its "
        "length, and many discover that one person has been carrying a whole category of work alone "
        "for years: the appointments, the presents, the forms from school, the quiet reminders that "
        "keep everyone else on time. Naming that category is the beginning of sharing it, and it "
        "rarely needs more than a calm evening and a pot of tea.",
        "The next chapter turns the list into a plan. For now, simply notice how it feels to see the "
        "work written down, and keep the notebook somewhere you can find it again.",
    ]:
        p(t)
    for k in range(1, total_pages):
        even = (k + 1) % 2 == 0  # printed page number k + 1; even pages are left-hand pages
        label = f"Page {k + 1} of {total_pages}"
        head = "The Quiet Ledger" if even else "Beginnings"
        hw, lw = text_width(head, "si", 8.5), text_width(label, "sr", 8.5)
        hx = mx if even else W - mx - hw
        lx = mx if even else W - mx - lw
        c.text(k, hx, 42, head, "si", 8.5, layer=-1, color=GRAY)
        c.text(k, lx, H - 34, label, "sr", 8.5, layer=-1, color=GRAY)
    if c.doc.page_count != total_pages:
        raise RuntimeError(f"title page case: expected {total_pages} pages, got {c.doc.page_count}")
    split = [i for i, info in paras if info["first"][1] != info["last"][1]]
    if not split:
        raise RuntimeError("title page case: expected a paragraph split across pages 2 and 3")
    return dict(
        id="ho10_title_page",
        description="Title page (centred 30pt title, italic subtitle, author) followed by two content "
                    "pages with running headers alternating left/right and 'Page N of M' footers.",
        notes=("Title page: title h1, subtitle p, author p. Running headers ('The Quiet Ledger' on the "
               "left-hand page 2, 'Beginnings' right-aligned on page 3) and the 'Page N of M' footers "
               "are furniture and are not expected, even though 'Beginnings' is also the h2 text. "
               "Furniture is written first in the content stream. One paragraph continues from page 2 "
               "to page 3 and is one block."),
        canvas=c, expect=e, extra={"split_across_pages": split},
    )


def case_image_grid():
    c, e = Canvas(A5), Expect()
    W, H = A5
    mx = 50.0
    fl = Flow(c, [Frame(0, mx, 55, W - mx, H - 55)])
    body = 10.5
    fl.heading(e.add("h1", R("Before and After", "b")), 20.0)
    fl.para(e.add("p", R("We photographed the hallway cupboard before and after a single afternoon "
                         "of sorting. The difference came mostly from removing things, not from "
                         "buying new storage.")), body, space_after=10.0)
    gutter = 16.0
    cw = (W - 2 * mx - gutter) / 2
    top = fl.y
    caps = [R("Figure 1. The hallway cupboard before sorting, with shoes on every shelf.", "i"),
            R("Figure 2. The same cupboard after one afternoon of sorting.", "i")]
    bottoms = []
    for k, cap in enumerate(caps):
        x0 = mx + k * (cw + gutter)
        e.add("image")
        c.image(0, fitz.Rect(x0, top, x0 + cw, top + 105), variant=2 + k)
        e.add("caption", cap)
        cf = Flow(c, [Frame(0, x0, top + 110, x0 + cw, H - 55)])
        cf.para(cap, 8.5, leading=1.25, space_after=0.0)
        bottoms.append(cf.y)
    fl.y = max(bottoms) + 14.0
    fl.para(e.add("p", R("The shoes now live on a low rack by the door, and the top shelf holds only "
                         "the things we use every week: umbrellas, bags and the dog's lead.")), body)
    # Page 2: only a full-width image and its caption.
    e.add("image")
    c.image(1, fitz.Rect(mx, 80, W - mx, 330), variant=4)
    cap = R("Figure 3. The finished pantry, with every label facing outward.", "i")
    e.add("caption", cap)
    c.centered(1, 348, cap[0][0], "i", 9.0)
    return dict(
        id="ho11_image_grid",
        description="An image grid (two images side by side, each with a caption below) between two "
                    "paragraphs, and a second page holding only a full-width image and its caption.",
        notes=("Reading order for the grid: left image, left caption, right image, right caption. The "
               "two captions sit on the same baselines and must stay separate 'caption' blocks. "
               "Page 2 has no body text: one 'image' then one 'caption'."),
        canvas=c, expect=e, extra={},
    )


def case_justified_columns():
    size = (500.0, 560.0)
    c, e = Canvas(size), Expect()
    W, H = size
    mx = 45.0
    body = 9.5
    head = Flow(c, [Frame(0, mx, 50, W - mx, 140)])
    head.heading(e.add("h1", R("Notes From the Allotment", "b")), 20.0)
    gutter = 18.0
    cw = (W - 2 * mx - gutter) / 2
    y0 = head.y + 6
    fl = Flow(c, [Frame(0, mx, y0, mx + cw, H - 45), Frame(0, mx + cw + gutter, y0, W - mx, H - 45)])
    paras = []
    for t in [
        "Our allotment is a narrow strip of land at the edge of town, shared by three house|holds who "
        "met in a queue at the garden centre. Nobody owns the tools, the shed or the compost heap; "
        "everything is borrowed, returned and occasionally argued about.",
        "The first season was chaotic. Seeds were sown twice in the same row, the courgettes were "
        "never picked in time, and the water butt ran dry in the only hot week of the summer. Still, "
        "by September there were more beans than any of us could eat.",
        "Over the winter we talked about what had gone wrong. Most of the trouble came from not "
        "knowing what the others had already done. One family would weed a bed on Saturday morning "
        "and another would arrive in the afternoon to weed it again, while the potatoes at the far "
        "end went unwatered for a fortnight.",
        "We also learned that enthusiasm is seasonal. Everyone turns up in April, when the soil smells "
        "of rain and the seed packets are full of promise; far fewer appear in late July, when the "
        "work is mostly watering, picking and keeping the paths clear of nettles.",
        "In the second season we started a notebook that lives in the shed. Whoever visits writes the "
        "date, what they did and what they noticed: slugs on the lettuce, a broken cane, the first "
        "ripe straw|berries. Reading back through it in winter turned out to be the best way to plan "
        "the next year, because it showed which jobs really needed doing every week and which could "
        "safely wait for a free after|noon at the end of the month.",
        "We also agreed a simple rule for harvesting: pick what is ready, leave a note, and share the "
        "surplus with whoever is next on the list. The rule removed a surprising amount of tension, "
        "since nobody had to guess whether the tomatoes were spoken for.",
        "This year the plan is modest. Fewer crops, better soil, and a bench by the gate where we can "
        "sit when the work is done.",
    ]:
        index = len(e.blocks)
        paras.append((index, fl.para(e.add("p", R(t)), body, align="justify", space_after=5.0)))
    split = [i for i, info in paras if info["first"][0] != info["last"][0]]
    if not split:
        raise RuntimeError("justified case: expected a paragraph to cross from column 1 to column 2")
    return dict(
        id="ho12_justified_columns",
        description="Two justified columns (words positioned individually, no space glyphs) where a "
                    "paragraph continues from the bottom of column 1 to the top of column 2.",
        notes=("Justified lines are drawn word by word without space characters, so word gaps vary "
               "in width. The paragraph crossing the column break is ONE block (see "
               "'split_across_columns'). Any line-final soft hyphen would be joined and is then "
               "listed in 'hyphenated_breaks'."),
        canvas=c, expect=e, extra={"split_across_columns": split, "hyphenated_breaks": fl.hyphenated},
    )


CASES = [
    case_spanish_prose, case_gdocs_recipe, case_newsletter, case_mixed_columns, case_sidebar,
    case_footnotes, case_drop_cap, case_nested_lists, case_numbered_headings, case_title_page,
    case_image_grid, case_justified_columns,
]


# --------------------------------------------------------------------------- rendering

def render(case: dict) -> tuple[bytes, dict]:
    canvas: Canvas = case["canvas"]
    pages = canvas.doc.page_count
    data = canvas.finish()
    # Guard: characters outside the BMP (emoji) depend on the font fallback and the CMap
    # fix above; make sure each one really is extractable from the PDF text layer.
    with fitz.open("pdf", data) as check:
        layer = "".join(page.get_text() for page in check)
    for b in case["expect"].blocks:
        for ch in b["text"]:
            if ord(ch) > 0xFFFF and ch not in layer:
                raise RuntimeError(f"{case['id']}: {ch!r} is not extractable from the PDF")
    expected = {
        "format_version": FORMAT_VERSION,
        "id": case["id"],
        "pdf": f"pdfs/{case['id']}.pdf",
        "source": SOURCE,
        "description": case["description"],
        "notes": case["notes"],
        "pages": pages,
        "blocks": case["expect"].blocks,
    }
    for k, v in case["extra"].items():
        if v:
            expected[k] = v
    return data, expected


def generate(out_dir: Path) -> list[dict]:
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
        print(f"wrote {case['id']}: {expected['pages']} page(s), {len(expected['blocks'])} blocks, "
              f"{len(data)} bytes")
    index = {"format_version": FORMAT_VERSION, "set": "holdout", "documents": entries}
    (out_dir / "index.json").write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n",
                                        encoding="utf-8")
    return entries


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Generate the holdout set.")
    ap.add_argument("--out", type=Path, default=HOLDOUT_DIR, help="output directory")
    args = ap.parse_args(argv)
    generate(args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
