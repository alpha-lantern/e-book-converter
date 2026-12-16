"""
Extract stage: PDF -> ir.Document.

    extract_document(pdf_path) -> ir.Document

What this stage produces, per page:

* ``Page.lines``: true *visual* lines (what a reader sees as one line), built from
  PyMuPDF's ``rawdict`` output (character level), with word spacing repaired so
  that ``Line.text`` reads correctly.
* ``Page.images``: raster images placed on the page, re-encoded as WebP.
* ``Page.text_source``: ``"pdf"`` when the text layer has text, ``"ocr"`` when the
  page had no usable text layer and OCR recovered text (see the OCR section),
  ``"none"`` otherwise.

Line building (all thresholds are multiples of the font size, "em"):

1. **Split** every PyMuPDF line wherever two consecutive visible glyphs are more
   than ``_SPLIT_GAP_EM`` (2.0 em) apart. PyMuPDF sometimes glues two columns
   whose baselines align into one line; a gap that wide is a gutter or a tab
   stop, never a word space. (Side effect: a table-of-contents line "Title    12"
   becomes two lines; reading order puts them back side by side.)
2. **Merge** fragments that sit on the same visual line: same baseline (within
   ``_BASELINE_TOL_EM`` = 0.3 em of the smaller font) or a smaller super/subscript
   inside the neighbour's vertical extent, and horizontally adjacent: gap at most
   ``_MERGE_GAP_EM`` (0.8 em), or ``_MARKER_GAP_EM`` (3.0 em) when the left
   fragment is a list marker / emoji / number (bullet hanging indents are wide).
   A gap wider than that is treated as a column gutter and never merged.
3. **Drop caps**: a 1-2 letter fragment at least ``_DROP_CAP_RATIO`` (1.8x) bigger
   than the line to its right, whose top it shares, is prepended to that line
   without a space ("O" + "nce upon" -> "Once upon").
4. **Duplicates**: identical text drawn twice at (almost) the same position (a
   "fake bold" or shadow effect) is kept once.
5. **Word spacing**: between consecutive spans of a line, when the horizontal gap
   exceeds ``_SPACE_GAP_EM`` (0.15 em of the smaller font; a real space is
   ~0.25-0.33 em, kerning and italic correction stay below ~0.1 em) and neither
   side already has whitespace, one space is appended to the *left* span.

Invisible characters: zero-width format characters (U+200B, U+200C, U+200D, U+2060,
U+FEFF) are dropped while span text is built (see ``_strip_zero_width``), except a
ZWJ inside an emoji sequence and a ZWJ/ZWNJ between two letters of a non-Latin
script, where they change how the text renders. Soft hyphens are kept (the
structure stage handles them).

The text layer and OCR feed the same builder: ``_text_source_for_page`` is the
single place that picks a page's text source. OCR (Tesseract through PyMuPDF) is
configured in one place, the "OCR" section below (``CODEX_OCR*`` environment
variables); without Tesseract, textless pages stay textless and a warning says so.
"""
from __future__ import annotations

import bisect
import hashlib
import io
import itertools
import math
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field
from statistics import median
from pathlib import Path
from typing import Callable, Optional

import fitz
from PIL import Image, ImageDraw

from .ir import BBox, Document, ImageRef, Line, Page, Span

# --------------------------------------------------------------------------- thresholds

_SPLIT_GAP_EM = 2.0        # glyph gap inside a PyMuPDF line that starts a new fragment
_MERGE_GAP_EM = 0.8        # max gap to merge two ordinary fragments into one line
_MARKER_GAP_EM = 3.0       # max gap after a list marker / emoji / number fragment
_MIN_MERGE_GAP_EM = -0.5   # overlap tolerated when merging (negative gap)
_BASELINE_TOL_EM = 0.3     # baselines closer than this (in em of the smaller font) are "the same"
_SCRIPT_RATIO = 0.85       # a fragment smaller than this ratio may be a super/subscript
_SPACE_GAP_EM = 0.15       # gap between spans that means a missing word space
_DROP_CAP_RATIO = 1.8      # drop cap: font size at least this times the text it starts
_DROP_CAP_GAP_EM = 1.5     # max gap between a drop cap and its line (em of the line)
_DUP_TOL_EM = 0.25         # identical text closer than this is a duplicate draw
# OCR only: characters a scanned bullet is commonly read as (on top of real bullet glyphs).
_OCR_BULLET_LOOKALIKES = frozenset("•·∙◦●○▪■*«»+©®°º¢¤@oOeécC0")

# Images
_MIN_IMAGE_PX = 24             # either side smaller -> decoration / spacer
_MIN_IMAGE_AREA_SHARE = 0.01   # placed area below 1% of the page -> decoration (icons, rules)
_BACKGROUND_AREA_SHARE = 0.85  # covers >= 85% of the page and the page has text -> background
_MAX_IMAGE_SIDE = 2000         # downscale beyond this many px on the long side
_WEBP_QUALITY = 80

# PyMuPDF flags
_FONT_BOLD = fitz.TEXT_FONT_BOLD          # span["flags"] bit 16
_FONT_ITALIC = fitz.TEXT_FONT_ITALIC      # span["flags"] bit 2
_CHAR_SYNTH_BOLD = 8                      # span["char_flags"]: FZ_STEXT_BOLD (synthetic bold)
_CHAR_FILLED = 16                         # FZ_STEXT_FILLED
_CHAR_STROKED = 32                        # FZ_STEXT_STROKED
# Text extraction flags: keep whitespace, clip to the mediabox, expand ligatures (no
# TEXT_PRESERVE_LIGATURES: "fi" reads better than U+FB01 in a reflowed book), no images
# (handled separately), no dehyphenation (the structure stage does it with context).
_TEXT_FLAGS = fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_MEDIABOX_CLIP

# --------------------------------------------------------------------------- style hints

_BOLD_RE = re.compile(r"bold|black|heavy|semibold|demibold|demi|extrabold|ultrabold|fett", re.I)
_ITALIC_RE = re.compile(r"italic|oblique|slanted|inclined|kursiv", re.I)
# Style suffix such as "MinionPro-It", "MinionPro-BoldIt", "Foo,Ital".
_ITALIC_SUFFIX_RE = re.compile(r"[-,_](?:[a-z]*)(?:it|ital)$", re.I)


def _style_name(font: str) -> str:
    """Font name without the subset prefix ("ABCDEF+Arial-BoldMT" -> "Arial-BoldMT")."""
    return font.split("+", 1)[1] if re.match(r"^[A-Z]{6}\+", font) else font


def _is_bold(font: str, flags: int, char_flags: int) -> bool:
    if flags & _FONT_BOLD or char_flags & _CHAR_SYNTH_BOLD:
        return True
    if (char_flags & (_CHAR_FILLED | _CHAR_STROKED)) == (_CHAR_FILLED | _CHAR_STROKED):
        return True  # fill+stroke render mode: synthetic bold
    return bool(_BOLD_RE.search(_style_name(font)))


def _is_italic(font: str, flags: int) -> bool:
    name = _style_name(font)
    return bool(flags & _FONT_ITALIC or _ITALIC_RE.search(name) or _ITALIC_SUFFIX_RE.search(name))


# --------------------------------------------------------------------------- fragments

@dataclass
class _Run:
    """Characters of one PyMuPDF span inside one fragment."""
    text: str
    x0: float
    x1: float
    y0: float
    y1: float
    size: float
    font: str
    bold: bool
    italic: bool
    color: Optional[int]
    baseline: float = 0.0
    ink_x0: Optional[float] = None     # extent of the visible (non-space) glyphs
    ink_x1: Optional[float] = None


@dataclass
class _Frag:
    """A horizontal piece of text: becomes (part of) one visual line."""
    runs: list[_Run]
    horizontal: bool
    order: int                         # position in the content stream (for stable output)
    rtl: bool = False
    bbox: BBox = field(init=False)
    baseline: float = field(init=False)

    def __post_init__(self) -> None:
        self.bbox = BBox(min(r.x0 for r in self.runs), min(r.y0 for r in self.runs),
                         max(r.x1 for r in self.runs), max(r.y1 for r in self.runs))
        # Baseline of the dominant run (most visible characters, then biggest font):
        # a leading superscript must not define the fragment's baseline.
        main = max(self.runs, key=lambda r: (len(r.text.strip()), r.size))
        self.baseline = main.baseline

    @property
    def text(self) -> str:
        return "".join(r.text for r in self.runs)

    @property
    def size(self) -> float:
        best: dict[float, int] = {}
        for r in self.runs:
            n = len(r.text.strip())
            best[r.size] = best.get(r.size, 0) + n
        return max(best.items(), key=lambda kv: (kv[1], kv[0]))[0]


_MARKER_RE = re.compile(
    r"^(?:[\(\[]?(?:\d{1,3}|[a-zA-Z]|[ivxlcdmIVXLCDM]{1,6})[.):\]]"   # 1.  a)  iv.  (3)
    r"|\d{1,3}"                                                       # bare number
    r"|[^\w\s]{1,8})$"                                                # bullet / dash / emoji
)


def _is_marker(text: str) -> bool:
    """A short list marker, bullet glyph, emoji or number that may be followed by a wide gap."""
    t = text.strip().replace("​", "")
    return 0 < len(t) <= 8 and bool(_MARKER_RE.match(t))


# Zero-width format characters that some producers (notably Google Docs) leave in the
# text layer: ZERO WIDTH SPACE, ZWNJ, ZWJ, WORD JOINER and BOM / ZERO WIDTH NO-BREAK SPACE.
_ZWSP, _ZWNJ, _ZWJ, _WJ, _BOM = "\u200b", "\u200c", "\u200d", "\u2060", "\ufeff"
_ZERO_WIDTH = frozenset((_ZWSP, _ZWNJ, _ZWJ, _WJ, _BOM))
_EMOJI_MODIFIERS = frozenset(("\ufe0f", "\u20e3"))  # VS16 (emoji presentation), keycap


def _is_emoji_part(c: str) -> bool:
    """Emoji base, skin-tone modifier or presentation selector (good enough for ZWJ context)."""
    if not c:
        return False
    if c in _EMOJI_MODIFIERS:
        return True
    return ord(c) >= 0x2000 and unicodedata.category(c) in ("So", "Sk")


def _is_complex_letter(c: str) -> bool:
    """A letter or mark of a script from U+0590 on (Hebrew, Arabic, Indic, ...), where
    ZWJ/ZWNJ select joining or conjunct forms and so are part of the spelling."""
    return bool(c) and ord(c) >= 0x0590 and unicodedata.category(c)[0] in ("L", "M")


def _keep_zero_width(c: str, prev: str, nxt: str) -> bool:
    if c == _ZWJ and _is_emoji_part(prev) and _is_emoji_part(nxt):
        return True  # emoji ZWJ sequence, e.g. family or profession emoji
    if c in (_ZWJ, _ZWNJ) and _is_complex_letter(prev) and _is_complex_letter(nxt):
        return True
    return False


def _strip_zero_width(text: str, before: str = "", after: str = "") -> str:
    """Drop zero-width format characters from ``text``; ``before``/``after`` are the
    neighbouring characters outside ``text`` (context for the ZWJ/ZWNJ exceptions)."""
    if not any(c in _ZERO_WIDTH for c in text):
        return text
    out: list[str] = []
    for k, c in enumerate(text):
        if c in _ZERO_WIDTH:
            prev = out[-1] if out else before
            nxt = next((d for d in text[k + 1:] if d not in _ZERO_WIDTH), after)
            if not _keep_zero_width(c, prev, nxt):
                continue
        out.append(c)
    return "".join(out)


def _has_rtl(text: str) -> bool:
    return any(unicodedata.bidirectional(c) in ("R", "AL") for c in text)


