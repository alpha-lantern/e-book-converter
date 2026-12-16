"""
Structure stage: list[ir.ReadingItem] -> list[ir.StructBlock].

Turns reading-ordered lines into semantic blocks: paragraphs (joined across
lines, columns and pages), headings with levels, list items, images and
captions. Everything is driven by document statistics, never by known text.

Pipeline inside this stage
--------------------------
1. ``_prepare``: wrap each line in a mutable ``_L``; attach marker-only lines
   ("•" drawn as a separate text object on the same baseline) and drop caps
   (a single huge letter beside the first lines of a paragraph) to the line
   they belong to.
2. ``_Stats``: body font size (character-weighted mode), normal white space
   between consecutive body lines, typical left edge and right edge per
   region/column (fallbacks: per column slot, then whole document).
3. ``_mark_headings``: runs of heading-candidate lines.
4. ``_mark_lists``: list markers, confirmed by a neighbouring item of the
   same family, list-like indentation, or an unambiguous bullet glyph.
5. ``_segment``: paragraph joining with hyphenation repair; images are
   deferred until the current text block closes so a paragraph that flows
   around (or across a page past) an image stays whole.
6. Post-passes: heading levels, list ids/depths, captions.

Thresholds (``s`` = font size of the line, ``body`` = body size)
-----------------------------------------------------------------
* Paragraph gap: white space between lines > normal + max(0.3*body, 2pt),
  scaled by s/body.
* Style change: |size difference| > max(0.6pt, 8% of size).
* First-line indent: line starts >= 0.6*s right of the column's left edge
  (and no more than 35% of the column width) while the previous line started
  at the edge (< 0.3*s).
* Short last line: previous line ends with terminal punctuation and reaches
  less than 70% of the column width.
* Cross-region (next column/page): continue the paragraph when the previous
  line does not end with terminal punctuation or the next line starts with a
  lowercase letter, and the font size matches.

Headings
--------
A line is a candidate when it has letters (>= 50% of its visible characters),
<= 15 words, and a style signal: "large" (size >= 1.12*body and >= body+1pt),
"bold" (whole line bold, size >= 0.9*body), or "caps" (whole line ALL CAPS, >= 4
letters, size >= 0.9*body). Consecutive candidates of the same style with tight
spacing (white space < 0.6*s) form one heading of at most 4 lines / 25 words.
A run is rejected when its last line ends with terminal punctuation other than
? or !. Body-size runs (bold/caps) must additionally start a block (previous
line ended a sentence, a gap, a page/region change or another heading), must
not be followed tightly by a lowercase continuation, must not fill the whole
column when followed tightly by text, must not be the first of a series of
list items (bullets never start headings; a numbered line is a heading only
without a sibling item next to it), and must not look like a table row (spans
> 2*s apart, another line of the same region on the same row, or a tight
mostly-numeric line right below); caps-only runs also need a gap before or
after them and <= 10 words.
Levels: heading styles (size cluster, bold, caps) are ranked larger first, then
bold before regular, then caps before mixed case, and mapped densely to 1..6.
OCR pages (``Page.text_source == "ocr"``; sizes are measured from the scan): a large-type
run must not start lowercase, and when it follows a line of the same flow tightly, that
line must end a sentence and must not be a list item the run would continue at its text
position (a wrapped step is not a heading). In a document with any OCR page, heading
sizes cluster with a relative tolerance (10%) instead of 0.75 pt, across text-layer and
OCR pages alike, and bold is left out of the style (OCR can't see it).

Hyphenation (line-final hyphen joined with the next line)
---------------------------------------------------------
* U+00AD soft hyphen: always removed, no space.
* "-" or U+2010 right after a letter:
  - next line starts lowercase (any script: á, é, ñ...) and the fragment before
    the hyphen has no other hyphen -> remove hyphen, no space ("radi-"+"ator").
  - fragment already contains a hyphen ("state-of-the-" + "art") -> keep the
    hyphen, no space.
  - next line starts uppercase or with a digit ("Jean-" + "Paul", "COVID-" +
    "19") -> keep the hyphen, no space.
* An en/em dash at the end of a word is kept and joined without space; a dash
  preceded by a space is a separate token and lines are joined with a space.

Lists
-----
Markers: bullets (• ◦ ▪ ▫ ‣ ● ○ ■ □ ✓ ✔ ➢ ➤ ► ▶ ◆ ❖ ...) are "strong" and accepted
on their own (even glued to the text); "-", "–", "*", "+", "·" and emoji bullets
are "weak"; ordered markers (1. 1) (1) a. a) i. ii.) are weak. Weak markers need
whitespace after them and are confirmed by another candidate of the same
family within 12 lines (similar x, no heading in between) or by list-like
indentation (0.5*body .. 30% of column width). "2024 was" never matches (needs
"." or ")" + space, max 3 digits). Wrapped continuation lines belong to the item
when they start at the item's text position (or further right), or at the
marker position when the previous line does not end a sentence. Depth: marker
x clusters within the list (tolerance max(3pt, 0.5*body)).
OCR pages: a printed bullet often comes back as another glyph ("*", "«", "+", "©", "·")
or a letter ("e", "o"), and differently on each line of one list. Any bullet glyph or
look-alike (optionally followed by a stray second glyph, "- —") is a candidate of one
shared family, so mixed misreads confirm each other through the usual sibling/indent
rules. Symbol look-alikes need at least 0.3 em of white space before the text, letters
0.6 em (wider than a word space: "e" and "o" are Spanish words). The marker is dropped
from the text. Text-layer pages are unaffected.

Captions
--------
A short block (<= 60 words, <= 4 lines) adjacent to an image (below first,
otherwise above), on the same page and vertically close, becomes a CAPTION when
it is smaller than body text or starts with a caption prefix + number
("Figure 1", "Fig. 2", "Figura 3", "Tabla 4", ...). Without any image nearby,
a prefixed block that is smaller or italic is still a caption (vector figures
have no ImageRef). Captions are moved next to their image when the reading
order separated them by one or two blocks.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace
from statistics import median
from typing import Optional

from .ir import (BBox, BlockKind, Document, ImageRef, Line, ListInfo, ReadingItem, Span, StructBlock,
                 line_to_markdown)

# --------------------------------------------------------------------------- character classes

_TERMINAL = set(".!?:…;。！？")
_CLOSERS = "\"'”’»)]}›"
_STRONG_BULLETS = set("•◦▪▫‣●○■□✓✔✗✘➢➤►▶▸▹◆◇❖⦿⦾◉◘❍➔→")
_WEAK_BULLETS = set("-–*+·∙")
_HYPHENS = "-‐"
_SOFT_HYPHEN = "­"

_ROMAN = r"(?:x{0,3}(?:ix|iv|v?i{0,3}))"
_ORDINAL = rf"(?:\d{{1,3}}|[a-zA-Z]|{_ROMAN}|{_ROMAN.upper()})"
_ORDERED_RE = re.compile(rf"^(?:\(({_ORDINAL})\)|({_ORDINAL})([.)]))(\s+|$)")
_EMOJI_RE = re.compile(
    "^((?:[\U0001F000-\U0001FAFF☀-➿⬀-⯿←-⇿⌀-⏿]"
    "[️‍\U0001F3FB-\U0001F3FF]*)+)(\\s+|$)")
_CAPTION_RE = re.compile(
    r"^(figure|figura|figur|fig\.?|abbildung|abb\.|imagen|image|img\.?|illustration|ilustraci[oó]n|"
    r"table|tabla|tableau|tabelle|cuadro|gr[aá]fico|graph|chart|diagram|diagrama|photo|foto|"
    r"plate|l[aá]mina|mapa|map|esquema|exhibit)\s*\.?\s*[\dIVXivx]+",
    re.IGNORECASE)
_WS_RE = re.compile(r"\s+")
# OCR pages: what a printed bullet may come back as. Letters need more evidence (see
# ``_raw_markers``): "e" and "o" are also Spanish words.
_OCR_BULLET_GLYPHS = frozenset("•◦▪■●○‣·∙*«»+©®°º¢¤@-–—~=>")
_OCR_BULLET_LETTERS = frozenset("oOeécC0")
_OCR_BULLET_RE = re.compile(r"^\s*(\S{1,2})\s+")
_OCR_STRAY_RE = re.compile(r"(?:[—–\-~=·.,'`|]{1,2}\s+|[.,·'`](?=\w))")
_OCR_LETTER_GAP_EM = 0.6     # OCR letter-like bullet: wider gap to the text than a word space
_OCR_GLYPH_GAP_EM = 0.3      # OCR symbol-like bullet look-alike: at least a word space
_OCR_LEVEL_TOL = 0.10        # OCR heading sizes within 10% are one heading level


def _collapse(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _terminal(text: str) -> bool:
    """True when text ends a sentence: . ! ? : … ; possibly followed by closing quotes/brackets."""
    t = text.rstrip().rstrip("*_").rstrip()
    core = t.rstrip(_CLOSERS).rstrip("*_")
    if not core:
        return False
    if core[-1] in _TERMINAL:
        return True
    # A closing bracket/quote on its own ends a parenthetical or quotation.
    return len(core) < len(t) and t[-1] in ")]}”’»"


def _first_letter(text: str) -> str:
    for ch in text:
        if ch.isalnum():
            return ch
        if ch.isspace() or ch in "\"'“‘«¿¡([*_":
            continue
        return ch
    return ""


def _starts_lower(text: str) -> bool:
    ch = _first_letter(text)
    return bool(ch) and ch.islower()


def _letter_ratio(text: str) -> float:
    vis = [c for c in text if not c.isspace()]
    if not vis:
        return 0.0
    return sum(1 for c in vis if c.isalpha()) / len(vis)


def _is_caps(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return len(letters) >= 4 and all(c.isupper() for c in letters if c.lower() != c.upper())


# --------------------------------------------------------------------------- working line

@dataclass
class _L:
    """Mutable working copy of a line."""
    idx: int                       # position among text lines
    page: int
    region: int
    column: int
    ncols: int
    role: str                      # ReadingItem.region_role ("main" when absent)
    spans: list[Span]
    bbox: BBox
    size: float
    bold: bool
    italic: bool
    # list marker (raw candidate until confirmed)
    marker: str = ""
    marker_family: frozenset = frozenset()
    marker_strong: bool = False
    marker_x: float = 0.0
    text_x: float = 0.0
    is_list: bool = False
    tabular: bool = False          # looks like a table row (cells far apart / row-mates)
    ocr: bool = False              # the line's page was read with OCR (Page.text_source)
    marker_gap: float = 0.0        # OCR bullet look-alikes: white space between marker and text
    # heading run
    run_id: Optional[int] = None
    run_sig: str = ""

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans)

    @property
    def x0(self) -> float:
        return self.bbox.x0

    @property
    def x1(self) -> float:
        return self.bbox.x1

    @property
    def y0(self) -> float:
        return self.bbox.y0

    @property
    def y1(self) -> float:
        return self.bbox.y1

    def md(self) -> str:
        line = Line(spans=tuple(self.spans), bbox=self.bbox, page_index=self.page)
        return _collapse(line_to_markdown(line))


def _make_l(idx: int, it: ReadingItem, ocr: bool = False) -> _L:
    line = it.line
    assert line is not None
    total = sum(len(s.text.strip()) for s in line.spans)
    italic = sum(len(s.text.strip()) for s in line.spans if s.italic)
    return _L(idx=idx, page=it.page_index, region=it.region_id, column=it.column,
              ncols=it.column_count, role=getattr(it, "region_role", "main") or "main",
              spans=list(line.spans), bbox=line.bbox, size=line.size, bold=line.is_bold,
              italic=total > 0 and italic / total >= 0.9, ocr=ocr)


def _drop_chars(spans: list[Span], n: int) -> list[Span]:
    """Remove the first n characters (plus following whitespace) from a span list."""
    out: list[Span] = []
    for s in spans:
        if n > 0:
            if len(s.text) <= n:
                n -= len(s.text)
                continue
            s = replace(s, text=s.text[n:])
            n = 0
        out.append(s)
    # strip leading whitespace that separated marker and text
    while out and not out[0].text.strip():
        out.pop(0)
    if out:
        out[0] = replace(out[0], text=out[0].text.lstrip())
    return out


def _x_at_char(spans: list[Span], n: int, fallback: float) -> float:
    """Approximate x position of character n of the concatenated span text."""
    pos = 0
    for s in spans:
        if pos + len(s.text) > n:
            k = n - pos
            if not s.text:
                return s.bbox.x0
            return s.bbox.x0 + s.bbox.width * k / len(s.text)
        pos += len(s.text)
    return fallback


# --------------------------------------------------------------------------- markers

def _parse_marker(text: str) -> Optional[tuple[str, frozenset, bool, int]]:
    """Return (marker, family, strong, chars_to_drop) for a line starting with a list marker."""
    lead = len(text) - len(text.lstrip())
    t = text.lstrip()
    if not t:
        return None
    ch = t[0]
    if ch in _STRONG_BULLETS:
        # strong glyphs may be glued to the text (extraction artefact) but not to another glyph
        rest = t[1:]
        if rest[:1] in _STRONG_BULLETS:
            return None
        sep = len(rest) - len(rest.lstrip())
        return ch, frozenset({"b" + ch}), True, lead + 1 + sep
    if ch in _WEAK_BULLETS:
        if len(t) > 1 and t[1].isspace() and t[1:].strip():
            sep = len(t[1:]) - len(t[1:].lstrip())
            return ch, frozenset({"b" + ch}), False, lead + 1 + sep
        if len(t) == 1:
            return ch, frozenset({"b" + ch}), False, lead + 1
        return None
    m = _ORDERED_RE.match(t)
    if m:
        ordinal = m.group(1) or m.group(2)
        if ordinal:
            punct = "()" if m.group(1) else m.group(3)
            fam = set()
            if ordinal.isdigit():
                fam.add("n" + punct)
            else:
                case = "u" if ordinal.isupper() else "l"
                if len(ordinal) == 1:
                    fam.add("a" + case + punct)
                if re.fullmatch(_ROMAN, ordinal.lower()):
                    fam.add("r" + case + punct)
            marker = m.group(0).strip()
            return marker, frozenset(fam), False, lead + len(m.group(0))
    m = _EMOJI_RE.match(t)
    if m and (m.group(2) or len(t) == len(m.group(1))):
        marker = m.group(1)
        return marker, frozenset({"e"}), False, lead + len(m.group(0))
    return None


def _parse_ocr_bullet(text: str) -> Optional[tuple[str, int, bool]]:
    """OCR pages: a bullet that OCR misread ("e", "o", "©", "«", "*", ...), possibly followed
    by a second stray glyph ("- —") or glued punctuation (". Order").

    Returns (marker, chars_to_drop, letter_like) or None. Only the shape of the line start is
    checked here; ``_mark_lists`` decides from the geometry whether it really is a bullet.
    """
    m = _OCR_BULLET_RE.match(text)
    if not m:
        return None
    tok = m.group(1)
    if not all(c in _OCR_BULLET_GLYPHS or c in _OCR_BULLET_LETTERS for c in tok):
        return None
    if tok[0].isdigit() and len(tok) > 1:
        return None
    drop = m.end()
    m2 = _OCR_STRAY_RE.match(text, drop)
    if m2:
        drop = m2.end()
    if not text[drop:].strip():
        return None
    letter = any(c in _OCR_BULLET_LETTERS for c in tok)
    marker = tok if tok in ("-", "–", "*", "+", "•", "◦", "▪", "■", "●", "○") else "•"
    return marker, drop, letter


def _is_marker_only(text: str, ocr: bool = False) -> bool:
    t = text.strip()
    if not t:
        return False
    p = _parse_marker(t)
    if p is not None and not t[p[3]:].strip():
        return True
    return ocr and 0 < len(t) <= 2 and all(c in _OCR_BULLET_GLYPHS or c in _OCR_BULLET_LETTERS for c in t)


# --------------------------------------------------------------------------- preparation

def _prepare(items: list[ReadingItem], body: float, ocr_pages: frozenset = frozenset()) -> list:
    """Return the sequence of _L lines and image ReadingItems with markers / drop caps attached."""
    seq: list = []
    for it in items:
        if it.kind == "image" and it.image is not None:
            seq.append(it)
        elif it.line is not None and it.line.text.strip():
            seq.append(_make_l(0, it, it.page_index in ocr_pages))

    consumed: set[int] = set()

    def neighbours(i: int, radius: int = 4):
        for j in range(max(0, i - radius), min(len(seq), i + radius + 1)):
            if j != i and j not in consumed and isinstance(seq[j], _L):
                yield j, seq[j]

    for i, L in enumerate(seq):
        if not isinstance(L, _L) or i in consumed:
            continue
        text = L.text.strip()
        # ---- marker drawn as a separate text object
        if _is_marker_only(text, L.ocr):
            best = None
            for j, M in neighbours(i):
                if M.page != L.page or _is_marker_only(M.text, M.ocr):
                    continue
                same_row = abs(M.bbox.cy - L.bbox.cy) < 0.5 * max(L.size, M.size)
                gap = M.x0 - L.x1
                if same_row and -1.0 <= gap < 6 * max(L.size, body):
                    if best is None or gap < best[0]:
                        best = (gap, j, M)
            if best is None:
                # fall back to the next line just below (marker baseline slightly off)
                for j, M in neighbours(i, 1):
                    if j > i and M.page == L.page and M.x0 >= L.x1 - 1 and 0 <= M.y0 - L.y0 < 1.2 * L.size:
                        best = (0, j, M)
                        break
            if best is not None:
                _, j, M = best
                p = _parse_marker(text)
                if p is not None:
                    M.marker, M.marker_family, M.marker_x = p[0], p[1], L.x0
                    M.marker_strong = True
                else:   # OCR look-alike: a bullet only if the list geometry confirms it
                    M.marker, M.marker_family, M.marker_x = "•", frozenset({"bocr"}), L.x0
                    M.marker_gap = M.x0 - L.x1
                if L.ocr and M.ocr and M.marker_family and next(iter(M.marker_family))[0] == "b":
                    M.marker_family = frozenset({"bocr"})
                M.text_x = M.x0
                consumed.add(i)
            continue
        # ---- drop cap: one big letter beside the first lines of a paragraph
        if (len(text) <= 2 and any(c.isalpha() for c in text) and L.size >= 1.6 * body):
            best = None
            for j, M in neighbours(i, 3):
                if M.page != L.page or M.size >= 1.3 * body:
                    continue
                if M.x0 >= L.x1 - 2 and L.y0 - body <= M.y0 <= L.y1 and M.x0 - L.x1 < 3 * body:
                    if best is None or M.y0 < best[1].y0:
                        best = (j, M)
            if best is not None:
                j, M = best
                first = M.spans[0]
                M.spans[0] = replace(first, text=text + first.text.lstrip())
                consumed.add(i)
    out = [e for k, e in enumerate(seq) if k not in consumed]
    n = 0
    rows: dict = {}
    for e in out:
        if isinstance(e, _L):
            e.idx = n
            n += 1
            rows.setdefault((e.page, e.region, e.column), []).append(e)
            vis = [s for s in e.spans if s.text.strip()]
            if any(b.bbox.x0 - a.bbox.x1 > 2 * e.size for a, b in zip(vis, vis[1:])):
                e.tabular = True
    for group in rows.values():
        for a, b in zip(group, group[1:]):
            if abs(a.bbox.cy - b.bbox.cy) < 0.3 * max(a.size, b.size) and \
                    (b.x0 > a.x1 + a.size or a.x0 > b.x1 + b.size):
                a.tabular = b.tabular = True
    return out


# --------------------------------------------------------------------------- statistics

def _body_size(items: list[ReadingItem]) -> float:
    weights: dict[float, int] = {}
    for it in items:
        if it.line is None:
            continue
        for s in it.line.spans:
            k = len(s.text.strip())
            if k:
                key = round(s.size * 2) / 2
                weights[key] = weights.get(key, 0) + k
    if not weights:
        return 11.0
    return max(weights.items(), key=lambda kv: (kv[1], -kv[0]))[0]


def _pct(values: list[float], q: float) -> float:
    v = sorted(values)
    return v[min(len(v) - 1, max(0, int(round(q * (len(v) - 1)))))]


def _mode(values: list[float], tol: float) -> float:
    best, best_n = values[0], 0
    for v in values:
        n = sum(1 for w in values if abs(w - v) <= tol)
        if n > best_n or (n == best_n and v < best):
            best, best_n = v, n
    return best


@dataclass
class _Stats:
    body: float
    normal_ws: float
    para_extra: float
    edges: dict = field(default_factory=dict)      # (region, column) -> (left, right)
    slot_edges: dict = field(default_factory=dict)  # column -> (left, right)
    doc_edges: tuple = (0.0, 1.0)

    def is_body(self, L: _L) -> bool:
        return abs(L.size - self.body) <= max(0.6, 0.08 * self.body)

    def edge(self, L: _L) -> tuple[float, float]:
        return self.edges.get((L.region, L.column)) or self.slot_edges.get(L.column) or self.doc_edges


def _edges_of(lines: list[_L]) -> Optional[tuple[float, float]]:
    if not lines:
        return None
    xs = [L.x0 for L in lines]
    left = min(_mode(xs, 1.5), _pct(xs, 0.1) + 1.5)
    right = _pct([L.x1 for L in lines], 0.85)
    if right - left < 1:
        right = left + 1
    return left, right


def _stats(seq: list, body: float) -> _Stats:
    lines = [e for e in seq if isinstance(e, _L)]
    st = _Stats(body=body, normal_ws=0.0, para_extra=max(0.3 * body, 2.0))
    ws: list[float] = []
    for a, b in zip(lines, lines[1:]):
        if a.page == b.page and a.region == b.region and a.column == b.column and st.is_body(a) and st.is_body(b):
            w = b.y0 - a.y1
            if -0.5 * body < w < 1.5 * body:
                ws.append(w)
    if ws:
        # the most common spacing is the in-paragraph spacing (paragraph gaps are rarer)
        st.normal_ws = _mode(ws, 0.4)
    body_lines = [L for L in lines if st.is_body(L)] or lines
    groups: dict = {}
    slots: dict = {}
    for L in body_lines:
        groups.setdefault((L.region, L.column), []).append(L)
        slots.setdefault(L.column, []).append(L)
    for k, ls in groups.items():
        if len(ls) >= 4:
            st.edges[k] = _edges_of(ls)
    for k, ls in slots.items():
        st.slot_edges[k] = _edges_of(ls)
    st.doc_edges = _edges_of(body_lines) or (0.0, 1.0)
    return st


def _ws(a: _L, b: _L) -> float:
    return b.y0 - a.y1


def _same_flow(a: _L, b: _L) -> bool:
    """b follows a in the same region/column on the same page, further down."""
    return (a.page == b.page and a.region == b.region and a.column == b.column
            and b.y0 >= a.y0 - 0.5 * a.size)


def _big_gap(st: _Stats, a: _L, b: _L) -> bool:
    size = max(a.size, b.size)
    return _ws(a, b) > st.normal_ws * size / st.body + st.para_extra * size / st.body


# --------------------------------------------------------------------------- headings

def _signal(L: _L, st: _Stats) -> str:
    text = L.text.strip()
    if not text or _letter_ratio(text) < 0.5 or len(text.split()) > 15:
        return ""
    if L.size >= 1.12 * st.body and L.size - st.body >= 1.0:
        return "large"
    if L.size >= 0.9 * st.body and L.bold:
        return "bold"
    if L.size >= 0.9 * st.body and _is_caps(text):
        return "caps"
    return ""


def _style_key(L: _L) -> tuple:
    return (round(L.size * 2) / 2, L.bold, _is_caps(L.text))


def _heading_terminal(text: str) -> bool:
    t = text.rstrip().rstrip(_CLOSERS).rstrip()
    return bool(t) and t[-1] in ".:;…。"


def _mark_headings(seq: list, st: _Stats) -> None:
    # neighbours in text order; None marks separation by an image
    tl: list[Optional[_L]] = []
    for e in seq:
        if isinstance(e, _L):
            tl.append(e)
        elif tl and tl[-1] is not None:
            tl.append(None)
    run_id = 0
    i = 0
    n = len(tl)
    while i < n:
        L = tl[i]
        sig = _signal(L, st) if L is not None else ""
        if not sig:
            i += 1
            continue
        run = [L]
        j = i + 1
        while j < n and len(run) < 4:
            M = tl[j]
            if M is None or _signal(M, st) != sig or _style_key(M) != _style_key(L):
                break
            prev = run[-1]
            if not _same_flow(prev, M) or _ws(prev, M) > 0.6 * M.size or _heading_terminal(prev.text):
                break
            run.append(M)
            j += 1
        prev = tl[i - 1] if i > 0 else None
        nxt = tl[j] if j < n else None
        if _valid_run(run, sig, prev, nxt, st):
            for M in run:
                M.run_id = run_id
                M.run_sig = sig
            run_id += 1
        i = j


def _valid_run(run: list[_L], sig: str, prev: Optional[_L], nxt: Optional[_L], st: _Stats) -> bool:
    words = sum(len(L.text.split()) for L in run)
    if words > 25 or _heading_terminal(run[-1].text):
        return False
    if sig == "large":
        return not run[0].ocr or _ocr_heading_ok(run, prev, st)
    first, last = run[0], run[-1]
    if len(run) > 3:
        return False
    # must start a block
    gap_before = prev is None or not _same_flow(prev, first) or _big_gap(st, prev, first)
    starts_block = (gap_before or _terminal(prev.text) or prev.run_id is not None
                    or abs(prev.size - first.size) > max(0.6, 0.08 * first.size))
    if not starts_block:
        return False
    tight_next = nxt is not None and _same_flow(last, nxt) and not _big_gap(st, last, nxt)
    if tight_next and _starts_lower(nxt.text):
        return False
    if tight_next and len(run) == 1:
        left, right = st.edge(first)
        if first.x1 - left >= 0.92 * (right - left) and first.x0 - left < 0.5 * first.size:
            return False
    # bullets never mark headings; a numbered line next to a sibling item is a list item
    if first.marker:
        if first.marker_strong or not any(f[0] in "nar" for f in first.marker_family):
            return False
        for other in (prev, nxt):
            if other is not None and other.marker and (first.marker_family & other.marker_family):
                return False
    # table header rows: cells far apart, or a numeric row right below
    if any(L.tabular for L in run):
        return False
    if tight_next and _letter_ratio(nxt.text) < 0.4:
        return False
    if sig == "caps":
        gap_after = nxt is None or not _same_flow(last, nxt) or _big_gap(st, last, nxt)
        if not (gap_before or gap_after) or words > 10:
            return False
    return True


def _ocr_heading_ok(run: list[_L], prev: Optional[_L], st: _Stats) -> bool:
    """Extra evidence for a large-type heading on an OCR page, where sizes are measured
    from the scan: a line that continues a sentence or a list item is not a heading."""
    first = run[0]
    if _starts_lower(first.text):
        return False
    if prev is None or not _same_flow(prev, first) or _big_gap(st, prev, first) or prev.run_id is not None:
        return True
    if prev.marker and first.x0 >= prev.text_x - 0.5 * first.size:
        return False          # wrapped line of a list item
    return _terminal(prev.text)


# --------------------------------------------------------------------------- lists

def _ocr_marker(L: _L) -> Optional[tuple[str, frozenset, bool, int]]:
    """Bullet candidate of an OCR line: any bullet glyph or look-alike, one shared family.

    Symbol look-alikes need at least a word space after them, letters ("e", "o") a gap
    clearly wider than a word space, measured on the scan's word boxes.
    """
    p = _parse_marker(L.text)
    if p is not None and not any(f[0] == "b" for f in p[1]):
        return p                                   # numbered / lettered / emoji: as usual
    q = _parse_ocr_bullet(L.text)
    if q is None:
        if p is not None:
            return p[0], frozenset({"bocr"}), p[2], p[3]
        return None
    marker, drop, letter = q
    # OCR spans are words with their own boxes. The gap is the white space between the
    # marker and the text, not counting a stray second glyph ("* — Cambia", "e = 250").
    pos, tok_x1, text_x0, stray = 0, None, None, 0.0
    for sp in L.spans:
        end = pos + len(sp.text)
        if sp.text.strip():
            if pos < drop and not L.text[drop:end].strip():
                if tok_x1 is None:
                    tok_x1 = sp.bbox.x1
                else:
                    stray += sp.bbox.width
            elif text_x0 is None:
                text_x0 = sp.bbox.x0
        pos = end
    if tok_x1 is None or text_x0 is None:
        return None
    gap = text_x0 - tok_x1 - stray
    need = _OCR_LETTER_GAP_EM if letter else _OCR_GLYPH_GAP_EM
    strong = p is not None and p[2]
    if gap < need * L.size and not strong:
        return None
    L.marker_gap = gap
    return marker, frozenset({"bocr"}), strong, drop


def _raw_markers(seq: list) -> None:
    """Parse list-marker candidates (confirmation happens in _mark_lists)."""
    for L in (e for e in seq if isinstance(e, _L)):
        if L.marker:      # attached from a separate marker object
            continue
        if L.ocr:
            p = _ocr_marker(L)
            if p is None or not L.text[p[3]:].strip():
                continue
        else:
            p = _parse_marker(L.text)
            if p is None or not L.text.strip()[len(p[0]):].strip():
                continue
        marker, fam, strong, drop = p
        L.marker, L.marker_family, L.marker_strong = marker, fam, strong
        L.marker_x = L.x0
        L.text_x = _x_at_char(L.spans, drop, L.x0 + 2 * L.size)
        L._drop = drop  # type: ignore[attr-defined]


def _mark_lists(seq: list, st: _Stats) -> None:
    lines = [e for e in seq if isinstance(e, _L)]
    for i, L in enumerate(lines):
        if not L.marker or L.run_id is not None:
            continue
        ok = L.marker_strong
        if not ok:
            for step in (-1, 1):
                j = i + step
                while 0 <= j < len(lines) and abs(j - i) <= 12:
                    M = lines[j]
                    if M.run_id is not None or abs(M.page - L.page) > 1:
                        break
                    if M.marker and (M.marker_family & L.marker_family) and abs(M.marker_x - L.marker_x) <= 1.5 * st.body:
                        ok = True
                        break
                    j += step
                if ok:
                    break
        if not ok:
            left, right = st.edge(L)
            indent = L.x0 - left
            ok = 0.5 * st.body <= indent <= 0.3 * (right - left)
        if ok:
            L.is_list = True
            drop = getattr(L, "_drop", 0)
            if drop:
                L.spans = _drop_chars(L.spans, drop)
        else:
            L.marker, L.marker_family = "", frozenset()


# --------------------------------------------------------------------------- blocks

@dataclass
class _B:
    kind: BlockKind
    lines: list = field(default_factory=list)
    image: Optional[ImageRef] = None
    page: int = 0
    text: str = ""
    level: Optional[int] = None
    list_info: Optional[ListInfo] = None

    @property
    def first(self) -> _L:
        return self.lines[0]

    def bbox(self) -> BBox:
        if self.image is not None:
            return self.image.bbox
        first = self.lines[0]
        return BBox.union_all([L.bbox for L in self.lines
                               if L.page == first.page and L.region == first.region and L.column == first.column])

    def full_bbox(self) -> BBox:
        if self.image is not None:
            return self.image.bbox
        return BBox.union_all([L.bbox for L in self.lines if L.page == self.lines[0].page])


def _join(parts_plain: list[str], parts_md: list[str]) -> tuple[str, str]:
    """Join line texts with hyphenation repair. Decisions use the plain text; md follows."""
    plain, md = parts_plain[0], parts_md[0]
    for p, m in zip(parts_plain[1:], parts_md[1:]):
        sep, cut = _hyphen_join(plain, p)
        if cut:
            plain = plain.rstrip()[:-1]
            mm = re.match(r"^(.*?)([-‐­])(\W*)$", md.rstrip(), re.S)
            if mm and set(mm.group(3)) <= set("*_"):
                md = mm.group(1) + mm.group(3)
        plain = plain.rstrip() + sep + p.lstrip()
        md = _md_concat(md.rstrip(), m.lstrip(), sep)
    return _collapse(plain), _collapse(md)


def _md_concat(a: str, b: str, sep: str) -> str:
    if not sep:
        ma = re.search(r"(\*+)$", a)
        mb = re.match(r"^(\*+)", b)
        if ma and mb and ma.group(1) == mb.group(1):
            return a[: -len(ma.group(1))] + b[len(mb.group(1)):]
    return a + sep + b


def _hyphen_join(prev: str, nxt: str) -> tuple[str, bool]:
    """Return (separator, remove_trailing_hyphen) for joining two lines."""
    p = prev.rstrip()
    n = nxt.lstrip()
    if not p or not n:
        return " ", False
    last = p[-1]
    if last == _SOFT_HYPHEN:
        return "", True
    before = p[-2] if len(p) >= 2 else " "
    if last in _HYPHENS and before.isalpha():
        word = p.split()[-1] if p.split() else p
        fragment = word[:-1]
        first = n[0]
        if any(h in fragment for h in "-‐"):
            return "", False
        if first.isalpha() and first.islower():
            return "", True
        return "", False
    if last in "–—" and before.isalpha():
        return "", False
    return " ", False


def _continues(cur: _B, prev: _L, L: _L, st: _Stats) -> bool:
    if L.run_id is not None or L.is_list:
        return False
    if abs(L.size - prev.size) > max(0.6, 0.08 * max(L.size, prev.size)):
        return False
    if not _same_flow(prev, L):
        return _jump_ok(prev, L) and _continues_across(prev, L, st)
    if _big_gap(st, prev, L):
        return False
    left, right = st.edge(L)
    width = right - left
    if cur.kind == BlockKind.LIST_ITEM:
        item = cur.first
        if L.x0 >= item.text_x - 0.5 * L.size:
            return True
        # unhung wrap back at the marker position: only for an obviously unfinished word/sentence
        return L.x0 >= item.marker_x - 0.3 * L.size and (
            _starts_lower(L.text) or prev.text.rstrip()[-1:] in _HYPHENS + _SOFT_HYPHEN)
    indent = L.x0 - left
    if 0.6 * L.size <= indent <= 0.35 * width and prev.x0 - left < 0.3 * L.size:
        return False
    if _terminal(prev.text) and prev.x1 - left < 0.7 * width:
        return False
    return True


def _jump_ok(a: _L, b: _L) -> bool:
    """A flow may continue from a's region into b's: main -> main, column or page jump only."""
    if a.role != "main" or b.role != "main" or a.region == b.region:
        return False
    if b.page > a.page:
        return True
    return b.page == a.page and b.column > a.column and b.ncols == a.ncols


def _continues_across(prev: _L, L: _L, st: _Stats) -> bool:
    """Paragraph continuation over a column/page jump (no vertical gap is available there).

    Continue when the sentence is unfinished or the next line starts lowercase. After a
    finished sentence, continue only when the last line is not short (a paragraph's last line
    usually is) and the next line is not first-line indented.
    """
    if not _terminal(prev.text) or _starts_lower(L.text):
        return True
    pl, pr = st.edge(prev)
    if prev.x1 - pl < 0.7 * (pr - pl):
        return False
    nl, nr = st.edge(L)
    return L.x0 - nl < 0.6 * L.size


def _segment(seq: list, st: _Stats) -> list[_B]:
    blocks: list[_B] = []
    cur: Optional[_B] = None
    prev: Optional[_L] = None
    pending: list[_B] = []     # images (and resumed-over blocks) emitted after the current block

    def close():
        nonlocal cur
        if cur is not None:
            blocks.append(cur)
            cur = None
        blocks.extend(pending)
        pending.clear()

    def resume(L: _L) -> Optional[_B]:
        """Reopen the last main-flow paragraph when only footnotes/sidebars/images followed it."""
        for k in range(len(blocks) - 1, -1, -1):
            b = blocks[k]
            if b.kind == BlockKind.IMAGE or (b.lines and all(M.role != "main" for M in b.lines)):
                continue
            if b.kind in (BlockKind.PARAGRAPH, BlockKind.LIST_ITEM) and k < len(blocks) - 1 \
                    and _continues(b, b.lines[-1], L, st):
                tail = blocks[k + 1:]
                del blocks[k:]
                pending.extend(tail)
                return b
            return None
        return None

    for e in seq:
        if not isinstance(e, _L):
            if e.image is not None:
                if cur is None:
                    blocks.append(_B(kind=BlockKind.IMAGE, image=e.image, page=e.page_index))
                else:
                    pending.append(_B(kind=BlockKind.IMAGE, image=e.image, page=e.page_index))
            continue
        L = e
        if L.run_id is not None:
            if cur is not None and cur.kind == BlockKind.HEADING and cur.first.run_id == L.run_id:
                cur.lines.append(L)
            else:
                close()
                cur = _B(kind=BlockKind.HEADING, lines=[L], page=L.page)
        elif L.is_list:
            close()
            cur = _B(kind=BlockKind.LIST_ITEM, lines=[L], page=L.page)
        elif (cur is not None and cur.kind in (BlockKind.PARAGRAPH, BlockKind.LIST_ITEM)
              and prev is not None and _continues(cur, prev, L, st)):
            cur.lines.append(L)
        else:
            close()
            back = resume(L) if L.role == "main" else None
            if back is not None:
                back.lines.append(L)
                cur = back
            else:
                cur = _B(kind=BlockKind.PARAGRAPH, lines=[L], page=L.page)
        prev = L
    close()

    for b in blocks:
        if b.image is not None:
            continue
        plain = [L.text for L in b.lines]
        md = [L.md() for L in b.lines]
        p, m = _join(plain, md)
        b.text = p if b.kind == BlockKind.HEADING else m
    return [b for b in blocks if b.image is not None or b.text]


def _assign_levels(blocks: list[_B], any_ocr: bool = False) -> None:
    """Heading levels from heading styles. ``any_ocr``: the document has OCR'd pages, whose
    sizes are measured from the scan (a few percent off, also against the text-layer
    pages of the same document) and whose weight is unknown: sizes cluster with a
    relative tolerance and bold is not part of the style."""
    heads = [b for b in blocks if b.kind == BlockKind.HEADING]
    if not heads:
        return
    sizes = sorted({round(b.first.size * 2) / 2 for b in heads}, reverse=True)
    clusters: dict[float, int] = {}
    c = 0
    for k, s in enumerate(sizes):
        tol = max(0.75, _OCR_LEVEL_TOL * s) if any_ocr else 0.75
        if k and sizes[k - 1] - s > tol:
            c += 1
        clusters[s] = c

    def key(b: _B) -> tuple:
        bold = False if any_ocr else b.first.bold
        return (clusters[round(b.first.size * 2) / 2], not bold, not _is_caps(b.text))
    rank = {k: i + 1 for i, k in enumerate(sorted({key(b) for b in heads}))}
    for b in heads:
        b.level = min(6, rank[key(b)])


def _assign_lists(blocks: list[_B], st: _Stats) -> None:
    list_id = -1
    i = 0
    while i < len(blocks):
        if blocks[i].kind != BlockKind.LIST_ITEM:
            i += 1
            continue
        j = i
        while j < len(blocks) and blocks[j].kind == BlockKind.LIST_ITEM:
            j += 1
        group = blocks[i:j]
        tol = max(3.0, 0.5 * st.body)
        xs = sorted(b.first.marker_x for b in group)
        levels: list[float] = []
        for x in xs:
            if not levels or x - levels[-1] > tol:
                levels.append(x)
        list_id += 1
        for b in group:
            depth = 0
            for d, x in enumerate(levels):
                if b.first.marker_x >= x - tol:
                    depth = d
            fam = b.first.marker_family
            ordered = any(f[0] in "nar" for f in fam)
            b.list_info = ListInfo(ordered=ordered, list_id=list_id, depth=min(depth, 5), marker=b.first.marker)
        i = j


def _caption_like(b: _B, st: _Stats) -> tuple[bool, bool]:
    """(eligible, strong): eligible = short + (smaller or prefixed); strong = prefix + (small/italic)."""
    if b.kind not in (BlockKind.PARAGRAPH, BlockKind.HEADING) or not b.lines:
        return False, False
    plain = re.sub(r"[*_]", "", b.text)
    if len(plain.split()) > 60 or len(b.lines) > 4:
        return False, False
    prefixed = bool(_CAPTION_RE.match(plain.strip()))
    small = b.first.size < 0.95 * st.body
    italic = all(L.italic for L in b.lines)
    eligible = (small or prefixed) and (b.kind == BlockKind.PARAGRAPH or prefixed)
    return eligible, prefixed and (small or italic)


def _near(img: _B, b: _B, st: _Stats) -> bool:
    if b.page != img.page or img.image is None:
        return False
    ib, bb = img.image.bbox, b.full_bbox()
    vgap = max(bb.y0 - ib.y1, ib.y0 - bb.y1)
    hover = min(ib.x1, bb.x1) - max(ib.x0, bb.x0)
    return vgap <= 3 * st.body and hover > -st.body


def _assign_captions(blocks: list[_B], st: _Stats) -> list[_B]:
    out = list(blocks)
    used: set[int] = set()
    k = 0
    while k < len(out):
        img = out[k]
        if img.kind != BlockKind.IMAGE:
            k += 1
            continue
        found = None
        for off in (1, -1, 2, 3, -2):
            j = k + off
            if not (0 <= j < len(out)) or id(out[j]) in used:
                continue
            b = out[j]
            if b.kind == BlockKind.IMAGE:
                continue
            elig, _ = _caption_like(b, st)
            if elig and _near(img, b, st):
                found = j
                break
        if found is not None:
            b = out[found]
            b.kind = BlockKind.CAPTION
            b.level = None
            if b.text and b.first.run_id is not None:
                b.text = _join([L.text for L in b.lines], [L.md() for L in b.lines])[1]
            used.add(id(b))
            below = b.full_bbox().y0 >= img.image.bbox.y0  # type: ignore[union-attr]
            out.pop(found)
            k2 = out.index(img)
            out.insert(k2 + 1 if below else k2, b)
            k = out.index(img) + 1
            continue
        k += 1
    for b in out:
        if b.kind == BlockKind.PARAGRAPH and id(b) not in used:
            _, strong = _caption_like(b, st)
            if strong:
                b.kind = BlockKind.CAPTION
    return out


# --------------------------------------------------------------------------- entry point

def build_blocks(items: list[ReadingItem], doc: Document) -> list[StructBlock]:
    body = _body_size(items)
    ocr_pages = frozenset(p.index for p in doc.pages if p.text_source == "ocr")
    seq = _prepare(items, body, ocr_pages)
    st = _stats(seq, body)
    _raw_markers(seq)
    _mark_headings(seq, st)
    _mark_lists(seq, st)
    blocks = _segment(seq, st)
    blocks = _assign_captions(blocks, st)
    _assign_levels(blocks, bool(ocr_pages))
    _assign_lists(blocks, st)

    out: list[StructBlock] = []
    for b in blocks:
        if b.kind == BlockKind.IMAGE and b.image is not None:
            out.append(StructBlock(kind=BlockKind.IMAGE, text="", page_index=b.image.page_index,
                                   bbox=b.image.bbox, image=b.image))
            continue
        pages = [L.page for L in b.lines]
        last = max(pages)
        text = b.text
        out.append(StructBlock(
            kind=b.kind, text=text, page_index=b.first.page, bbox=b.bbox(),
            level=b.level if b.kind == BlockKind.HEADING else None,
            list_info=b.list_info if b.kind == BlockKind.LIST_ITEM else None,
            font_size=b.first.size,
            page_end=last if last != b.first.page else None,
        ))
    return out
