"""
Layout stage: ir.Document -> list[ir.ReadingItem] in reading order.

Algorithm (per page)
--------------------
1. **Elements.** Every Line and ImageRef becomes an element. A few are set aside
   as *odd* and never take part in column detection:
   - garbage geometry (NaN/inf coordinates, inverted boxes, boxes far off the page);
   - rotated / vertical text (a multi-character line much taller than wide);
   - background images (an image with the centres of two or more lines on top of it).
   Background images are emitted first on the page, rotated/garbage text last, each
   group in plain top-to-bottom order and in its own region.
   Elements narrower than ``TINY_WIDTH_EM`` x body font size (list markers, page
   numbers, drop caps, the one-word last line of a paragraph, icons) are *tiny*: they
   never create or break a column but are placed into the column they sit in.
2. **Slabs.** Elements are chained into horizontal slabs: elements whose vertically
   shrunken boxes (``SLAB_SHRINK`` of the height trimmed top and bottom) overlap end
   up in the same slab, so slabs are separated by horizontal whitespace. Two
   columns with aligned baselines give one slab per text row; unaligned columns chain
   into one tall slab. Either way the slab shows the gutter.
3. **Gutters.** The gutters of a set of elements are the gaps of at least
   ``min_gutter`` (= max(``MIN_GUTTER_PT``, ``MIN_GUTTER_EM`` x body size)) between the
   merged x-intervals of its non-tiny elements. A slab without gutters but with many
   elements is checked for a *hidden* gutter that only one or two elements cross (a
   title set tight on top of the columns); those crossers are split out into their own
   slabs.
4. **Bands.** Slabs are merged top-to-bottom into bands: a slab joins the current
   band unless it crosses one of the band's gutters, or the band crosses one of the
   slab's gutters. A spanning title, figure, caption or text block therefore always
   starts a new band and is never interleaved into a column. A footnote zone (trailing
   slabs at the page bottom in a smaller font, below a gap) always starts a new band,
   so footnotes stay after the body of the band above them. In a multi-column band that
   contains images in different columns (an image grid), the band is also split at
   large horizontal gaps so the grid reads row by row.
5. **Columns.** A band's gutters are validated: each column next to a gutter must be
   at least ``MIN_COL_WIDTH_EM`` x body size (and ``MIN_COL_WIDTH_FRAC`` of the page
   width) wide and hold at least ``MIN_COL_ELEMENTS`` non-tiny elements; otherwise the
   gutter is dropped (tables of contents with a page-number column, an image with text
   wrapped beside it, a two-part line). A lone centred element at the top or bottom of
   a multi-column band (a short title that happens to fit in the middle column) is
   peeled off into a single-column band. Consecutive single-column bands are then merged.
6. **Order.** Bands are read top to bottom. Within a band, columns are read left to
   right, except *sidebars*: a column narrower than ``SIDEBAR_RATIO`` x the widest
   column of its band is read after the main columns of that band (a boxed callout or
   margin column usually interrupts the main flow, so it should not split a paragraph
   that continues from one main column to the next). Within a column, elements are
   grouped into visual rows (similar heights, overlapping vertically) and read top to
   bottom, left to right inside a row. Images are ordered by their top edge like text.

Regions
-------
A *region* is a maximal run of consecutive ReadingItems that the layout stage reads
as one uninterrupted vertical flow: the same page, the same band and the same column.
``region_id`` increases by one at every boundary and never repeats, across the whole
document. A region boundary therefore occurs exactly when the reader's eye jumps:

* to the top of the next column of the same band (``column`` changes);
* to a different band of the same page: past a spanning title/figure/caption, into or
  out of a footnote zone, between rows of an image grid;
* to a sidebar column (read after the main columns of its band);
* to the next page (a new page always starts a new region, even when it continues
  the same single column);
* into or out of the odd-element groups (background images, rotated/garbage text).

A boundary says nothing about paragraphs. The structure stage may continue a
paragraph across a boundary that is a column jump (same page, column increases,
same ``column_count``) or a page jump, and should not continue one into or out of a
band change, sidebar or odd group. ``column`` is the 0-based geometric index of the
item's column within its band (left to right; sidebars keep their geometric index even
though they are read last) and ``column_count`` the number of columns in that band.

Every item also carries ``region_role`` (constant within a region):

* ``"sidebar"`` - a sidebar column (narrower than ``SIDEBAR_RATIO`` x the widest
  column of its band), read after the main columns;
* ``"footnote"`` - every band of the page's footnote zone;
* ``"odd"`` - background images and rotated/garbage-geometry text;
* ``"main"`` - everything else, including pages ordered by the per-page fallback
  (top-to-bottom sort after an unexpected error).

Per the contract, paragraphs never continue into or out of a non-``"main"`` region;
between two ``"main"`` regions the column-jump / page-jump rule above applies.

The stage is deterministic and roughly O(n log n) per page.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from .ir import Document, ImageRef, Line, Page, ReadingItem

# --------------------------------------------------------------------------- thresholds

DEFAULT_BODY_SIZE = 10.0     # pt, when a page has no usable text
SLAB_SHRINK = 0.15           # fraction of an element's height trimmed top and bottom before chaining
MIN_GUTTER_PT = 6.0          # absolute minimum gutter width (pt)
MIN_GUTTER_EM = 0.7          # minimum gutter width in body font sizes
TINY_WIDTH_EM = 2.5          # elements narrower than this many body sizes are "tiny"
MIN_COL_WIDTH_EM = 4.0       # a column must be at least this many body sizes wide ...
MIN_COL_WIDTH_FRAC = 0.08    # ... and this fraction of the page width
MIN_COL_ELEMENTS = 2         # non-tiny elements needed on each side of a gutter
HIDDEN_GUTTER_MIN_ELEMENTS = 6   # slab size needed before looking for a gutter crossed by a few elements
HIDDEN_GUTTER_MAX_CROSSERS = 2
HIDDEN_GUTTER_SIDE_ELEMENTS = 3
SIDEBAR_RATIO = 0.45         # column narrower than this x widest column of the band = sidebar
FOOTNOTE_SIZE_RATIO = 0.88   # footnote lines are at most this x body size
FOOTNOTE_MIN_TOP = 0.5       # footnote zone must start in the lower half of the page
FOOTNOTE_MIN_GAP_LH = 0.6    # gap above the footnote zone, in body line heights
GRID_GAP_LH = 0.8            # split an image-grid band at gaps of at least this many line heights
CENTER_TOL_FRAC = 0.05       # "centred" tolerance as a fraction of the band width
ROW_HEIGHT_RATIO = 2.0       # elements of one visual row differ in height by less than this


# --------------------------------------------------------------------------- elements

@dataclass
class _El:
    idx: int                      # position in the page's original order (tie-breaker)
    kind: str                     # "line" | "image"
    line: Optional[Line]
    image: Optional[ImageRef]
    x0: float
    y0: float
    x1: float
    y1: float
    size: float = 0.0             # font size (lines); 0 for images
    tiny: bool = False

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def h(self) -> float:
        return max(self.y1 - self.y0, 0.0)

    @property
    def w(self) -> float:
        return max(self.x1 - self.x0, 0.0)

    def core(self) -> tuple[float, float]:
        d = self.h * SLAB_SHRINK
        return self.y0 + d, self.y1 - d


@dataclass
class _Slab:
    els: list[_El]
    hard: bool = False            # must start a new band (footnote zone)
    footnote: bool = False        # part of the page's footnote zone

    @property
    def y0(self) -> float:
        return min(e.y0 for e in self.els)

    @property
    def y1(self) -> float:
        return max(e.y1 for e in self.els)


@dataclass
class _Band:
    slabs: list[_Slab]
    hard: bool = False
    intervals: list[list[float]] = field(default_factory=list)   # merged [x0, x1, count] of non-tiny els
    columns: list[list[float]] = field(default_factory=list)     # validated [x0, x1, count]

    @property
    def els(self) -> list[_El]:
        return [e for s in self.slabs for e in s.els]


@dataclass
class _Ctx:
    page_width: float
    body: float
    line_h: float
    min_gutter: float
    min_col_width: float


def _finite(*vals: float) -> bool:
    return all(isinstance(v, (int, float)) and math.isfinite(v) for v in vals)


def _safe_key(it: ReadingItem, idx: int) -> tuple:
    try:
        b = it.bbox
        y = b.y0 if _finite(b.y0) else math.inf
        x = b.x0 if _finite(b.x0) else math.inf
    except Exception:  # noqa: BLE001 - garbage must never crash the stage
        y = x = math.inf
    return (y, x, idx)


def _body_metrics(lines: list[Line]) -> tuple[float, float]:
    """Character-weighted median font size and median line height of a page."""
    weights: list[tuple[float, int]] = []
    heights: list[float] = []
    for ln in lines:
        n = len(ln.text.strip())
        s = ln.size
        if n and _finite(s) and s > 0:
            weights.append((s, n))
        h = ln.bbox.y1 - ln.bbox.y0
        if _finite(h) and h > 0:
            heights.append(h)
    if weights:
        weights.sort()
        half = sum(n for _, n in weights) / 2
        acc = 0
        body = weights[-1][0]
        for s, n in weights:
            acc += n
            if acc >= half:
                body = s
                break
    else:
        body = DEFAULT_BODY_SIZE
    if heights:
        heights.sort()
        lh = heights[len(heights) // 2]
    else:
        lh = body * 1.2
    return body, lh


def _is_garbage_box(x0: float, y0: float, x1: float, y1: float, page: Page) -> bool:
    if not _finite(x0, y0, x1, y1):
        return True
    if x1 < x0 - 0.5 or y1 < y0 - 0.5:
        return True
    pw, ph = page.width, page.height
    if _finite(pw, ph) and pw > 0 and ph > 0:
        if x1 < -0.5 * pw or x0 > 1.5 * pw or y1 < -0.5 * ph or y0 > 1.5 * ph:
            return True
    return False


def _classify(page: Page, body: float) -> tuple[list[_El], list[_El], list[_El]]:
    """Split a page into normal elements, background images and odd text."""
    normal: list[_El] = []
    odd: list[_El] = []
    images: list[_El] = []
    idx = 0
    for ln in page.lines:
        b = ln.bbox
        el = _El(idx, "line", ln, None, b.x0, b.y0, b.x1, b.y1)
        idx += 1
        if _is_garbage_box(b.x0, b.y0, b.x1, b.y1, page):
            odd.append(el)
            continue
        el.size = ln.size if _finite(ln.size) else 0.0
        h, w = el.h, el.w
        if len(ln.text.strip()) >= 2 and h > 1.6 * max(w, 1e-6) and h > 2.0 * max(el.size, body * 0.5):
            odd.append(el)      # rotated / vertical text
            continue
        el.tiny = w < TINY_WIDTH_EM * body
        normal.append(el)
    for im in page.images:
        b = im.bbox
        el = _El(idx, "image", None, im, b.x0, b.y0, b.x1, b.y1)
        idx += 1
        if _is_garbage_box(b.x0, b.y0, b.x1, b.y1, page):
            odd.append(el)
            continue
        el.tiny = el.w < TINY_WIDTH_EM * body
        images.append(el)

    background: list[_El] = []
    text_els = [e for e in normal if e.kind == "line"]
    for im in images:
        covered = 0
        for t in text_els:
            if im.x0 <= t.cx <= im.x1 and im.y0 <= t.cy <= im.y1:
                covered += 1
                if covered >= 2:
                    break
        (background if covered >= 2 else normal).append(im)
    return normal, background, odd


# --------------------------------------------------------------------------- intervals / gutters

def _merge_intervals(ivs: list[list[float]], min_gap: float) -> list[list[float]]:
    """Merge [x0, x1, count] intervals whose gap is smaller than min_gap."""
    if not ivs:
        return []
    ivs = sorted(ivs, key=lambda v: (v[0], v[1]))
    out = [list(ivs[0])]
    for x0, x1, c in ivs[1:]:
        last = out[-1]
        if x0 - last[1] < min_gap:
            last[1] = max(last[1], x1)
            last[2] += c
        else:
            out.append([x0, x1, c])
    return out


def _intervals(els: list[_El], min_gap: float) -> list[list[float]]:
    return _merge_intervals([[e.x0, e.x1, 1] for e in els if not e.tiny], min_gap)


def _gaps(ivs: list[list[float]]) -> list[tuple[float, float]]:
    return [(ivs[i][1], ivs[i + 1][0]) for i in range(len(ivs) - 1)]


def _gaps_survive(gaps: list[tuple[float, float]], union_gaps: list[tuple[float, float]]) -> bool:
    for g0, g1 in gaps:
        if not any(u0 < g1 and u1 > g0 for u0, u1 in union_gaps):
            return False
    return True


# --------------------------------------------------------------------------- slabs

def _build_slabs(els: list[_El]) -> list[_Slab]:
    order = sorted(els, key=lambda e: (e.core()[0], e.x0, e.idx))
    slabs: list[_Slab] = []
    cur: list[_El] = []
    cur_end = -math.inf
    for e in order:
        c0, c1 = e.core()
        if cur and c0 < cur_end:
            cur.append(e)
            cur_end = max(cur_end, c1)
        else:
            if cur:
                slabs.append(_Slab(cur))
            cur = [e]
            cur_end = c1
    if cur:
        slabs.append(_Slab(cur))
    return slabs


def _hidden_gutter_split(slab: _Slab, ctx: _Ctx) -> list[_Slab]:
    """Split out the few elements that cross an otherwise clean gutter."""
    big = [e for e in slab.els if not e.tiny]
    if len(big) < HIDDEN_GUTTER_MIN_ELEMENTS or len(_intervals(slab.els, ctx.min_gutter)) > 1:
        return [slab]
    # Coverage sweep: find x-ranges covered by at most HIDDEN_GUTTER_MAX_CROSSERS elements.
    events: list[tuple[float, int]] = []
    for e in big:
        events.append((e.x0, 1))
        events.append((e.x1, -1))
    events.sort()
    lo = min(e.x0 for e in big)
    hi = max(e.x1 for e in big)
    best: Optional[tuple[float, float]] = None
    cov = 0
    run_start: Optional[float] = None
    for i, (x, d) in enumerate(events):
        cov += d
        nxt = events[i + 1][0] if i + 1 < len(events) else hi
        if lo < x < hi and cov <= HIDDEN_GUTTER_MAX_CROSSERS:
            if run_start is None:
                run_start = x
            end = nxt
            if end - run_start >= ctx.min_gutter and (best is None or end - run_start > best[1] - best[0]):
                best = (run_start, end)
        elif cov > HIDDEN_GUTTER_MAX_CROSSERS:
            run_start = None
    if best is None:
        return [slab]
    g0, g1 = best
    crossers = [e for e in big if e.x0 < g1 and e.x1 > g0]
    left = [e for e in big if e.x1 <= g0]
    right = [e for e in big if e.x0 >= g1]
    if (not crossers or len(crossers) > HIDDEN_GUTTER_MAX_CROSSERS or len(crossers) * 5 > len(big)
            or len(left) < HIDDEN_GUTTER_SIDE_ELEMENTS or len(right) < HIDDEN_GUTTER_SIDE_ELEMENTS):
        return [slab]
    crossers.sort(key=lambda e: (e.cy, e.x0, e.idx))
    cross_ids = {id(e) for e in crossers}
    segments: list[list[_El]] = [[] for _ in range(len(crossers) + 1)]
    for e in slab.els:
        if id(e) in cross_ids:
            continue
        k = sum(1 for c in crossers if e.cy > c.cy)
        segments[k].append(e)
    out: list[_Slab] = []
    for k in range(len(crossers) + 1):
        if segments[k]:
            out.append(_Slab(segments[k]))
        if k < len(crossers):
            out.append(_Slab([crossers[k]]))
    return out


def _mark_footnote_zone(slabs: list[_Slab], ctx: _Ctx, page_height: float) -> None:
    def small(s: _Slab) -> bool:
        return all(e.kind == "line" and 0 < e.size <= FOOTNOTE_SIZE_RATIO * ctx.body for e in s.els)

    k = len(slabs)
    while k > 0 and small(slabs[k - 1]):
        k -= 1
    if k == 0 or k == len(slabs):
        return
    zone_top = slabs[k].y0
    if _finite(page_height) and page_height > 0 and zone_top < FOOTNOTE_MIN_TOP * page_height:
        return
    if zone_top - slabs[k - 1].y1 < FOOTNOTE_MIN_GAP_LH * ctx.line_h:
        return
    slabs[k].hard = True
    for s in slabs[k:]:
        s.footnote = True


# --------------------------------------------------------------------------- bands

def _build_bands(slabs: list[_Slab], ctx: _Ctx) -> list[_Band]:
    bands: list[_Band] = []
    cur: Optional[_Band] = None
    for s in slabs:
        s_iv = _intervals(s.els, ctx.min_gutter)
        if cur is not None and not s.hard:
            union = _merge_intervals([list(v) for v in cur.intervals] + [list(v) for v in s_iv], ctx.min_gutter)
            ug = _gaps(union)
            if _gaps_survive(_gaps(cur.intervals), ug) and _gaps_survive(_gaps(s_iv), ug):
                cur.slabs.append(s)
                cur.intervals = union
                continue
        cur = _Band([s], hard=s.hard, intervals=s_iv)
        bands.append(cur)
    return bands


def _split_image_grid(band: _Band, ctx: _Ctx) -> list[_Band]:
    if len(band.intervals) < 2 or len(band.slabs) < 2:
        return [band]
    imgs = [e for e in band.els if e.kind == "image" and not e.tiny]
    if len(imgs) < 2:
        return [band]
    bounds = [iv[1] for iv in band.intervals[:-1]]
    cols = {sum(1 for b in bounds if im.cx > b) for im in imgs}
    if len(cols) < 2:
        return [band]
    out: list[_Band] = [_Band([band.slabs[0]], hard=band.hard)]
    bottom = band.slabs[0].y1
    for s in band.slabs[1:]:
        if s.y0 - bottom >= GRID_GAP_LH * ctx.line_h:
            out.append(_Band([s], hard=True))
        else:
            out[-1].slabs.append(s)
        bottom = max(bottom, s.y1)
    for b in out:
        b.intervals = _intervals(b.els, ctx.min_gutter)
    return out


def _validate_columns(band: _Band, ctx: _Ctx) -> None:
    """Drop gutters whose neighbouring columns are too narrow or too sparse."""
    cols = [list(v) for v in _intervals(band.els, ctx.min_gutter)]
    while len(cols) > 1:
        bad = [i for i, c in enumerate(cols)
               if c[1] - c[0] < ctx.min_col_width or c[2] < MIN_COL_ELEMENTS]
        if not bad:
            break
        # merge the weakest column into its nearer neighbour
        i = min(bad, key=lambda j: (cols[j][2], cols[j][1] - cols[j][0], j))
        gap_l = cols[i][0] - cols[i - 1][1] if i > 0 else math.inf
        gap_r = cols[i + 1][0] - cols[i][1] if i + 1 < len(cols) else math.inf
        j = i - 1 if gap_l <= gap_r else i + 1
        a, b = sorted((i, j))
        merged = [min(cols[a][0], cols[b][0]), max(cols[a][1], cols[b][1]), cols[a][2] + cols[b][2]]
        cols[a:b + 1] = [merged]
    band.columns = cols if cols else [[0.0, ctx.page_width, 0]]


def _peel_centered(band: _Band, ctx: _Ctx) -> list[_Band]:
    """Move a lone centred top/bottom slab of a multi-column band into its own band."""
    if len(band.columns) < 2 or len(band.slabs) < 2:
        return [band]
    x0 = band.columns[0][0]
    x1 = band.columns[-1][1]
    width = x1 - x0
    tol = max(CENTER_TOL_FRAC * width, 0.5 * ctx.body)

    def centred(s: _Slab) -> bool:
        if len(s.els) != 1:
            return False
        e = s.els[0]
        if abs(e.cx - (x0 + x1) / 2) > tol:
            return False
        for c in band.columns:
            if c[0] - 1 <= e.cx <= c[1] + 1:
                return e.x0 - c[0] > ctx.body and c[1] - e.x1 > ctx.body
        return True

    top: list[_Slab] = []
    bottom: list[_Slab] = []
    slabs = list(band.slabs)
    while len(slabs) > 1 and centred(slabs[0]):
        top.append(slabs.pop(0))
    while len(slabs) > 1 and centred(slabs[-1]):
        bottom.insert(0, slabs.pop())
    if not top and not bottom:
        return [band]
    out: list[_Band] = []
    if top:
        out.append(_Band(top, hard=band.hard))
    mid = _Band(slabs, hard=band.hard and not top)
    out.append(mid)
    if bottom:
        out.append(_Band(bottom))
    for b in out:
        _validate_columns(b, ctx)
    return out


def _merge_single_column(bands: list[_Band]) -> list[_Band]:
    out: list[_Band] = []
    for b in bands:
        if out and not b.hard and len(b.columns) == 1 and len(out[-1].columns) == 1:
            prev = out[-1]
            prev.slabs.extend(b.slabs)
            prev.columns = [[min(prev.columns[0][0], b.columns[0][0]),
                             max(prev.columns[0][1], b.columns[0][1]),
                             prev.columns[0][2] + b.columns[0][2]]]
        else:
            out.append(b)
    return out


# --------------------------------------------------------------------------- ordering

def _order_column(els: list[_El]) -> list[_El]:
    """Visual rows inside one column: top to bottom, left to right within a row."""
    order = sorted(els, key=lambda e: (e.y0, e.x0, e.idx))
    rows: list[list] = []   # [core0, core1, ref_height, elements]
    for e in order:
        c0, c1 = e.core()
        placed = False
        for row in rows[-3:]:
            h_ref = row[2]
            ratio = max(e.h, h_ref) / max(min(e.h, h_ref), 1e-6)
            if c0 < row[1] and c1 > row[0] and ratio < ROW_HEIGHT_RATIO:
                row[0] = min(row[0], c0)
                row[1] = max(row[1], c1)
                row[3].append(e)
                placed = True
                break
        if not placed:
            rows.append([c0, c1, e.h, [e]])
    out: list[_El] = []
    for row in rows:
        out.extend(sorted(row[3], key=lambda e: (e.x0, e.y0, e.idx)))
    return out


def _band_reading(band: _Band) -> list[tuple[int, list[_El], bool]]:
    """Columns of a band in reading order as (geometric column index, elements, is_sidebar)."""
    cols = band.columns
    n = len(cols)
    buckets: list[list[_El]] = [[] for _ in range(n)]
    bounds = [(cols[i][1] + cols[i + 1][0]) / 2 for i in range(n - 1)]
    for e in band.els:
        k = 0
        while k < len(bounds) and e.cx > bounds[k]:
            k += 1
        buckets[k].append(e)
    order = list(range(n))
    side: list[int] = []
    if n > 1:
        widths = [c[1] - c[0] for c in cols]
        widest = max(widths)
        side = [i for i in range(n) if widths[i] < SIDEBAR_RATIO * widest]
        order = [i for i in range(n) if i not in side] + side
    return [(i, _order_column(buckets[i]), i in side) for i in order if buckets[i]]


def _item(e: _El, page_index: int, region: int, column: int, count: int, role: str = "main") -> ReadingItem:
    return ReadingItem(kind="line" if e.kind == "line" else "image", page_index=page_index,
                       line=e.line, image=e.image, region_id=region, column=column, column_count=count,
                       region_role=role)


def _page_bands(normal: list[_El], ctx: _Ctx, page_height: float) -> list[_Band]:
    slabs: list[_Slab] = []
    for s in _build_slabs(normal):
        slabs.extend(_hidden_gutter_split(s, ctx))
    slabs.sort(key=lambda s: (s.y0, min(e.x0 for e in s.els)))
    _mark_footnote_zone(slabs, ctx, page_height)
    bands: list[_Band] = []
    for b in _build_bands(slabs, ctx):
        bands.extend(_split_image_grid(b, ctx))
    final: list[_Band] = []
    for b in bands:
        _validate_columns(b, ctx)
        final.extend(_peel_centered(b, ctx))
    return _merge_single_column(final)


def _fallback(page: Page) -> list[tuple[int, ReadingItem]]:
    raw = [ReadingItem(kind="line", page_index=page.index, line=l) for l in page.lines]
    raw += [ReadingItem(kind="image", page_index=page.index, image=im) for im in page.images]
    return sorted(((i, it) for i, it in enumerate(raw)), key=lambda p: _safe_key(p[1], p[0]))


def reading_order(doc: Document) -> list[ReadingItem]:
    items: list[ReadingItem] = []
    region = -1
    for page in doc.pages:
        try:
            page_items = _page_reading_order(page, region)
        except Exception:  # noqa: BLE001 - never fail the conversion on odd geometry
            page_items = []
            if page.lines or page.images:
                region += 1
                page_items = [ReadingItem(kind=it.kind, page_index=page.index, line=it.line, image=it.image,
                                          region_id=region, region_role="main") for _, it in _fallback(page)]
        if page_items:
            region = page_items[-1].region_id
        items.extend(page_items)
    return items


def _page_reading_order(page: Page, last_region: int) -> list[ReadingItem]:
    region = last_region
    body, line_h = _body_metrics([l for l in page.lines if _finite(l.bbox.y0, l.bbox.y1)])
    normal, background, odd = _classify(page, body)
    pw = page.width if _finite(page.width) and page.width > 0 else max([e.x1 for e in normal] + [1.0])
    ctx = _Ctx(page_width=pw, body=body, line_h=line_h,
               min_gutter=max(MIN_GUTTER_PT, MIN_GUTTER_EM * body),
               min_col_width=max(MIN_COL_WIDTH_EM * body, MIN_COL_WIDTH_FRAC * pw))
    out: list[ReadingItem] = []

    if background:
        region += 1
        for e in sorted(background, key=lambda e: (e.y0, e.x0, e.idx)):
            out.append(_item(e, page.index, region, 0, 1, "odd"))

    if normal:
        for band in _page_bands(normal, ctx, page.height):
            count = len(band.columns)
            footnote = all(s.footnote for s in band.slabs)
            for col, els, sidebar in _band_reading(band):
                region += 1
                role = "footnote" if footnote else ("sidebar" if sidebar else "main")
                out.extend(_item(e, page.index, region, col if count > 1 else 0, count, role) for e in els)

    if odd:
        region += 1
        keyed = sorted(odd, key=lambda e: (e.y0 if _finite(e.y0) else math.inf,
                                           e.x0 if _finite(e.x0) else math.inf, e.idx))
        out.extend(_item(e, page.index, region, 0, 1, "odd") for e in keyed)
    return out