def _frags_from_rawdict(raw: dict, order_start: int = 0) -> list[_Frag]:
    """Turn PyMuPDF rawdict blocks into fragments, splitting lines at wide glyph gaps."""
    frags: list[_Frag] = []
    order = order_start
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            continue
        for rline in block.get("lines", []):
            dx, dy = rline.get("dir", (1.0, 0.0))
            horizontal = dx > 0.99 and abs(dy) < 0.01
            pieces: list[list[_Run]] = [[]]
            last_ink_x1: Optional[float] = None
            rspans = rline.get("spans", [])
            span_chars = [span.get("chars") if span.get("chars") is not None
                          # "dict" output (no chars): one char-less run per span
                          else [{"c": span.get("text", ""), "bbox": span["bbox"], "origin": span["origin"]}]
                          for span in rspans]
            prev_c = ""  # last kept character of this line (context for zero-width chars)
            for si, span in enumerate(rspans):
                chars = span_chars[si]
                size = float(span.get("size") or 0.0) or 1.0
                font = span.get("font", "") or ""
                flags = int(span.get("flags", 0) or 0)
                cflags = int(span.get("char_flags", 0) or 0)
                style = dict(size=size, font=font, bold=_is_bold(font, flags, cflags),
                             italic=_is_italic(font, flags), color=span.get("color"))
                sy0, sy1 = span["bbox"][1], span["bbox"][3]
                current: Optional[_Run] = None
                for k, ch in enumerate(chars):
                    c = ch.get("c", "")
                    if c and any(z in _ZERO_WIDTH for z in c):
                        rest = itertools.chain(chars[k + 1:], *span_chars[si + 1:])
                        nxt = next((d for x in rest for d in x.get("c", "") if d not in _ZERO_WIDTH), "")
                        c = _strip_zero_width(c, prev_c[-1:], nxt)
                    if not c:
                        continue
                    prev_c = c
                    cx0, cx1 = ch["bbox"][0], ch["bbox"][2]
                    ink = not c.isspace()
                    if (ink and horizontal and last_ink_x1 is not None
                            and cx0 - last_ink_x1 > _SPLIT_GAP_EM * size):
                        pieces.append([])
                        current = None
                    if current is None:
                        base = float(ch["origin"][1]) if "origin" in ch else sy1
                        current = _Run(text="", x0=cx0, x1=cx1, y0=sy0, y1=sy1, baseline=base, **style)
                        pieces[-1].append(current)
                    current.text += c
                    current.x0 = min(current.x0, cx0)
                    current.x1 = max(current.x1, cx1)
                    if ink:
                        current.ink_x0 = cx0 if current.ink_x0 is None else min(current.ink_x0, cx0)
                        current.ink_x1 = cx1 if current.ink_x1 is None else max(current.ink_x1, cx1)
                        last_ink_x1 = cx1 if last_ink_x1 is None or not horizontal else max(last_ink_x1, cx1)
            for runs in pieces:
                runs = [r for r in runs if r.text]
                if not runs or not "".join(r.text for r in runs).strip():
                    continue
                _trim_runs(runs)
                if not runs:
                    continue
                text = "".join(r.text for r in runs)
                frags.append(_Frag(runs=runs, horizontal=horizontal, order=order,
                                   rtl=_has_rtl(text)))
                order += 1
    return frags


def _trim_runs(runs: list[_Run]) -> None:
    """Strip leading whitespace of the first run and trailing whitespace of the last (in place)."""
    while runs and not runs[0].text.strip():
        runs.pop(0)
    while runs and not runs[-1].text.strip():
        runs.pop()
    if runs:
        first, last = runs[0], runs[-1]
        first.text = first.text.lstrip()
        last.text = last.text.rstrip()
        # Shrink the outer boxes to the visible glyphs so stripped spaces don't hide a gap.
        if first.ink_x0 is not None:
            first.x0 = first.ink_x0
        if last.ink_x1 is not None:
            last.x1 = last.ink_x1


# --------------------------------------------------------------------------- merging into visual lines

def _vis_size(runs: list[_Run], fallback: float) -> float:
    sizes = [r.size for r in runs if r.text.strip()]
    return max(sizes) if sizes else fallback


def _is_ocr_bullet(text: str) -> bool:
    """OCR only: a 1-2 character fragment that may be a misread bullet ("e", "o", "©", "«")."""
    t = text.strip()
    return 0 < len(t) <= 2 and all(c in _OCR_BULLET_LOOKALIKES for c in t)


def _same_line(a: _Frag, b: _Frag, ocr: bool = False) -> bool:
    """True when ``b`` continues ``a`` on the same visual line (``b`` to the right of ``a``).

    ``ocr``: the fragments come from OCR, where a bullet may be read as a letter ("e", "o"):
    such a fragment gets the list-marker gap too.
    """
    if not (a.horizontal and b.horizontal) or a.rtl or b.rtl:
        return False
    sa, sb = a.size, b.size
    small, big = min(sa, sb), max(sa, sb)
    gap = b.bbox.x0 - a.bbox.x1
    if gap < _MIN_MERGE_GAP_EM * small:
        return False
    if big >= _DROP_CAP_RATIO * small and _is_cap_text(a.text if sa > sb else b.text):
        return False  # drop / raised initial: handled by _attach_drop_caps
    if abs(a.baseline - b.baseline) <= _BASELINE_TOL_EM * small:
        marker = _is_marker(a.text) or (ocr and _is_ocr_bullet(a.text))
        limit = (_MARKER_GAP_EM if marker else _MERGE_GAP_EM) * small
        return gap <= limit
    # Super/subscript at the junction: the smaller edge run sits inside the other's extent.
    ra, rb = a.runs[-1], b.runs[0]
    ea, eb = _vis_size([ra], sa), _vis_size([rb], sb)
    if min(ea, eb) < _SCRIPT_RATIO * max(ea, eb):
        s_run, g_frag = (ra, b) if ea < eb else (rb, a)
        g = max(ea, eb)
        cy = (s_run.y0 + s_run.y1) / 2
        if (g_frag.bbox.y0 - 0.1 * g <= cy <= g_frag.bbox.y1 + 0.1 * g
                and len(s_run.text.strip()) <= 4 and gap <= 0.5 * g):
            return True
    return False


def _is_cap_text(text: str) -> bool:
    t = text.strip()
    return 1 <= len(t) <= 2 and all(c.isalpha() for c in t)


def _dedupe(frags: list[_Frag]) -> list[_Frag]:
    """Drop text drawn twice at (almost) the same spot.

    A copy slightly offset from the original is the classic "fake bold" trick
    (several draws a fraction of a point apart), so the kept copy gets a bold hint.
    """
    out: list[_Frag] = []
    seen: dict[str, list[_Frag]] = {}
    for f in frags:
        key = f.text.strip()
        dup = False
        for g in seen.get(key, []):
            tol = _DUP_TOL_EM * f.size
            dx, dy = abs(g.bbox.x0 - f.bbox.x0), abs(g.baseline - f.baseline)
            if dx <= tol and dy <= tol:
                dup = True
                if 0.05 < max(dx, dy) <= 0.1 * f.size:
                    for r in g.runs:
                        r.bold = True
                break
        if not dup:
            seen.setdefault(key, []).append(f)
            out.append(f)
    return out


def _chain_fragments(frags: list[_Frag], ocr: bool = False) -> list[list[_Frag]]:
    """Group fragments into visual lines (left-to-right chains)."""
    by_x = sorted(range(len(frags)), key=lambda i: (frags[i].bbox.x0, frags[i].baseline))
    by_cy = sorted(range(len(frags)), key=lambda i: frags[i].bbox.cy)
    cys = [frags[i].bbox.cy for i in by_cy]
    max_size = max((f.size for f in frags), default=0.0)
    left_of: dict[int, int] = {}
    right_of: dict[int, int] = {}
    for j in by_x:
        b = frags[j]
        best, best_key = None, None
        # Only fragments whose vertical centre is near b's can share its line.
        window = 2 * max(b.size, max_size)
        lo, hi = bisect.bisect_left(cys, b.bbox.cy - window), bisect.bisect_right(cys, b.bbox.cy + window)
        for i in by_cy[lo:hi]:
            if i == j or i in right_of:
                continue
            a = frags[i]
            if a.bbox.x0 >= b.bbox.x0 or abs(a.bbox.cy - b.bbox.cy) > 2 * max(a.size, b.size):
                continue
            if not _same_line(a, b, ocr):
                continue
            key = (abs(a.baseline - b.baseline), b.bbox.x0 - a.bbox.x1)
            if best_key is None or key < best_key:
                best, best_key = i, key
        if best is not None:
            left_of[j] = best
            right_of[best] = j
    chains: list[list[_Frag]] = []
    for i in range(len(frags)):
        if i in left_of:
            continue
        chain = [i]
        while chain[-1] in right_of:
            chain.append(right_of[chain[-1]])
        chains.append([frags[k] for k in chain])
    return chains


def _attach_drop_caps(chains: list[list[_Frag]]) -> list[list[_Frag]]:
    """Prepend a drop-cap chain (1-2 big letters) to the line its top aligns with."""
    caps = []
    for idx, ch in enumerate(chains):
        if len(ch) != 1:
            continue
        if _is_cap_text(ch[0].text) and ch[0].horizontal:
            caps.append(idx)
    used: set[int] = set()
    consumed: set[int] = set()
    for ci in caps:
        cap = chains[ci][0]
        best, best_y = None, None
        for li, line in enumerate(chains):
            if li == ci or li in used or li in consumed:
                continue
            first = line[0]
            if not first.horizontal or first.size * _DROP_CAP_RATIO > cap.size:
                continue
            gap = first.bbox.x0 - cap.bbox.x1
            if gap < -0.2 * first.size or gap > _DROP_CAP_GAP_EM * first.size:
                continue
            # The line must start beside the cap: the topmost such line wins (drop cap:
            # the first of the lines it spans; raised cap: the line on its baseline).
            if not (cap.bbox.y0 - first.size <= first.bbox.y0 and first.bbox.cy <= cap.bbox.y1):
                continue
            if best_y is None or first.bbox.y0 < best_y:
                best, best_y = li, first.bbox.y0
        if best is not None:
            used.add(best)
            consumed.add(ci)
            chains[best] = [cap] + chains[best]
    return [c for i, c in enumerate(chains) if i not in consumed]


def _needs_space(left: _Run, right: _Run) -> bool:
    if not left.text or not right.text:
        return False
    if left.text[-1].isspace() or right.text[0].isspace():
        return False
    gap = right.x0 - left.x1
    return gap > _SPACE_GAP_EM * min(left.size, right.size)


def _is_drop_cap_chain(chain: list[_Frag]) -> bool:
    return (len(chain) > 1 and _is_cap_text(chain[0].text)
            and chain[0].size >= _DROP_CAP_RATIO * chain[1].size)


def _line_from_chain(chain: list[_Frag], page_index: int) -> Optional[Line]:
    drop_cap = _is_drop_cap_chain(chain)
    runs: list[_Run] = []
    for k, frag in enumerate(chain):
        for m, r in enumerate(frag.runs):
            after_cap = drop_cap and k == 1 and m == 0   # "O" + "nce": never a space
            if runs and not after_cap and _needs_space(runs[-1], r):
                runs[-1].text += " "
            runs.append(_Run(**{f: getattr(r, f) for f in r.__dataclass_fields__}))
    spans = tuple(Span(text=r.text, bbox=BBox(r.x0, r.y0, r.x1, r.y1), size=round(r.size, 2), font=r.font,
                       bold=r.bold, italic=r.italic, color=r.color) for r in runs if r.text)
    if not spans or not "".join(s.text for s in spans).strip():
        return None
    if drop_cap and len(spans) > 1:
        # Keep the text line's vertical extent; the cap's own span keeps its tall bbox.
        rest = BBox.union_all([s.bbox for s in spans[1:]])
        bbox = BBox(min(spans[0].bbox.x0, rest.x0), rest.y0, rest.x1, rest.y1)
    else:
        bbox = BBox.union_all([s.bbox for s in spans])
    return Line(spans=spans, bbox=bbox, page_index=page_index)


def _build_lines(frags: list[_Frag], page_index: int, ocr: bool = False) -> list[Line]:
    frags = _dedupe(frags)
    chains = _attach_drop_caps(_chain_fragments(frags, ocr))
    chains.sort(key=lambda ch: min(f.order for f in ch))
    lines = [_line_from_chain(ch, page_index) for ch in chains]
    return [ln for ln in lines if ln is not None]


