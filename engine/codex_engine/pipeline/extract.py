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
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import fitz
from PIL import Image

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


def _same_line(a: _Frag, b: _Frag) -> bool:
    """True when ``b`` continues ``a`` on the same visual line (``b`` to the right of ``a``)."""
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
        limit = (_MARKER_GAP_EM if _is_marker(a.text) else _MERGE_GAP_EM) * small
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


def _chain_fragments(frags: list[_Frag]) -> list[list[_Frag]]:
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
            if not _same_line(a, b):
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


def _build_lines(frags: list[_Frag], page_index: int) -> list[Line]:
    frags = _dedupe(frags)
    chains = _attach_drop_caps(_chain_fragments(frags))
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
# them); sizes come from Tesseract's word boxes, sanity-checked against the line height
# and rounded to 0.5 pt so jitter does not create fake size classes. Lines without a
# single letter or digit (speckles, rules read as "|" or "~") are dropped.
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


def _lines_from_ocr(page: fitz.Page, engine: _OcrEngine, dpi: int = _OCR_DEFAULT_DPI) -> list[Line]:
    """OCR text source: same fragment/line builder as the text layer, without style hints."""
    raw = _ocr_textpage_raw(page, engine, dpi)
    frags = _frags_from_rawdict(raw)
    for f in frags:
        for r in f.runs:
            r.size = _sane_ocr_size(r.size, r.y1 - r.y0)
            r.font, r.bold, r.italic, r.color = "", False, False, None
    out: list[Line] = []
    for ln in _build_lines(frags, page.number):
        if not any(c.isalnum() for c in ln.text):
            continue   # speckles, rules or borders read as punctuation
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
            lines = _lines_from_ocr(page, self.engine, self.settings.dpi)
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
