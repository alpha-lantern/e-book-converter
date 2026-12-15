"""
Furniture stage: remove running headers, running footers and page numbers.

    strip_furniture(doc) -> ir.Document

Removed lines go to ``Document.removed_furniture`` (in page order). Repeated
decorative images in the margin bands (a logo in every header) are dropped from
``Page.images`` as well; they are not recorded anywhere since
``removed_furniture`` holds lines only.

Rules (all positions relative to the page size, so they work for any format):

* **Margin bands**: a line is a candidate when its vertical centre lies in the
  top ``_BAND`` (10%) or bottom 10% of the page.
* **Running headers / footers**: candidates are grouped by band and by a
  normalized key (digits -> "#", whitespace collapsed, case-folded). A group is
  furniture when it appears at a consistent height (within ``_Y_TOL`` = 3% of the
  page height of the group's median) on at least ``_MIN_SHARE`` (50%) of the pages
  that have text and on at least 2 pages; or, for alternating left/right heads,
  on at least 50% of the odd pages or of the even pages (and >= 2 pages).
  Long lines (> ``_MAX_HEAD_CHARS`` characters) are never running heads.
* **Size guard**: lines more than ``_MAX_HEAD_SIZE_RATIO`` (1.3x) bigger than the
  document's body size are never furniture (a title or chapter heading in the
  band survives, even "Chapter 3" on page 3).
* **Page numbers**: a candidate whose whole text is a number with optional
  decoration: "12", "- 12 -", "[12]", "12 / 40", "12 of 40", roman numerals
  ("xii"), or a short word before it ("Page 12", "Página 12", "p. 12"). Bare
  forms are furniture on their own (an isolated number in a margin band is not
  content). Forms with a word are furniture only if the number matches the page
  sequence (number - page index is the same on >= 2 pages, or the number equals
  the page's 1-based index) or the same pattern repeats on >= 2 pages.
* **Single-page documents**: only bare page numbers are removed.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import replace
from statistics import median
from typing import Optional

from .ir import Document, Line, Page

_BAND = 0.10                  # top / bottom share of the page height
_Y_TOL = 0.03                 # height consistency, share of the page height
_MIN_SHARE = 0.5              # share of text pages a running head must appear on
_MIN_PAGES = 2
_MAX_HEAD_SIZE_RATIO = 1.3    # never strip lines this much bigger than body text
_MAX_HEAD_CHARS = 150

_ROMAN = r"(?=[ivxlcdm]+\b)m{0,3}(?:cm|cd|d?c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})"
_DECO = r"[\s\-‐-―~·•|\[\](){}<>«»*_=]*"
_BARE_NUM_RE = re.compile(rf"^{_DECO}(?P<num>\d{{1,4}}|{_ROMAN}){_DECO}"
                          rf"(?:(?:/|\||[^\W\d_]{{1,4}})\s*(?P<total>\d{{1,4}}){_DECO})?$", re.I)
_WORD_NUM_RE = re.compile(rf"^{_DECO}[^\W\d_]{{1,9}}\.?\s*(?P<num>\d{{1,4}}|{_ROMAN}){_DECO}"
                          rf"(?:(?:/|\||[^\W\d_]{{1,4}})\s*(?P<total>\d{{1,4}}){_DECO})?$", re.I)


def _key(text: str) -> str:
    """Normalized text used to recognise a repeated head: digits -> '#', spaces collapsed, casefold."""
    t = re.sub(r"\d+", "#", text.casefold())
    return re.sub(r"\s+", " ", t).strip()


def _roman_value(s: str) -> Optional[int]:
    vals = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    s = s.lower()
    if not s or any(c not in vals for c in s):
        return None
    total = 0
    for a, b in zip(s, s[1:] + " "):
        v = vals[a]
        total += -v if b != " " and vals.get(b, 0) > v else v
    return total


def _number_value(s: str) -> Optional[int]:
    return int(s) if s.isdigit() else _roman_value(s)


def _band(line: Line, page: Page) -> Optional[str]:
    if page.height <= 0:
        return None
    cy = line.bbox.cy / page.height
    if cy <= _BAND:
        return "top"
    if cy >= 1 - _BAND:
        return "bottom"
    return None


def _body_size(doc: Document) -> float:
    counts: Counter[float] = Counter()
    for p in doc.pages:
        for ln in p.lines:
            counts[ln.size] += len(ln.text.strip())
    return counts.most_common(1)[0][0] if counts else 0.0


def _page_numbers(doc: Document, cands: list[tuple[int, Line, str]]) -> set[int]:
    """ids of candidate lines that are page numbers."""
    single_page = len(doc.pages) == 1
    out: set[int] = set()
    worded: list[tuple[int, int, Line, Optional[int]]] = []   # (id, page, line, value)
    for page_idx, line, _band_name in cands:
        text = line.text.strip()
        if len(text) > 24:
            continue
        m = _BARE_NUM_RE.match(text)
        if m and m.group("num"):
            # Roman numerals only when the line is just the numeral (avoid words like "mix").
            out.add(id(line))
            continue
        if single_page:
            continue
        m = _WORD_NUM_RE.match(text)
        if m and m.group("num"):
            worded.append((id(line), page_idx, line, _number_value(m.group("num"))))
    if worded:
        offsets = Counter(v - p for _, p, _, v in worded if v is not None)
        keys = Counter(_key(ln.text) for _, _, ln, _ in worded)
        for lid, p, ln, v in worded:
            if v is not None and (v == p + 1 or offsets[v - p] >= _MIN_PAGES):
                out.add(lid)
            elif keys[_key(ln.text)] >= _MIN_PAGES:
                out.add(lid)
    return out


def _running_heads(doc: Document, cands: list[tuple[int, Line, str]], body: float) -> set[int]:
    text_pages = [p.index for p in doc.pages if p.lines]
    n_all = len(text_pages)
    n_par = {0: sum(1 for i in text_pages if i % 2 == 0), 1: sum(1 for i in text_pages if i % 2 == 1)}
    groups: dict[tuple[str, str], list[tuple[int, Line]]] = defaultdict(list)
    for page_idx, line, band in cands:
        text = line.text.strip()
        if not text or len(text) > _MAX_HEAD_CHARS:
            continue
        if body and line.size > _MAX_HEAD_SIZE_RATIO * body:
            continue
        groups[(band, _key(text))].append((page_idx, line))
    out: set[int] = set()
    heights = {p.index: p.height for p in doc.pages}
    for members in groups.values():
        rel_y = [ln.bbox.cy / heights[p] for p, ln in members]
        mid = median(rel_y)
        sizes = median(ln.size for _, ln in members)
        kept = [(p, ln) for (p, ln), y in zip(members, rel_y)
                if abs(y - mid) <= _Y_TOL and abs(ln.size - sizes) <= 0.15 * sizes]
        pages = {p for p, _ in kept}
        if len(pages) < _MIN_PAGES:
            continue
        ok = len(pages) >= _MIN_SHARE * n_all
        if not ok:
            for parity in (0, 1):
                par_pages = {p for p in pages if p % 2 == parity}
                if len(par_pages) >= _MIN_PAGES and len(par_pages) >= _MIN_SHARE * n_par[parity] \
                        and len(par_pages) == len(pages):
                    ok = True
        if ok:
            out.update(id(ln) for _, ln in kept)
    return out


def _repeated_band_images(doc: Document) -> set[str]:
    """image_ids of identical images repeated in the margin bands (logos in headers/footers)."""
    seen: dict[bytes, list[tuple[int, str]]] = defaultdict(list)
    for p in doc.pages:
        for im in p.images:
            if p.height <= 0:
                continue
            top, bottom = im.bbox.y1 / p.height, im.bbox.y0 / p.height
            if top <= _BAND or bottom >= 1 - _BAND:
                seen[im.data].append((p.index, im.image_id))
    n = len(doc.pages)
    out: set[str] = set()
    for members in seen.values():
        pages = {p for p, _ in members}
        if len(pages) >= _MIN_PAGES and len(pages) >= _MIN_SHARE * n:
            out.update(i for _, i in members)
    return out


def strip_furniture(doc: Document) -> Document:
    cands: list[tuple[int, Line, str]] = []
    for page in doc.pages:
        for line in page.lines:
            band = _band(line, page)
            if band:
                cands.append((page.index, line, band))
    body = _body_size(doc)
    if body:
        # Text much bigger than the body (titles, chapter headings) is never furniture.
        cands = [c for c in cands if c[1].size <= _MAX_HEAD_SIZE_RATIO * body]
    remove = _page_numbers(doc, cands)
    if len(doc.pages) > 1:
        remove |= _running_heads(doc, cands, body)
    drop_images = _repeated_band_images(doc) if len(doc.pages) > 1 else set()
    if not remove and not drop_images:
        return doc
    pages: list[Page] = []
    removed: list[Line] = list(doc.removed_furniture)
    for page in doc.pages:
        keep = tuple(ln for ln in page.lines if id(ln) not in remove)
        gone = [ln for ln in page.lines if id(ln) in remove]
        removed.extend(sorted(gone, key=lambda ln: (ln.bbox.y0, ln.bbox.x0)))
        images = tuple(im for im in page.images if im.image_id not in drop_images)
        if len(keep) != len(page.lines) or len(images) != len(page.images):
            page = replace(page, lines=keep, images=images)
        pages.append(page)
    return replace(doc, pages=tuple(pages), removed_furniture=tuple(removed))