# --------------------------------------------------------------------------- text sources

def _lines_from_text_layer(page: fitz.Page) -> list[Line]:
    """Visual lines from the PDF's own text layer."""
    raw = page.get_text("rawdict", flags=_TEXT_FLAGS)
    return _build_lines(_frags_from_rawdict(raw), page.number)


# A text source returns the page's lines, or an empty list when it has none.
TextSource = Callable[[fitz.Page], "list[Line]"]


def _is_garbage_char(c: str) -> bool:
    """U+FFFD, private-use or control character: what a font without a usable
    ToUnicode map typically yields instead of real text."""
    cp = ord(c)
    return c == "�" or 0xE000 <= cp <= 0xF8FF or unicodedata.category(c) == "Cc"


def _text_layer_unusable(lines: list[Line]) -> bool:
    """True when at least ``_UNUSABLE_CHAR_SHARE`` of the visible characters are garbage."""
    chars = [c for ln in lines for c in ln.text if not c.isspace()]
    if not chars:
        return True
    return sum(1 for c in chars if _is_garbage_char(c)) / len(chars) >= _UNUSABLE_CHAR_SHARE


def _text_source_for_page(page: fitz.Page, ocr: "Optional[_OcrRun]" = None) -> tuple[list[Line], str]:
    """The single place that decides where a page's text comes from.

    1. A usable text layer always wins: such a page is never OCR'd.
    2. Otherwise (no text layer, or one made of garbage characters) and when
       ``ocr`` is given, a page that shows something (scan, vector-outlined text)
       is read with OCR; if OCR finds text the page becomes ``"ocr"``.
    3. Otherwise the text layer is kept as it is (``"pdf"``), or the page has no
       text at all (``"none"``).
    """
    lines = _lines_from_text_layer(page)
    if lines and not _text_layer_unusable(lines):
        return lines, "pdf"
    if ocr is not None and (lines or _has_visible_content(page)):
        ocr_lines = ocr.read(page)
        if ocr_lines:
            return ocr_lines, "ocr"
    return (lines, "pdf") if lines else ([], "none")


# --------------------------------------------------------------------------- OCR
#
# OCR runs through PyMuPDF's built-in Tesseract (``Page.get_textpage_ocr``), which
# needs Tesseract's language data ("tessdata") on the machine, found by PyMuPDF's
# ``get_tessdata()``: ``TESSDATA_PREFIX`` if set, else the folder reported by an
# installed ``tesseract`` binary. Nothing is written to disk.
#
# Configuration (environment, read once per extract_document() call; invalid values
# fall back to the defaults):
#
#   CODEX_OCR              "auto" (default): OCR pages without a usable text layer
#                          when Tesseract is available; otherwise keep the page
#                          textless and warn (``ocr_unavailable``).
#                          "off" (also 0/false/no/none): never OCR.
#   CODEX_OCR_LANG         Tesseract languages joined by "+" (default "eng+spa").
#                          Languages whose data is missing are dropped (warning
#                          ``ocr_language_missing``); none left -> ``ocr_unavailable``.
#   CODEX_OCR_DPI          raster resolution (default 300, clamped to 72-600). Pages
#                          that would exceed ``_OCR_MAX_PIXELS`` are OCR'd at a lower DPI.
#   CODEX_OCR_MAX_PAGES    OCR at most this many pages per document (default 300).
#   CODEX_OCR_MAX_SECONDS  stop starting new OCR pages once this much time has been
#                          spent on OCR in this document (default 600). PyMuPDF has no
#                          per-page timeout: one page can't be interrupted, but its
#                          cost is bounded by the pixel cap. Only this budget makes the
#                          output depend on machine speed (pages skipped -> ``ocr_skipped``).
#   TESSDATA_PREFIX        where Tesseract's language data lives (PyMuPDF convention).
#
# What OCR'd text looks like: font "", bold/italic False, color None (OCR can't know
# them); sizes and boxes are re-measured on the page raster (see "OCR geometry" below),
# sanity-checked against the line height and rounded to 0.5 pt; near-equal sizes are
# merged into document-wide size classes. Lines without a single letter or digit
# (speckles, rules read as "|" or "~") are dropped.
#
# Scan images: once OCR has produced text for a page, the scan itself must not also be
# shown. On an OCR'd page an image is dropped when it covers >= _BACKGROUND_AREA_SHARE
# (85%) of the page (the background rule used for every page with text), or when it
# covers >= _OCR_SCAN_MIN_SHARE (30%) of the page and contains the centres of at least
# _OCR_SCAN_LINE_SHARE (50%) of the OCR'd lines (a scan placed with margins). Smaller
# images, and images away from the text, are kept.

_OCR_MODES = ("auto", "off")
_OCR_OFF_ALIASES = frozenset(("off", "0", "false", "no", "none", "disabled"))
_OCR_DEFAULT_LANG = "eng+spa"
_OCR_DEFAULT_DPI = 300
_OCR_MIN_DPI, _OCR_MAX_DPI = 72, 600
_OCR_DEFAULT_MAX_PAGES = 300
_OCR_DEFAULT_MAX_SECONDS = 600.0
_OCR_MAX_PIXELS = 25_000_000      # ~A3 at 300 dpi; bounds memory and time per page
_OCR_SCAN_MIN_SHARE = 0.30
_OCR_SCAN_LINE_SHARE = 0.50
_OCR_LOW_CONF_MIN_WORDS = 20      # judge confidence only on pages with this many words
_OCR_LOW_CONF_RATIO = 0.60        # fewer plausible words than this -> ocr_low_confidence
_UNUSABLE_CHAR_SHARE = 0.50       # text layer with this share of garbage characters
_LANG_RE = re.compile(r"^[A-Za-z0-9_]{1,32}(\+[A-Za-z0-9_]{1,32}){0,7}$")


@dataclass(frozen=True)
class OcrSettings:
    mode: str = "auto"
    languages: str = _OCR_DEFAULT_LANG
    dpi: int = _OCR_DEFAULT_DPI
    max_pages: int = _OCR_DEFAULT_MAX_PAGES
    max_seconds: float = _OCR_DEFAULT_MAX_SECONDS


def _env_number(env: dict, name: str, default: float, lo: float, hi: float, cast=int):
    try:
        value = cast(str(env.get(name, "")).strip())
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, value))


def ocr_settings_from_env(env: Optional[dict] = None) -> OcrSettings:
    """OCR settings from the environment (see the table above); never raises."""
    env = os.environ if env is None else env
    raw_mode = str(env.get("CODEX_OCR", "") or "").strip().lower()
    mode = "off" if raw_mode in _OCR_OFF_ALIASES else "auto"
    lang = str(env.get("CODEX_OCR_LANG", "") or "").strip()
    if not _LANG_RE.match(lang):
        lang = _OCR_DEFAULT_LANG
    return OcrSettings(
        mode=mode,
        languages=lang,
        dpi=_env_number(env, "CODEX_OCR_DPI", _OCR_DEFAULT_DPI, _OCR_MIN_DPI, _OCR_MAX_DPI),
        max_pages=_env_number(env, "CODEX_OCR_MAX_PAGES", _OCR_DEFAULT_MAX_PAGES, 0, 10_000),
        max_seconds=_env_number(env, "CODEX_OCR_MAX_SECONDS", _OCR_DEFAULT_MAX_SECONDS, 0.0, 86_400.0,
                                cast=float),
    )


@dataclass(frozen=True)
class _OcrEngine:
    tessdata: str
    language: str                    # languages actually used, e.g. "eng+spa"
    missing: tuple[str, ...] = ()    # requested languages without data


def _find_ocr_engine(settings: OcrSettings) -> tuple[Optional[_OcrEngine], str]:
    """Locate Tesseract's language data. Returns (engine, "") or (None, reason)."""
    try:
        tessdata = fitz.get_tessdata()
    except Exception:
        return None, "Tesseract OCR is not installed (no language data found)"
    if not tessdata or not os.path.isdir(tessdata):
        return None, "Tesseract language data folder not found"
    wanted = settings.languages.split("+")
    have = [lang for lang in wanted if os.path.isfile(os.path.join(tessdata, f"{lang}.traineddata"))]
    if not have:
        return None, f"no data for the OCR language(s) {settings.languages}"
    return _OcrEngine(tessdata=tessdata, language="+".join(have),
                      missing=tuple(lang for lang in wanted if lang not in have)), ""


def _ocr_dpi(page: fitz.Page, dpi: int) -> int:
    """``dpi``, lowered so the rendered page stays under ``_OCR_MAX_PIXELS``."""
    area_in2 = max(page.rect.width, 1.0) * max(page.rect.height, 1.0) / (72.0 * 72.0)
    cap = int((_OCR_MAX_PIXELS / area_in2) ** 0.5)
    return max(1, min(dpi, cap))


def _ocr_textpage_raw(page: fitz.Page, engine: _OcrEngine, dpi: int) -> dict:
    """Rasterize the whole page and OCR it; PyMuPDF "rawdict" in page coordinates."""
    tp = page.get_textpage_ocr(flags=_TEXT_FLAGS, language=engine.language,
                               dpi=_ocr_dpi(page, dpi), full=True, tessdata=engine.tessdata)
    return page.get_text("rawdict", textpage=tp, flags=_TEXT_FLAGS)


def _sane_ocr_size(size: float, height: float) -> float:
    """OCR font size: trust it when it agrees with the glyph box height, else use the height."""
    if height > 0 and not (0.3 * height <= size <= 3.0 * height):
        size = height
    size = min(500.0, max(1.0, size))
    return round(size * 2) / 2


def _plain_span(s: Span) -> Span:
    return Span(text=s.text, bbox=s.bbox, size=s.size, font="", bold=False, italic=False, color=None)


# --------------------------------------------------------------------------- OCR geometry
#
# What Tesseract (through MuPDF) reports is good text but rough geometry: every word box
# is as tall as its whole text line (tilted lines of a skewed scan get tall boxes; a box
# sometimes spans two lines), the font size of a word is fitted to its width (a short word
# like "it" or "A" can be off by 30%), and characters are spread evenly over the word box.
# Tesseract also reads two words as one ("250g" for "250 g") when the printed space is
# narrow, cuts a justified line into pieces at its widest spaces, reads across a narrow
# column gutter as if it were a word space, and reads dust as "o", "e" or a dash.
#
# ``_refine_ocr_raw`` therefore re-measures every word on a binary render of the page
# (same DPI as the OCR) before the line builder runs:
#
# * Ink extent: the word's inked rows and columns. Rows: the run of inked rows that holds
#   the line's text band (``_text_band_centre``: the height where most of the line's words
#   have ink), so another line's ascenders/descenders in a tall box are ignored. Dust
#   specks at the word's edges and inside it are ignored.
# * Rows and gutters: Tesseract lines on the same baseline are joined (pieces of different
#   Tesseract lines get a space only when they are a word space apart), then split at
#   column gutters: a gap wider than ``_OCR_LINE_SPLIT_EM``, or one of at least
#   ``_OCR_GUTTER_MIN_EM`` with a blank page strip above and below it.
# * Font size from ink height, by the glyphs the word contains (capitals/digits ~0.69 em,
#   ascenders ~0.71 em, descenders 0.21 em below the baseline; x-height and the height of
#   "t" are calibrated on the document itself, ``_calibrate_face``), corrected for the
#   page's skew. A line's size is the weighted median over its words (reliable glyph
#   classes weigh more), and every word of the line gets it: OCR can't tell sizes apart
#   within a line.
# * Baseline per word (bottom of the ink, raised by the descender depth when the word has
#   descenders) and a uniform box: baseline - 0.80 em .. baseline + 0.22 em, so that
#   vertical white space between lines means the same on every OCR'd page.
# * Missing word spaces: a blank column run inside a word at least
#   max(0.12 em, 0.6 x the line's median word gap, 1.6 x the line's 75th-percentile
#   letter gap) wide is a word space Tesseract missed (0.3 em between two digits). The
#   space goes after the glyph left of the gap (when the word's ink falls into one piece
#   per character; otherwise the gap position is mapped through Helvetica widths, a
#   digit/letter boundary next to it preferred), never next to punctuation that doesn't
#   take a space there.
# * A line without letters or digits (typically a bullet that Tesseract put in a line
#   of its own) takes the size and baseline of the text line on the same row. A
#   non-alphanumeric "word" without ink, or with only a speck of it, is dust.
#
# Anything that can't be measured (render failure, rotated page, no ink in the box)
# keeps Tesseract's geometry. After the line builder, lines that are mostly inside a
# longer line (double readings) and tiny 1-3 character lines (dust) are dropped, and
# ``_snap_ocr_sizes`` merges near-equal OCR line sizes across the document.

_INK_LEVEL = 150                # grey level below which a pixel counts as ink
_NONZERO_LUT = [0] + [255] * 255
_EM_CAP = 0.69                  # glyph tops above the baseline, in em (typical book faces)
_EM_ASC = 0.71
_EM_TALL_TOP = 0.73
_EM_DOT = 0.69                  # top of the dot of i / j
_OCR_FACE_MIN_SAMPLES = 8       # words needed to calibrate x-height / "t" height on a page
_EM_DESC = 0.21                 # descender depth below the baseline
_EM_BOX_TOP, _EM_BOX_BOTTOM = 0.80, 0.22
_OCR_MIN_SPACE_EM = 0.12
_OCR_DIGIT_SPACE_EM = 0.30
_OCR_SPACE_OF_WORD_GAP = 0.6
_OCR_SPACE_OF_LETTER_GAP = 1.6
_OCR_LINE_SPLIT_EM = 1.5       # a gap this wide inside a Tesseract line is a gutter, not a space
_OCR_GUTTER_MIN_EM = 0.8        # a narrower gap is a gutter when the page is blank above and
_OCR_GUTTER_REACH_EM = 3.0      # below it, this far (em) from the line
_OCR_BLANK_INK_SHARE = 0.01     # "blank": at most this share of inked pixels (dust)
_OCR_OVERLAP_SHARE = 0.7       # a line this much inside a longer one is a double reading
_OCR_DUST_EM = 0.06            # a non-alphanumeric "word" with less ink than this (em) both ways is dust
_OCR_DUST_MAX_CHARS = 3         # a line this short ...
_OCR_DUST_SIZE_RATIO = 0.5      # ... and smaller than this x the page's typical size is dust
_TALL_SYMBOLS = frozenset("()[]{}|/\\")
_NO_SPACE_BEFORE = frozenset(".,;:!?)]}%»”’'\"-–/")
_NO_SPACE_AFTER = frozenset("([{«“‘¿¡$€£'’-–/")
_HELV: Optional[fitz.Font] = None
_HELV_WIDTHS: dict[str, float] = {}


def _helv_width(c: str) -> float:
    global _HELV
    w = _HELV_WIDTHS.get(c)
    if w is None:
        try:
            if _HELV is None:
                _HELV = fitz.Font("helv")
            w = _HELV.text_length(c, fontsize=1.0) or 0.5
        except Exception:
            w = 0.5
        _HELV_WIDTHS[c] = w = max(0.2, w)
    return w


@dataclass(frozen=True)
class _Face:
    """Glyph heights in em that vary most between typefaces (x-height, height of "t");
    calibrated per page by ``_calibrate_face``."""
    x: float = 0.48
    t: float = 0.60


def _glyph_extent(c: str, face: _Face = _Face()) -> Optional[tuple[float, float]]:
    """(top, bottom) of a character's ink relative to the baseline, in em, for a typical
    book face; None for characters that say nothing reliable (accents, symbols)."""
    if c in _TALL_SYMBOLS:
        return _EM_TALL_TOP, -_EM_DESC
    if c in ",;":
        return None
    if not c.isalnum():
        return None
    if c.isdigit() or c.isupper():
        return _EM_CAP, 0.0
    if not c.isascii():
        return None                  # accented letters: the accent may or may not join the ink
    if c in "bdfhkl":
        return _EM_ASC, 0.0
    if c == "t":
        return face.t, 0.0
    if c in "gpqy":
        return face.x, -_EM_DESC
    if c.isalpha():
        return face.x, 0.0           # i/j: see _word_metrics
    return None


def _word_metrics(word: str, face: _Face = _Face()) -> Optional[tuple[float, float, float]]:
    """(ink height in em, descender depth in em, reliability weight) of a word, or None."""
    ext = [e for e in (_glyph_extent(c, face) for c in word) if e is not None]
    if not ext or any(not c.isascii() and c.isalpha() for c in word) or any(c in ",;" for c in word):
        if not ext:
            return None
        weight_scale = 0.2       # accent or comma: the measured ink may reach past the letters
    else:
        weight_scale = 1.0
    top = max(t for t, _ in ext)
    if any(c in "ij" for c in word) and top >= face.t:
        # The dot of i/j is detached, but taller letters in the word bridge the rows
        # between dot and stem, so the measured ink reaches the top of the dot ("t" may
        # or may not reach the dot: such a word is a poor witness).
        if top < _EM_DOT:
            weight_scale *= 0.2
        top = max(top, _EM_DOT)
    bottom = min(b for _, b in ext)
    if "j" in word:
        bottom = min(bottom, -_EM_DESC)
    em = top - bottom
    weight = (3.0 if top >= _EM_ASC - 0.05 and bottom < 0 else 2.0 if top >= _EM_CAP - 0.05
              else 1.0 if bottom < 0 else 0.3)
    return em, -bottom, weight * weight_scale * len(ext)


def _runs(flags: list[bool], value: bool = True) -> list[tuple[int, int]]:
    """[start, end) runs of ``value`` in ``flags``."""
    out: list[tuple[int, int]] = []
    start = None
    for i, f in enumerate(flags):
        if f == value and start is None:
            start = i
        elif f != value and start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(flags)))
    return out


def _weighted_median(pairs: list[tuple[float, float]]) -> float:
    pairs = sorted(pairs)
    total = sum(w for _, w in pairs)
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= total / 2:
            return v
    return pairs[-1][0]


@dataclass
class _WordInk:
    left: float
    right: float
    top: float
    bottom: float
    gaps: list[tuple[float, float]]    # blank column runs between left and right (page x)


class _OcrRaster:
    """Binary ink image of a page (ink = 255) in page coordinates scaled by (sx, sy)."""

    def __init__(self, ink: Image.Image, sx: float, sy: float):
        self.ink, self.sx, self.sy = ink, sx, sy

    @classmethod
    def of(cls, page: fitz.Page, dpi: int) -> "Optional[_OcrRaster]":
        try:
            if page.rotation % 360:
                return None
            pix = page.get_pixmap(dpi=_ocr_dpi(page, dpi), colorspace=fitz.csGRAY, alpha=False)
            img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
            ink = img.point([255 if v < _INK_LEVEL else 0 for v in range(256)])
            return cls(ink, pix.width / page.rect.width, pix.height / page.rect.height)
        except Exception:   # render failure: keep Tesseract's geometry
            return None

    def blank(self, x0: float, y0: float, x1: float, y1: float) -> bool:
        """(Almost) no ink in the page rectangle, clipped to the page: dust specks allowed,
        a stroke of a letter is not."""
        W, H = self.ink.size
        px0, px1 = max(0, int(x0 * self.sx)), min(W, int(math.ceil(x1 * self.sx)))
        py0, py1 = max(0, int(y0 * self.sy)), min(H, int(math.ceil(y1 * self.sy)))
        if px1 <= px0 or py1 <= py0:
            return False
        inked = self.ink.crop((px0, py0, px1, py1)).histogram()[255]
        return inked <= _OCR_BLANK_INK_SHARE * (px1 - px0) * (py1 - py0)

    @staticmethod
    def _profile(img: Image.Image, rows: bool) -> list[bool]:
        """Rows (or columns) of ``img`` that contain at least one ink pixel."""
        while (img.width if rows else img.height) > 1:
            n = img.width if rows else img.height
            k = min(8, n)
            img = img.reduce((k, 1) if rows else (1, k)).point(_NONZERO_LUT)
        return [b > 0 for b in img.tobytes()]

    def _crop(self, x0: float, y0: float, x1: float, y1: float):
        W, H = self.ink.size
        px0, px1 = max(0, int(x0 * self.sx) - 1), min(W, int(math.ceil(x1 * self.sx)) + 1)
        py0, py1 = max(0, int(y0 * self.sy)), min(H, int(math.ceil(y1 * self.sy)))
        if px1 - px0 < 2 or py1 - py0 < 2:
            return None
        crop = self.ink.crop((px0, py0, px1, py1))
        runs = _runs(self._profile(crop, rows=True))
        merged: list[list[int]] = []
        for a, b in runs:
            if merged and a - merged[-1][1] <= 1:      # single blank row: anti-aliasing, not a gap
                merged[-1][1] = b
            else:
                merged.append([a, b])
        return px0, py0, crop, merged

    def row_runs(self, x0: float, y0: float, x1: float, y1: float) -> list[tuple[float, float]]:
        """Vertical runs of inked rows in the box, as (top, bottom) page coordinates."""
        c = self._crop(x0, y0, x1, y1)
        if c is None:
            return []
        _, py0, _, merged = c
        return [((py0 + a) / self.sy, (py0 + b) / self.sy) for a, b in merged]

    def word(self, x0: float, y0: float, x1: float, y1: float,
             centre: Optional[float] = None) -> Optional[_WordInk]:
        """Ink of the word in the box: the run of inked rows nearest ``centre`` (the line's
        text band) or, without it, the tallest run; then its columns."""
        c = self._crop(x0, y0, x1, y1)
        if c is None or not c[3]:
            return None
        px0, py0, crop, merged = c
        if centre is None:
            r0, r1 = max(merged, key=lambda r: (r[1] - r[0], -abs((r[0] + r[1]) / 2 - crop.height / 2)))
        else:
            cy = centre * self.sy - py0
            r0, r1 = min(merged, key=lambda r: (0 if r[0] <= cy <= r[1] else min(abs(r[0] - cy), abs(r[1] - cy)),
                                                -(r[1] - r[0])))
        band = crop.crop((0, r0, crop.width, r1))
        segs = _runs(self._profile(band, rows=False))
        if not segs:
            return None

        def speck(seg: tuple[int, int]) -> bool:
            """A dust speck at the word's edge: an ink segment much shorter than the text."""
            rows_ = [i for i, v in enumerate(self._profile(band.crop((seg[0], 0, seg[1], band.height)), rows=True)) if v]
            return not rows_ or rows_[-1] + 1 - rows_[0] < 0.3 * band.height
        while len(segs) > 1 and speck(segs[0]):
            segs.pop(0)
        while len(segs) > 1 and speck(segs[-1]):
            segs.pop()

        def dust(seg: tuple[int, int]) -> bool:
            """A dust dot inside the word: tiny in both directions (it would split a gap)."""
            if seg[1] - seg[0] > 0.12 * band.height:
                return False
            rows_ = [i for i, v in enumerate(self._profile(band.crop((seg[0], 0, seg[1], band.height)), rows=True)) if v]
            return not rows_ or rows_[-1] + 1 - rows_[0] < 0.15 * band.height
        segs = [segs[0]] + [g for g in segs[1:-1] if not dust(g)] + ([segs[-1]] if len(segs) > 1 else [])
        c0, c1 = segs[0][0], segs[-1][1]
        gaps = [((px0 + a[1]) / self.sx, (px0 + b[0]) / self.sx) for a, b in zip(segs, segs[1:])]
        if c0 > 0 or c1 < band.width:   # rows of the trimmed ink only
            rows_ = [i for i, v in enumerate(self._profile(band.crop((c0, 0, c1, band.height)), rows=True)) if v]
            if rows_:
                r0, r1 = r0 + rows_[0], r0 + rows_[-1] + 1
        return _WordInk(left=(px0 + c0) / self.sx, right=(px0 + c1) / self.sx,
                        top=(py0 + r0) / self.sy, bottom=(py0 + r1) / self.sy, gaps=gaps)


@dataclass
class _OcrWord:
    chars: list[dict]
    x0: float
    x1: float
    ink: Optional[_WordInk] = None
    src: int = 0                       # Tesseract line it came from

    @property
    def text(self) -> str:
        return "".join(ch.get("c", "") for ch in self.chars)


def _split_at(word: _OcrWord, gap_index: int) -> Optional[int]:
    """Character index where a space belongs for the word's blank gap ``gap_index``.

    When the word's ink falls into exactly one piece per character, the gap sits after
    character ``gap_index``. Otherwise the gap position is mapped through Helvetica
    widths, a stand-in for the unknown font.
    """
    text = word.text
    if len(text) < 2 or word.ink is None:
        return None
    gaps = word.ink.gaps
    exact = len(gaps) + 1 == len(text)
    if exact:
        k = gap_index + 1
    else:
        gx = (gaps[gap_index][0] + gaps[gap_index][1]) / 2
        left, right = word.ink.left, word.ink.right
        widths = [_helv_width(c) for c in text]
        total = sum(widths)
        acc, best = 0.0, None
        for k in range(1, len(text)):
            acc += widths[k - 1]
            d = abs(left + (right - left) * acc / total - gx)
            if best is None or d < best[0]:
                best = (d, k)
        k = best[1]

    def kind(c: str) -> str:
        return "d" if c.isdigit() else ("l" if c.isalpha() else "o")

    def boundary(i: int) -> bool:
        return 1 <= i < len(text) and kind(text[i - 1]) != kind(text[i]) and "o" not in (kind(text[i - 1]), kind(text[i]))
    if not exact and not boundary(k):
        for k2 in (k - 1, k + 1):
            if boundary(k2):
                k = k2
                break
    if text[k] in _NO_SPACE_BEFORE or text[k - 1] in _NO_SPACE_AFTER:
        return None
    return k


def _line_words(chars: list[dict]) -> list[_OcrWord]:
    words: list[_OcrWord] = []
    cur: list[dict] = []
    for ch in chars:
        if ch.get("c", "").isspace():
            if cur:
                words.append(cur)
                cur = []
        else:
            cur.append(ch)
    if cur:
        words.append(cur)
    return [_OcrWord(chars=w, x0=min(c["bbox"][0] for c in w), x1=max(c["bbox"][2] for c in w)) for w in words]


def _space_threshold(words: list[_OcrWord], size: float) -> float:
    """Narrowest blank gap that is a word space on this line (see the notes above)."""
    measured = [w for w in words if w.ink is not None]
    word_gaps = [b.ink.left - a.ink.right for a, b in zip(measured, measured[1:]) if b.ink.left > a.ink.right]
    letter_gaps = sorted(g1 - g0 for w in measured for g0, g1 in w.ink.gaps)
    thr = _OCR_MIN_SPACE_EM * size
    if word_gaps:
        thr = max(thr, _OCR_SPACE_OF_WORD_GAP * median(word_gaps))
    else:
        thr = max(thr, 0.25 * size)
    if letter_gaps:
        thr = max(thr, _OCR_SPACE_OF_LETTER_GAP * letter_gaps[int(0.75 * (len(letter_gaps) - 1))])
    return thr


def _split_words(words: list[_OcrWord], size: float, thr: float) -> list[_OcrWord]:
    """Split words at blank gaps of at least ``thr``: word spaces Tesseract missed."""
    out: list[_OcrWord] = []
    for w in words:
        if w.ink is None or not w.ink.gaps:
            out.append(w)
            continue
        cuts: list[tuple[int, float, float]] = []
        for gi, (g0, g1) in enumerate(w.ink.gaps):
            if g1 - g0 < thr:
                continue
            k = _split_at(w, gi)
            if k is None:
                continue
            text = w.text
            if text[k - 1].isdigit() and text[k].isdigit() and g1 - g0 < _OCR_DIGIT_SPACE_EM * size:
                continue
            if not cuts or k > cuts[-1][0]:
                cuts.append((k, g0, g1))
        if not cuts:
            out.append(w)
            continue
        start, x_start = 0, w.ink.left
        for k, g0, g1 in cuts + [(len(w.chars), w.ink.right, w.ink.right)]:
            piece = w.chars[start:k]
            ink = _WordInk(left=x_start, right=g0, top=w.ink.top, bottom=w.ink.bottom, gaps=[])
            out.append(_OcrWord(chars=piece, x0=x_start, x1=g0, ink=ink, src=w.src))
            start, x_start = k, g1
    return out


def _ink_height(w: _OcrWord, skew: float = 0.0) -> float:
    """Ink height of a measured word; ``skew`` (|slope| of the page's text lines): the
    tilt adds width x skew to the height."""
    assert w.ink is not None
    h = w.ink.bottom - w.ink.top
    return max(0.6 * h, h - (w.ink.right - w.ink.left) * skew)


def _word_size(w: _OcrWord, skew: float = 0.0, face: _Face = _Face()) -> Optional[tuple[float, float]]:
    """(size estimate, weight) of a measured word, from its ink height and glyphs."""
    m = _word_metrics(w.text, face)
    if w.ink is None or m is None:
        return None
    h = _ink_height(w, skew)
    if h <= 0:
        return None
    return h / m[0], m[2]


def _calibrate_face(lines: list[list[_OcrWord]], skew: float, pool: Optional[dict] = None) -> _Face:
    """x-height and "t" height of the page's typeface, measured against the size given by
    capitals and ascenders on lines that have at least two such words. ``pool`` collects
    the samples of earlier pages of the document: a page with too few samples of its own
    uses them."""
    xs: list[float] = []
    ts: list[float] = []
    for words in lines:
        ref = []
        for w in words:
            m = _word_metrics(w.text)
            if w.ink is None or m is None or m[0] - m[1] < _EM_CAP - 0.05 or m[2] < 1.0:
                continue
            ref.append((_ink_height(w, skew) / m[0], m[2]))
        if len(ref) < 2:
            continue
        size = _weighted_median(ref)
        for w in words:
            if w.ink is None or not w.text.isalpha() or not w.text.isascii() or any(c in "ij" for c in w.text):
                continue
            ext = [_glyph_extent(c) for c in w.text]
            if any(e is None or e[1] < 0 for e in ext):
                continue
            top = max(e[0] for e in ext)
            if top == _Face.x:
                xs.append(_ink_height(w, skew) / size)
            elif top == _Face.t:
                ts.append(_ink_height(w, skew) / size)
    if pool is not None:
        pool.setdefault("x", []).extend(xs)
        pool.setdefault("t", []).extend(ts)
        if len(xs) < _OCR_FACE_MIN_SAMPLES:
            xs = pool["x"]
        if len(ts) < _OCR_FACE_MIN_SAMPLES:
            ts = pool["t"]
    x = median(xs) if len(xs) >= _OCR_FACE_MIN_SAMPLES else _Face.x
    t = median(ts) if len(ts) >= _OCR_FACE_MIN_SAMPLES else _Face.t
    return _Face(x=min(0.58, max(0.40, x)), t=min(0.68, max(0.52, t)))


def _word_baseline(w: _OcrWord, size: float, face: _Face = _Face()) -> Optional[float]:
    m = _word_metrics(w.text, face)
    if w.ink is None or m is None:
        return None
    return w.ink.bottom - m[1] * size


def _rebuild_line(rline: dict, words: list[_OcrWord], size: float, baseline: float,
                  space: Optional[float] = None) -> dict:
    """A rawdict line with one span per word and one per word space, uniform geometry
    (word spans keep the word's ink box, so later stages can measure gaps between words)."""
    y0, y1 = baseline - _EM_BOX_TOP * size, baseline + _EM_BOX_BOTTOM * size
    spans: list[dict] = []
    prev_x1: Optional[float] = None
    prev_src: Optional[int] = None
    for w in words:
        wb = _word_baseline(w, size)
        if wb is None or abs(wb - baseline) > 0.35 * size:
            wb = baseline
        wy0, wy1 = wb - _EM_BOX_TOP * size, wb + _EM_BOX_BOTTOM * size
        left = w.ink.left if w.ink else w.x0
        right = w.ink.right if w.ink else w.x1
        chars: list[dict] = []
        # Tesseract's words are separate words; pieces of different Tesseract lines
        # joined on one row get a space only when they are a word space (``space``) apart.
        if prev_x1 is not None and (w.src == prev_src or left - prev_x1 >= (space or _SPACE_GAP_EM * size)):
            spans.append({"size": size, "flags": 0, "char_flags": 0, "font": "", "color": None,
                          "bbox": (prev_x1, wy0, left, wy1), "origin": (prev_x1, wb),
                          "chars": [{"c": " ", "bbox": (prev_x1, wy0, left, wy1), "origin": (prev_x1, wb)}]})
        text = w.text
        widths = [_helv_width(c) for c in text]
        total = sum(widths) or 1.0
        x = left
        for c, cw in zip(text, widths):
            nx = x + (right - left) * cw / total
            chars.append({"c": c, "bbox": (x, wy0, nx, wy1), "origin": (x, wb)})
            x = nx
        x0 = chars[0]["bbox"][0]
        spans.append({"size": size, "flags": 0, "char_flags": 0, "font": "", "color": None,
                      "bbox": (x0, wy0, right, wy1), "origin": (x0, wb), "chars": chars})
        prev_x1, prev_src = right, w.src
    xs = [sp["bbox"][0] for sp in spans] + [sp["bbox"][2] for sp in spans]
    return {**rline, "spans": spans,
            "bbox": (min(xs), min(y0, *(sp["bbox"][1] for sp in spans)), max(xs),
                     max(y1, *(sp["bbox"][3] for sp in spans)))}


def _split_line_groups(words: list[_OcrWord], raster: "_OcrRaster", y0: float, y1: float) -> list[list[_OcrWord]]:
    """Split a Tesseract line at column gutters: Tesseract often reads across a narrow
    gutter as one line, and the two sides may differ in size (a heading in the right
    column). A gap is a gutter when it is wider than ``_OCR_LINE_SPLIT_EM`` (em of the
    line's preliminary size), or at least ``_OCR_GUTTER_MIN_EM`` wide with no ink in the
    middle of the gap from ``_OCR_GUTTER_REACH_EM`` above the line to as far below it
    (a word space has the neighbouring lines' text above and below it)."""
    est = [e for e in (_word_size(w) for w in words) if e is not None]
    if len(words) < 2 or not est:
        return [words]
    size = _weighted_median(est)
    groups = [[words[0]]]
    for a, b in zip(words, words[1:]):
        ax1 = a.ink.right if a.ink else a.x1
        bx0 = b.ink.left if b.ink else b.x0
        gap = bx0 - ax1
        split = gap > _OCR_LINE_SPLIT_EM * size
        if not split and gap >= _OCR_GUTTER_MIN_EM * size:
            mid, half = (ax1 + bx0) / 2, max(0.2 * gap, 0.5 / raster.sx)
            reach = _OCR_GUTTER_REACH_EM * size
            split = raster.blank(mid - half, y0 - reach, mid + half, y1 + reach)
        if split:
            groups.append([])
        groups[-1].append(b)
    return groups


def _line_slope(words: list[_OcrWord]) -> Optional[float]:
    """Least-squares slope of the ink bottoms of a line's descender-free words (skew)."""
    pts = []
    for w in words:
        m = _word_metrics(w.text)
        if w.ink is not None and m is not None and m[1] == 0:
            pts.append(((w.ink.left + w.ink.right) / 2, w.ink.bottom))
    if len(pts) < 4 or pts[-1][0] - pts[0][0] <= 0:
        return None
    mx = sum(x for x, _ in pts) / len(pts)
    my = sum(y for _, y in pts) / len(pts)
    var = sum((x - mx) ** 2 for x, _ in pts)
    return sum((x - mx) * (y - my) for x, y in pts) / var if var > 0 else None


def _text_band_centre(raster: _OcrRaster, words: list[_OcrWord], y0: float, y1: float) -> Optional[float]:
    """Vertical centre of a Tesseract line's text. Its box is sometimes much taller than
    the line (two lines read as one, a tilted line): the centre is where the most words
    have ink, by vote over the runs of inked rows of every word."""
    runs = [(i, t, b) for i, w in enumerate(words) for t, b in raster.row_runs(w.x0, y0, w.x1, y1)]
    if not runs:
        return None
    best, best_key = None, None
    for _, t, b in runs:
        c, h = (t + b) / 2, b - t
        tol = 0.35 * max(h, 1e-6)
        voters = {i for i, t2, b2 in runs if abs((t2 + b2) / 2 - c) <= tol + 0.35 * (b2 - t2)}
        key = (len(voters), h)
        if best_key is None or key > best_key:
            best, best_key = c, key
    return best


def _is_dust(w: _OcrWord, size: float) -> bool:
    """A "word" without letters or digits whose ink is a speck (far smaller than a bullet),
    or that has no ink at all (Tesseract sometimes reads a dash into a blank gutter)."""
    if any(c.isalnum() for c in w.text):
        return False
    if w.ink is None:
        return True
    return (w.ink.right - w.ink.left) < _OCR_DUST_EM * size and (w.ink.bottom - w.ink.top) < _OCR_DUST_EM * size


def _word_box(w: _OcrWord) -> tuple[float, float]:
    return (w.ink.left, w.ink.right) if w.ink else (w.x0, w.x1)


def _dedupe_words(words: list[_OcrWord]) -> list[_OcrWord]:
    """Drop a word whose box lies mostly inside a longer word of the same row: Tesseract
    occasionally reads the same ink twice ("Watering" and "ate")."""
    keep: list[_OcrWord] = []
    for w in words:
        x0, x1 = _word_box(w)
        dup = False
        for o in words:
            if o is w or len(o.text) <= len(w.text):
                continue
            o0, o1 = _word_box(o)
            if x1 > x0 and min(x1, o1) - max(x0, o0) >= _OCR_OVERLAP_SHARE * (x1 - x0):
                dup = True
                break
        if not dup:
            keep.append(w)
    return keep


def _refine_ocr_raw(raw: dict, raster: _OcrRaster, face_pool: Optional[dict] = None) -> dict:
    """Re-measure OCR words on the page raster (see the notes above); returns a new rawdict.

    Tesseract's lines are regrouped first: lines on the same row are joined (Tesseract cuts
    a justified line at its widest spaces, sometimes into separate blocks) and rows are
    split at column gutters (``_split_line_groups``). Horizontal text only; anything else
    is kept as it was.
    """
    kept_blocks: list[dict] = []
    pieces: list[tuple[float, float, list[_OcrWord]]] = []    # (y0, y1, words) per Tesseract line
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            kept_blocks.append(block)
            continue
        other_lines = []
        for rline in block.get("lines", []):
            dx, dy = rline.get("dir", (1.0, 0.0))
            chars = [ch for sp in rline.get("spans", []) for ch in (sp.get("chars") or [])]
            if not (dx > 0.99 and abs(dy) < 0.01) or not chars:
                other_lines.append(rline)
                continue
            ly0, ly1 = rline["bbox"][1], rline["bbox"][3]
            words = _line_words(chars)
            centre = _text_band_centre(raster, words, ly0, ly1)
            for w in words:
                w.ink = raster.word(w.x0, ly0, w.x1, ly1, centre)
                w.src = len(pieces)
            if words:
                pieces.append((ly0, ly1, words))
        if other_lines:
            kept_blocks.append({**block, "lines": other_lines})
    # Rows: Tesseract lines on the same baseline (measured on the ink; lines without a size
    # estimate, such as a bullet on its own, by their boxes), side by side.
    def row_key(words: list[_OcrWord], y0: float, y1: float) -> tuple[Optional[float], Optional[float]]:
        est = [e for e in (_word_size(w) for w in words) if e is not None]
        if not est:
            return None, None
        size = _weighted_median(est)
        bases = [b for b in (_word_baseline(w, size) for w in words) if b is not None]
        return size, (median(bases) if bases else None)

    rows: list[list] = []                       # [y0, y1, words, size, baseline]
    for y0, y1, words in sorted(pieces, key=lambda p: ((p[0] + p[1]) / 2, p[2][0].x0)):
        size, base = row_key(words, y0, y1)
        x0, x1 = _word_box(words[0])[0], _word_box(words[-1])[1]
        for row in rows:
            if any(min(x1, _word_box(w)[1]) - max(x0, _word_box(w)[0]) > 0 for w in row[2]):
                continue                        # overlapping in x: another line
            if size is not None and row[3] is not None and row[4] is not None and base is not None:
                same = (abs(base - row[4]) <= 0.3 * min(size, row[3]))
            else:
                same = min(y1, row[1]) - max(y0, row[0]) >= 0.8 * min(y1 - y0, row[1] - row[0])
            if same:
                row[0], row[1] = min(y0, row[0]), max(y1, row[1])
                row[2].extend(words)
                if row[3] is None:
                    row[3], row[4] = size, base
                break
        else:
            rows.append([y0, y1, list(words), size, base])
    lines: list[tuple[float, float, list[_OcrWord]]] = []
    for y0, y1, words, _, _ in rows:
        words = _dedupe_words(sorted(words, key=lambda w: (_word_box(w)[0], w.x0)))
        for group in _split_line_groups(words, raster, y0, y1):
            lines.append((y0, y1, group))
    # Skew of the scan: a tilted word's ink is taller by its width x the slope.
    slopes = [sl for sl in (_line_slope(ws) for _, _, ws in lines) if sl is not None]
    skew = abs(median(slopes)) if slopes else 0.0
    if skew > 0.05:
        skew = 0.0           # not a small tilt: don't correct
    face = _calibrate_face([ws for _, _, ws in lines], skew, face_pool)
    measured: list[tuple[float, float, list[_OcrWord], Optional[float], Optional[float], Optional[float]]] = []
    for y0, y1, words in lines:
        if len(words) == 1 and _is_ocr_bullet(words[0].text):
            est = []      # a bullet on its own says nothing about the font size: use its row's
        else:
            est = [e for e in (_word_size(w, skew, face) for w in words) if e is not None]
        size = _weighted_median(est) if est else None
        base = thr = None
        if size is not None:
            thr = _space_threshold(words, size)
            words = _split_words(words, size, thr)
            bases = [b for b in (_word_baseline(w, size) for w in words) if b is not None]
            base = median(bases) if bases else None
        measured.append((y0, y1, words, size, base, thr))
    # Lines without letters (bullets read on their own) take the size of their row.
    known = [(y0, y1, size, base) for y0, y1, _, size, base, _ in measured if size is not None and base is not None]
    new_lines: list[dict] = []
    for y0, y1, words, size, base, thr in measured:
        if size is None or base is None:
            cy = (y0 + y1) / 2
            row = [(abs((a + b) / 2 - cy), s, bl) for a, b, s, bl in known if a <= cy <= b]
            if not row:
                continue    # nothing to measure it by: a speck (no letters, no text beside it)
            _, size, base = min(row, key=lambda t: t[0])
        words = [w for w in words if not _is_dust(w, size)]
        if not words:
            continue
        template = {"dir": (1.0, 0.0), "wmode": 0, "bbox": (0.0, y0, 0.0, y1)}
        new_lines.append(_rebuild_line(template, words, size, base, thr))
    out_blocks = [{"type": 0, "bbox": ln["bbox"], "lines": [ln]} for ln in new_lines]
    return {**raw, "blocks": out_blocks + kept_blocks}


def _drop_overlapping(lines: list[Line]) -> list[Line]:
    """OCR only: drop a line that lies mostly (``_OCR_OVERLAP_SHARE`` of its area) inside a
    longer line: Tesseract occasionally reads the same ink twice ("Watering" and "ate")."""
    def area(b: BBox) -> float:
        return max(0.0, b.width) * max(0.0, b.height)
    keep: list[Line] = []
    for ln in lines:
        a = area(ln.bbox)
        dup = False
        for other in lines:
            if other is ln or len(other.text.strip()) <= len(ln.text.strip()) or a <= 0:
                continue
            ix = min(ln.bbox.x1, other.bbox.x1) - max(ln.bbox.x0, other.bbox.x0)
            iy = min(ln.bbox.y1, other.bbox.y1) - max(ln.bbox.y0, other.bbox.y0)
            if ix > 0 and iy > 0 and ix * iy >= _OCR_OVERLAP_SHARE * a:
                dup = True
                break
        if not dup:
            keep.append(ln)
    return keep


# --------------------------------------------------------------------------- missed text
#
# Tesseract's page layout analysis sometimes drops whole regions, typically display type
# (a 22-28 pt title above smaller text): the page OCR returns no word for them at all.
# ``_recover_missed_text`` looks for text-like ink that no OCR line covers and OCRs each
# such region on its own:
#
# * Ink left after blanking every OCR line box (padded by ``_RECOVER_PAD_PX``) is cut into
#   horizontal bands (row runs, gaps up to a quarter of the typical OCR line height
#   bridged), and each band into pieces (column runs, gaps up to the band height bridged).
# * A piece is a candidate when it looks like a line of text: height between
#   ``_RECOVER_MIN_H`` and ``_RECOVER_MAX_H`` x the typical OCR line height, at least
#   ``_RECOVER_MIN_ASPECT`` times as wide as tall, and an ink share between
#   ``_RECOVER_MIN_INK`` and ``_RECOVER_MAX_INK`` (dust and rules are too small or thin,
#   photos too tall or too dense).
# * At most ``_RECOVER_MAX_REGIONS`` candidates (largest first, ``_RECOVER_MAX_AREA`` of
#   the page in total) are rendered at ``_RECOVER_DPI`` with a margin and OCR'd alone;
#   words whose text looks like garbage (``_ocr_low_confidence`` rule) are discarded.
#   The words join the page's OCR output in page coordinates and go through the same
#   measuring and line building as the rest.

_RECOVER_PAD_PX = 3
_RECOVER_REDUCE = 4
_RECOVER_MIN_H = 0.6
_RECOVER_MAX_H = 5.0
_RECOVER_MIN_ASPECT = 1.5
_RECOVER_MIN_INK, _RECOVER_MAX_INK = 0.04, 0.6
_RECOVER_MAX_REGIONS = 6
_RECOVER_MAX_AREA = 0.3
_RECOVER_DPI = 150
_RECOVER_MARGIN = 0.4           # margin around a region, x its height


def _raw_line_boxes(raw: dict) -> list[tuple[float, float, float, float]]:
    return [tuple(ln["bbox"]) for b in raw.get("blocks", []) if b.get("type") == 0
            for ln in b.get("lines", []) if any((ch.get("c") or "").strip()
                                                 for sp in ln.get("spans", []) for ch in (sp.get("chars") or []))]


def _uncovered_regions(raw: dict, raster: "_OcrRaster", page_rect: fitz.Rect) -> list[fitz.Rect]:
    """Text-like ink regions that no OCR line covers (see above), in page coordinates."""
    boxes = _raw_line_boxes(raw)
    heights = sorted(b[3] - b[1] for b in boxes if b[3] > b[1])
    typical = heights[len(heights) // 2] if heights else 12.0
    ink = raster.ink.copy()
    draw = ImageDraw.Draw(ink)
    for x0, y0, x1, y1 in boxes:
        draw.rectangle((int(x0 * raster.sx) - _RECOVER_PAD_PX, int(y0 * raster.sy) - _RECOVER_PAD_PX,
                        int(x1 * raster.sx) + _RECOVER_PAD_PX, int(y1 * raster.sy) + _RECOVER_PAD_PX), fill=0)
    if ink.getbbox() is None:
        return []
    # Work on a 4x smaller copy where a cell is ink when over a third of it is: dust
    # specks vanish, strokes of text remain.
    k = _RECOVER_REDUCE
    ink = ink.reduce(k).point([255 if v > 85 else 0 for v in range(256)])
    sx, sy = raster.sx / k, raster.sy / k
    typ_px = typical * sy
    rows = _runs(_OcrRaster._profile(ink, rows=True))
    bands: list[list[int]] = []
    for a, b in rows:
        if bands and a - bands[-1][1] <= 0.25 * typ_px:
            bands[-1][1] = b
        else:
            bands.append([a, b])
    out: list[tuple[float, fitz.Rect]] = []
    for r0, r1 in bands:
        h = r1 - r0
        if not (_RECOVER_MIN_H * typ_px <= h <= _RECOVER_MAX_H * typ_px):
            continue
        band = ink.crop((0, r0, ink.width, r1))
        pieces: list[list[int]] = []
        for a, b in _runs(_OcrRaster._profile(band, rows=False)):
            if pieces and a - pieces[-1][1] <= h:
                pieces[-1][1] = b
            else:
                pieces.append([a, b])
        for c0, c1 in pieces:
            w = c1 - c0
            if w < _RECOVER_MIN_ASPECT * h:
                continue
            share = band.crop((c0, 0, c1, h)).histogram()[255] / float(w * h)
            if not (_RECOVER_MIN_INK <= share <= _RECOVER_MAX_INK):
                continue
            m = _RECOVER_MARGIN * h
            rect = fitz.Rect((c0 - m) / sx, (r0 - m) / sy, (c1 + m) / sx, (r1 + m) / sy) & page_rect
            if not rect.is_empty:
                out.append((w * h, rect))
    out.sort(key=lambda t: -t[0])
    page_area = page_rect.width * page_rect.height
    chosen: list[fitz.Rect] = []
    area = 0.0
    for _, rect in out[:_RECOVER_MAX_REGIONS]:
        if area + rect.width * rect.height > _RECOVER_MAX_AREA * page_area:
            continue
        area += rect.width * rect.height
        chosen.append(rect)
    return chosen


def _ocr_region_raw(page: fitz.Page, clip: fitz.Rect, engine: _OcrEngine) -> list[dict]:
    """OCR one region on its own; rawdict text blocks mapped into page coordinates."""
    pix = page.get_pixmap(dpi=_RECOVER_DPI, clip=clip)
    with fitz.open("pdf", pix.pdfocr_tobytes(language=engine.language, tessdata=engine.tessdata)) as doc:
        sub = doc[0]
        raw = sub.get_text("rawdict", flags=_TEXT_FLAGS)
        sx = clip.width / sub.rect.width if sub.rect.width else 1.0
        sy = clip.height / sub.rect.height if sub.rect.height else 1.0

    def box(b):
        return (clip.x0 + b[0] * sx, clip.y0 + b[1] * sy, clip.x0 + b[2] * sx, clip.y0 + b[3] * sy)

    def pt(o):
        return (clip.x0 + o[0] * sx, clip.y0 + o[1] * sy)
    blocks = []
    for b in raw.get("blocks", []):
        if b.get("type") != 0:
            continue
        lines = []
        for ln in b.get("lines", []):
            spans = []
            for sp in ln.get("spans", []):
                chars = [{**ch, "bbox": box(ch["bbox"]), "origin": pt(ch["origin"])} for ch in (sp.get("chars") or [])]
                spans.append({**sp, "size": (sp.get("size") or 0.0) * sy, "bbox": box(sp["bbox"]),
                              "origin": pt(sp["origin"]), "chars": chars})
            lines.append({**ln, "bbox": box(ln["bbox"]), "spans": spans})
        blocks.append({**b, "bbox": box(b["bbox"]), "lines": lines})
    return blocks


def _recover_missed_text(page: fitz.Page, raw: dict, raster: "_OcrRaster", engine: _OcrEngine) -> dict:
    """Add OCR text for text-like regions the page OCR missed (see above). Never raises."""
    try:
        regions = _uncovered_regions(raw, raster, page.rect)
    except Exception:
        return raw
    added: list[dict] = []
    for clip in regions:
        try:
            blocks = _ocr_region_raw(page, clip, engine)
        except Exception:   # Tesseract/MuPDF error on a region: skip it
            continue
        text = " ".join(ch.get("c", "") for b in blocks for ln in b["lines"] for sp in ln["spans"]
                        for ch in sp["chars"])
        words = text.split()
        if not any(any(c.isalnum() for c in w) for w in words):
            continue
        plausible = sum(1 for w in words if _WORD_RE.match(w))
        if plausible / len(words) < _OCR_LOW_CONF_RATIO:
            continue
        added.extend(blocks)
    if not added:
        return raw
    return {**raw, "blocks": list(raw.get("blocks", [])) + added}


def _lines_from_ocr(page: fitz.Page, engine: _OcrEngine, dpi: int = _OCR_DEFAULT_DPI,
                    face_pool: Optional[dict] = None) -> list[Line]:
    """OCR text source: same fragment/line builder as the text layer, without style hints.
    ``face_pool``: typeface measurements shared by the pages of one document."""
    raw = _ocr_textpage_raw(page, engine, dpi)
    raster = _OcrRaster.of(page, dpi)
    if raster is not None:
        raw = _recover_missed_text(page, raw, raster, engine)
        raw = _refine_ocr_raw(raw, raster, face_pool)
    frags = _frags_from_rawdict(raw)
    for f in frags:
        for r in f.runs:
            r.size = _sane_ocr_size(r.size, r.y1 - r.y0)
            r.font, r.bold, r.italic, r.color = "", False, False, None
    out: list[Line] = []
    lines = [ln for ln in _build_lines(frags, page.number, ocr=True)
             if any(c.isalnum() for c in ln.text)]   # speckles, rules or borders read as punctuation
    lines = _drop_overlapping(lines)
    if raster is not None and lines:
        # Dust read as a letter or two ("o", "e"): far smaller than the page's text.
        typical = _weighted_median([(ln.size, sum(1 for c in ln.text if c.isalnum())) for ln in lines])
        lines = [ln for ln in lines
                 if len(ln.text.strip()) > _OCR_DUST_MAX_CHARS or ln.size >= _OCR_DUST_SIZE_RATIO * typical]
    for ln in lines:
        out.append(Line(spans=tuple(_plain_span(s) for s in ln.spans), bbox=ln.bbox,
                        page_index=ln.page_index))
    return out


_WORD_RE = re.compile(r"^[^\w]*(?:[^\W\d_]+(?:['’\-][^\W\d_]+)*|\d+(?:[.,:/\-]\d+)*)[^\w]*$")


def _ocr_low_confidence(lines: list[Line]) -> bool:
    """Cheap stand-in for Tesseract's confidence (PyMuPDF does not expose it): a page
    where most "words" are neither plain words nor numbers was probably misread."""
    words = [w for ln in lines for w in ln.text.split()]
    if len(words) < _OCR_LOW_CONF_MIN_WORDS:
        return False
    plausible = sum(1 for w in words if _WORD_RE.match(w))
    return plausible / len(words) < _OCR_LOW_CONF_RATIO


class _OcrRun:
    """OCR state for one document: engine lookup (lazy), limits, and warning bookkeeping."""

    def __init__(self, settings: OcrSettings):
        self.settings = settings
        self.engine: Optional[_OcrEngine] = None
        self.unavailable_reason = ""
        self._checked = False
        self.attempted = 0
        self.elapsed = 0.0
        self.used: list[int] = []
        self.no_text: list[int] = []
        self.failed: list[int] = []
        self.skipped: list[int] = []
        self.unavailable: list[int] = []
        self.low_confidence: list[int] = []
        self.face_pool: dict = {}      # typeface measurements across the document's OCR'd pages

    def read(self, page: fitz.Page) -> list[Line]:
        if not self._checked:
            self._checked = True
            self.engine, self.unavailable_reason = _find_ocr_engine(self.settings)
        if self.engine is None:
            self.unavailable.append(page.number)
            return []
        if self.attempted >= self.settings.max_pages or self.elapsed >= self.settings.max_seconds:
            self.skipped.append(page.number)
            return []
        self.attempted += 1
        start = time.monotonic()
        try:
            lines = _lines_from_ocr(page, self.engine, self.settings.dpi, self.face_pool)
        except Exception:   # Tesseract/MuPDF error on this page: keep going without it
            self.failed.append(page.number)
            return []
        finally:
            self.elapsed += time.monotonic() - start
        if not lines:
            self.no_text.append(page.number)
            return []
        self.used.append(page.number)
        if _ocr_low_confidence(lines):
            self.low_confidence.append(page.number)
        return lines

    def warnings(self) -> list[str]:
        out: list[str] = []
        if self.unavailable:
            out.append(f"ocr_unavailable: {self.unavailable_reason}; {_pages_label(self.unavailable)} "
                       "could not be read (install tesseract-ocr to enable OCR)")
        if self.engine is not None and self.engine.missing and self.attempted:
            out.append(f"ocr_language_missing: no Tesseract data for {'+'.join(self.engine.missing)}; "
                       f"OCR used {self.engine.language}")
        if self.used:
            out.append(f"ocr_used: {_pages_label(self.used)} read with OCR "
                       "(text may contain recognition errors; no bold/italic)")
        if self.low_confidence:
            out.append(f"ocr_low_confidence: {_pages_label(self.low_confidence)} "
                       "look misread (many unrecognisable words); check the scan quality")
        if self.no_text:
            out.append(f"ocr_no_text: OCR found no text on {_pages_label(self.no_text)}")
        if self.failed:
            out.append(f"ocr_failed: OCR raised an error on {_pages_label(self.failed)}")
        if self.skipped:
            out.append(f"ocr_skipped: {_pages_label(self.skipped)} not OCR'd (limit of "
                       f"{self.settings.max_pages} pages / {self.settings.max_seconds:g} s per document)")
        return out


# --------------------------------------------------------------------------- images

@dataclass
class _Placement:
    bbox: BBox
    key: tuple            # identity used to share the encoded image ("xref", n) / ("inline", digest)
    loader: Callable[[], Optional[fitz.Pixmap]]


def _clip(rect: fitz.Rect, page: fitz.Page) -> Optional[BBox]:
    r = fitz.Rect(rect) & page.rect
    if r.is_empty or r.width <= 0 or r.height <= 0:
        return None
    return BBox(r.x0, r.y0, r.x1, r.y1)


def _pixmap_from_xref(pdf: fitz.Document, xref: int, smask: int) -> Optional[fitz.Pixmap]:
    pix = fitz.Pixmap(pdf, xref)
    if smask:
        try:
            mask = fitz.Pixmap(pdf, smask)
            if (mask.width, mask.height) == (pix.width, pix.height):
                if pix.alpha:
                    pix = fitz.Pixmap(pix, 0)
                if pix.colorspace is None or pix.colorspace.n not in (1, 3):
                    pix = fitz.Pixmap(fitz.csRGB, pix)
                pix = fitz.Pixmap(pix, mask)
        except Exception:  # broken mask: keep the opaque image
            pass
    return pix


def _pixmap_to_webp(pix: fitz.Pixmap) -> Optional[tuple[bytes, int, int]]:
    """Encode a pixmap as WebP (RGB/RGBA, CMYK and other spaces converted to RGB)."""
    if pix.colorspace is None:          # stencil / alpha-only
        return None
    if pix.colorspace.n not in (1, 3):  # CMYK, Lab, DeviceN...
        pix = fitz.Pixmap(fitz.csRGB, pix)
    n = pix.colorspace.n
    mode = {(1, False): "L", (1, True): "LA", (3, False): "RGB", (3, True): "RGBA"}[(n, bool(pix.alpha))]
    img = Image.frombytes(mode, (pix.width, pix.height), pix.samples)
    if mode == "LA":
        img = img.convert("RGBA")
    if img.mode == "RGBA":
        lo, _ = img.getchannel("A").getextrema()
        if lo == 255:  # fully opaque alpha carries nothing
            img = img.convert("RGB")
    long_side = max(img.size)
    if long_side > _MAX_IMAGE_SIDE:
        scale = _MAX_IMAGE_SIDE / long_side
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))),
                         Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=_WEBP_QUALITY, method=4)
    return buf.getvalue(), img.width, img.height


def _iou(a: BBox, b: BBox) -> float:
    ix = max(0.0, min(a.x1, b.x1) - max(a.x0, b.x0))
    iy = max(0.0, min(a.y1, b.y1) - max(a.y0, b.y0))
    inter = ix * iy
    union = a.width * a.height + b.width * b.height - inter
    return inter / union if union > 0 else 0.0


def _image_placements(pdf: fitz.Document, page: fitz.Page) -> list[_Placement]:
    """Every raster image placement on the page: XObject images, plus inline images."""
    out: list[_Placement] = []
    for item in page.get_images(full=True):
        xref, smask = item[0], item[1]
        try:
            rects = page.get_image_rects(xref)
        except Exception:
            rects = []
        for rect in rects:
            bbox = _clip(rect, page)
            if bbox is None:
                continue
            out.append(_Placement(bbox=bbox, key=("xref", xref),
                                  loader=lambda x=xref, m=smask: _pixmap_from_xref(pdf, x, m)))
    # Inline images (BI ... EI) have no xref: only the "dict" image blocks show them.
    try:
        blocks = page.get_text("dict", flags=fitz.TEXT_PRESERVE_IMAGES | fitz.TEXT_MEDIABOX_CLIP)["blocks"]
    except Exception:
        blocks = []
    for blk in blocks:
        if blk.get("type") != 1:
            continue
        bbox = _clip(fitz.Rect(blk["bbox"]), page)
        if bbox is None or any(_iou(bbox, p.bbox) > 0.8 for p in out):
            continue  # already known as an XObject placement
        data, mask = blk.get("image"), blk.get("mask")
        if not data:
            continue

        def load(d=data, m=mask) -> Optional[fitz.Pixmap]:
            pix = fitz.Pixmap(d)
            if m:
                try:
                    mp = fitz.Pixmap(m)
                    if (mp.width, mp.height) == (pix.width, pix.height):
                        if pix.alpha:
                            pix = fitz.Pixmap(pix, 0)
                        pix = fitz.Pixmap(pix, mp)
                except Exception:
                    pass
            return pix

        out.append(_Placement(bbox=bbox, key=("inline", hashlib.sha1(data).hexdigest()), loader=load))
    return out


def _is_scan_of(bbox: BBox, share: float, ocr_lines: "list[Line] | tuple[Line, ...]") -> bool:
    """On an OCR'd page: does this image hold the text OCR just read (the scan itself)?"""
    if not ocr_lines or share < _OCR_SCAN_MIN_SHARE:
        return False
    inside = sum(1 for ln in ocr_lines
                 if bbox.x0 <= ln.bbox.cx <= bbox.x1 and bbox.y0 <= ln.bbox.cy <= bbox.y1)
    return inside / len(ocr_lines) >= _OCR_SCAN_LINE_SHARE


def _extract_images(pdf: fitz.Document, page: fitz.Page, has_text: bool,
                    cache: dict[tuple, Optional[tuple[bytes, int, int]]],
                    ocr_lines: "list[Line] | tuple[Line, ...]" = ()) -> list[ImageRef]:
    """Raster images worth keeping, in top-to-bottom, left-to-right order.

    Skipped: images under ``_MIN_IMAGE_PX`` on either side, placements under
    ``_MIN_IMAGE_AREA_SHARE`` of the page area (icons, bullets, rules), and
    full-page backgrounds (>= ``_BACKGROUND_AREA_SHARE`` of the page) on pages
    that also have text. On a page *without* text, a full-page image is the
    content itself (a scan) and is kept. On a page whose text came from OCR
    (``ocr_lines``), the scan is dropped as well when it is placed with margins:
    see ``_is_scan_of`` and the OCR notes above.
    """
    page_area = page.rect.width * page.rect.height
    kept: list[tuple[BBox, tuple[bytes, int, int]]] = []
    for pl in _image_placements(pdf, page):
        share = (pl.bbox.width * pl.bbox.height) / page_area if page_area else 0.0
        if share < _MIN_IMAGE_AREA_SHARE:
            continue
        if has_text and share >= _BACKGROUND_AREA_SHARE:
            continue
        if _is_scan_of(pl.bbox, share, ocr_lines):
            continue
        if pl.key not in cache:
            try:
                pix = pl.loader()
                if pix is None or pix.width < _MIN_IMAGE_PX or pix.height < _MIN_IMAGE_PX:
                    cache[pl.key] = None
                else:
                    cache[pl.key] = _pixmap_to_webp(pix)
            except Exception:  # undecodable image: skip it rather than fail the document
                cache[pl.key] = None
        enc = cache[pl.key]
        if enc is None:
            continue
        if any(_iou(pl.bbox, b) > 0.95 and e[0] == enc[0] for b, e in kept):
            continue  # same image drawn twice at the same spot
        kept.append((pl.bbox, enc))
    kept.sort(key=lambda t: (round(t[0].y0), t[0].x0))
    return [ImageRef(image_id=f"p{page.number + 1}-img{n}", bbox=b, page_index=page.number,
                     data=data, mime="image/webp", width_px=w, height_px=h)
            for n, (b, (data, w, h)) in enumerate(kept, start=1)]


# --------------------------------------------------------------------------- metadata

_APP_PREFIX_RE = re.compile(r"^microsoft\s+\w+(\s+\w+)?\s+-\s+", re.I)
_FILENAME_RE = re.compile(
    r"\.(docx?|dotx?|pdf|odt|ott|rtf|txt|pages|key|pptx?|xlsx?|indd|idml|qxp|ai|psd|tex|dvi|html?|md|epub)$", re.I)
_PLACEHOLDER_RE = re.compile(
    r"^(untitled|untitled document|sin t[ií]tulo|documento sin t[ií]tulo|document|documento|title|t[ií]tulo"
    r"|no title|unknown|anonymous|\(anonymous\)|user|usuario|admin|administrator|administrador|owner"
    r"|author|autor|windows user|microsoft office user|presentation|presentaci[oó]n|book\d*|libro\d*)"
    r"(\s*\d+)?$", re.I)
_PATH_RE = re.compile(r"^([a-z]:\\|/|\\\\|file:|https?://|www\.)", re.I)


def _clean_meta(value: Optional[str]) -> str:
    """Return PDF metadata text, or "" when it is junk.

    Filtered: application prefixes ("Microsoft Word - report.docx"), file names
    (anything ending in a document extension), paths and URLs, placeholders such
    as "untitled", "Untitled document", "Sin título", "user", "admin", and
    values without any letter.
    """
    if not value:
        return ""
    text = re.sub(r"\s+", " ", value.replace("\x00", "")).strip()
    if not text or _APP_PREFIX_RE.match(text) or _FILENAME_RE.search(text) or _PATH_RE.match(text):
        return ""
    if _PLACEHOLDER_RE.match(text) or not any(c.isalpha() for c in text):
        return ""
    return text


# --------------------------------------------------------------------------- page ranges / warnings

def _ranges(pages: list[int]) -> str:
    """[0, 1, 2, 4] -> "1-3, 5" (1-based)."""
    parts: list[str] = []
    start = prev = None
    for p in sorted(pages):
        if start is None:
            start = prev = p
        elif p == prev + 1:
            prev = p
        else:
            parts.append(f"{start + 1}" if start == prev else f"{start + 1}-{prev + 1}")
            start = prev = p
    if start is not None:
        parts.append(f"{start + 1}" if start == prev else f"{start + 1}-{prev + 1}")
    return ", ".join(parts)


def _pages_label(pages: list[int]) -> str:
    """[0, 1, 2] -> "pages 1-3"; [4] -> "page 5"."""
    return f"{'page' if len(pages) == 1 else 'pages'} {_ranges(pages)}"


def _has_visible_content(page: fitz.Page) -> bool:
    """A textless page that still shows something (scan, outlined text) - not a blank page."""
    try:
        if page.get_images():
            return True
        return bool(page.get_cdrawings())
    except Exception:
        return True


# --------------------------------------------------------------------------- OCR size classes

_OCR_SIZE_TOL = 0.07          # OCR line sizes within 7% of a size class belong to it ...
_OCR_SHORT_SIZE_TOL = 0.11    # ... 11% for a short line (at most _OCR_SHORT_LINE_CHARS letters/digits)
_OCR_SHORT_LINE_CHARS = 15


def _snap_ocr_sizes(pages: list[Page]) -> list[Page]:
    """Merge near-equal font sizes of OCR'd lines into size classes, document-wide.

    Measured OCR sizes jitter by a few percent from line to line, which later stages
    would read as style changes (a paragraph break, a separate heading level). Classes
    are formed heaviest first (character-weighted): the most common size claims every
    size within ``_OCR_SIZE_TOL`` of it, then the next most common remaining size, and so
    on; a class's size is the weighted median of its members, rounded to 0.5 pt. Lines
    of text-layer pages are never touched.
    """
    weights: dict[float, int] = {}
    for p in pages:
        if p.text_source != "ocr":
            continue
        for ln in p.lines:
            n = sum(1 for c in ln.text if c.isalnum())
            weights[ln.size] = weights.get(ln.size, 0) + max(1, n)
    if not weights:
        return pages
    remaining = dict(weights)
    classes: list[tuple[float, float]] = []        # (anchor, class size)
    snap: dict[float, float] = {}
    while remaining:
        anchor = max(remaining.items(), key=lambda kv: (kv[1], -kv[0]))[0]
        members = [v for v in remaining if abs(v - anchor) <= _OCR_SIZE_TOL * anchor]
        size = round(_weighted_median([(v, remaining[v]) for v in members]) * 2) / 2
        classes.append((anchor, size))
        for v in members:
            snap[v] = size
            del remaining[v]

    def snapped(ln: Line) -> float:
        # A short line is measured on few glyphs: it joins the heaviest class (the first)
        # within the wider tolerance before it is believed to be a size of its own.
        if sum(1 for c in ln.text if c.isalnum()) <= _OCR_SHORT_LINE_CHARS:
            for anchor, size in classes:
                if abs(ln.size - anchor) <= _OCR_SHORT_SIZE_TOL * anchor:
                    return size
        return snap.get(ln.size, ln.size)

    out: list[Page] = []
    for p in pages:
        if p.text_source != "ocr":
            out.append(p)
            continue
        lines = tuple(Line(spans=tuple(Span(text=s.text, bbox=s.bbox, size=snapped(ln), font=s.font,
                                            bold=s.bold, italic=s.italic, color=s.color) for s in ln.spans),
                           bbox=ln.bbox, page_index=ln.page_index) for ln in p.lines)
        out.append(Page(index=p.index, width=p.width, height=p.height, lines=lines, images=p.images,
                        text_source=p.text_source))
    return out


# --------------------------------------------------------------------------- entry point

def extract_document(pdf_path: Path | str, ocr_settings: Optional[OcrSettings] = None) -> Document:
    """Extract a PDF. OCR settings default to the environment (``ocr_settings_from_env``)."""
    settings = ocr_settings if ocr_settings is not None else ocr_settings_from_env()
    ocr = _OcrRun(settings) if settings.mode == "auto" else None
    pages: list[Page] = []
    textless: list[int] = []
    blank: list[int] = []
    cache: dict[tuple, Optional[tuple[bytes, int, int]]] = {}
    with fitz.open(str(pdf_path)) as pdf:
        meta = pdf.metadata or {}
        for page in pdf:
            lines, source = _text_source_for_page(page, ocr)
            images = _extract_images(pdf, page, has_text=bool(lines), cache=cache,
                                     ocr_lines=lines if source == "ocr" else ())
            if source == "none":
                (textless if images or _has_visible_content(page) else blank).append(page.number)
            pages.append(Page(index=page.number, width=page.rect.width, height=page.rect.height,
                              lines=tuple(lines), images=tuple(images), text_source=source))
        n_pages = len(pages)
    pages = _snap_ocr_sizes(pages)
    warnings: list[str] = []
    if textless:
        if len(textless) == n_pages:
            warnings.append(f"no_text_layer: all {n_pages} page(s) contain no extractable text "
                            "(scanned or outlined text?); OCR is needed to recover it")
        else:
            label = "page" if len(textless) == 1 else "pages"
            warnings.append(f"no_text_layer: {label} {_ranges(textless)} contain no extractable text "
                            "(scanned or outlined text?); OCR is needed to recover it")
    if ocr is not None:
        warnings.extend(ocr.warnings())
    return Document(pages=tuple(pages), title=_clean_meta(meta.get("title")),
                    author=_clean_meta(meta.get("author")), warnings=tuple(warnings))
