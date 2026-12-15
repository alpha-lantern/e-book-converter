"""Unit tests for the v2 layout stage (reading order, columns, regions)."""
import math
import time
from pathlib import Path

from codex_engine.pipeline import extract, furniture, layout
from codex_engine.pipeline.ir import BBox, Document, ImageRef, Line, Page, Span

PW, PH = 600.0, 800.0
LH = 14.0          # line pitch
SIZE = 10.0        # body font size

GOLD = Path(__file__).resolve().parents[1] / "gold" / "pdfs"


def mkline(text, x0, y0, x1=None, size=SIZE, page=0, h=None):
    h = h if h is not None else size * 1.2
    x1 = x1 if x1 is not None else x0 + max(len(text), 1) * size * 0.5
    b = BBox(x0, y0, x1, y0 + h)
    return Line(spans=(Span(text, b, size),), bbox=b, page_index=page)


def mkimage(image_id, x0, y0, x1, y1, page=0):
    return ImageRef(image_id=image_id, bbox=BBox(x0, y0, x1, y1), page_index=page, data=b"x")


def column(tag, x0, x1, y0, n, page=0):
    """n full lines of a column, text 'tag1', 'tag2', ..."""
    return [mkline(f"{tag}{i + 1}", x0, y0 + i * LH, x1, page=page) for i in range(n)]


def doc(*pages):
    return Document(pages=tuple(pages))


def page(lines=(), images=(), index=0, width=PW, height=PH):
    return Page(index=index, width=width, height=height, lines=tuple(lines), images=tuple(images))


def labels(items):
    return [it.line.text if it.line is not None else it.image.image_id for it in items]


def regions_by_label(items):
    return {lab: (it.region_id, it.column, it.column_count) for lab, it in zip(labels(items), items)}


# --------------------------------------------------------------------------- basic layouts

def test_single_column():
    lines = column("a", 50, 550, 50, 10)
    items = layout.reading_order(doc(page(reversed(lines))))
    assert labels(items) == [f"a{i}" for i in range(1, 11)]
    assert {it.region_id for it in items} == {0}
    assert all(it.column == 0 and it.column_count == 1 for it in items)


def test_two_columns_aligned_baselines():
    left = column("L", 50, 290, 50, 12)
    right = column("R", 310, 550, 50, 12)
    # interleave as an extractor would emit them (row by row)
    lines = [ln for pair in zip(left, right) for ln in pair]
    items = layout.reading_order(doc(page(lines)))
    assert labels(items) == [f"L{i}" for i in range(1, 13)] + [f"R{i}" for i in range(1, 13)]
    r = regions_by_label(items)
    assert r["L1"][1:] == (0, 2) and r["R1"][1:] == (1, 2)
    assert r["L12"][0] == r["L1"][0] and r["R1"][0] == r["L1"][0] + 1


def test_two_columns_unaligned_baselines():
    left = column("L", 50, 290, 50, 12)
    right = column("R", 310, 550, 50 + LH * 0.45, 12)
    items = layout.reading_order(doc(page(right + left)))
    assert labels(items) == [f"L{i}" for i in range(1, 13)] + [f"R{i}" for i in range(1, 13)]


def test_three_columns():
    cols = [column("A", 50, 210, 60, 10), column("B", 225, 385, 60, 10), column("C", 400, 560, 60, 10)]
    lines = [ln for row in zip(*cols) for ln in row]
    items = layout.reading_order(doc(page(lines)))
    assert labels(items) == [f"{c}{i}" for c in "ABC" for i in range(1, 11)]
    assert {it.column_count for it in items} == {3}
    assert [it.column for it in items[::10]] == [0, 1, 2]
    assert len({it.region_id for it in items}) == 3


def test_unequal_columns():
    left = column("L", 50, 220, 50, 10)          # 170 pt wide
    right = column("R", 240, 550, 50, 10)        # 310 pt wide (ratio 0.55: not a sidebar)
    items = layout.reading_order(doc(page(right + left)))
    assert labels(items) == [f"L{i}" for i in range(1, 11)] + [f"R{i}" for i in range(1, 11)]


def test_mixed_layout_title_columns_image_columns():
    title = mkline("Title", 120, 40, 480, size=24, h=30)
    top_l = column("a", 50, 290, 90, 6)
    top_r = column("b", 310, 550, 90, 6)
    image = mkimage("fig", 50, 190, 550, 330)
    caption = mkline("Caption", 150, 335, 450, size=9)
    bot_l = column("c", 50, 290, 360, 6)
    bot_r = column("d", 310, 550, 360, 6)
    lines = [title, caption] + [l for p in zip(top_l, top_r) for l in p] + [l for p in zip(bot_l, bot_r) for l in p]
    items = layout.reading_order(doc(page(lines, [image])))
    assert labels(items) == (["Title"] + [f"a{i}" for i in range(1, 7)] + [f"b{i}" for i in range(1, 7)]
                             + ["fig", "Caption"] + [f"c{i}" for i in range(1, 7)] + [f"d{i}" for i in range(1, 7)])
    r = regions_by_label(items)
    assert r["Title"][2] == 1 and r["fig"][2] == 1 and r["a1"][2] == 2
    assert r["fig"][0] == r["Caption"][0]                    # spanning figure + caption share a band
    ids = [it.region_id for it in items]
    assert ids == sorted(ids)
    assert len(set(ids)) == 6                                 # title, a, b, figure, c, d


def test_image_inside_a_column_is_ordered_by_position():
    left = column("L", 50, 290, 50, 4) + column("M", 50, 290, 50 + 4 * LH + 110, 4)
    img = mkimage("pic", 50, 50 + 4 * LH + 5, 290, 50 + 4 * LH + 105)
    right = column("R", 310, 550, 50, 15)
    items = layout.reading_order(doc(page(left + right, [img])))
    assert labels(items) == ([f"L{i}" for i in range(1, 5)] + ["pic"] + [f"M{i}" for i in range(1, 5)]
                             + [f"R{i}" for i in range(1, 16)])
    assert regions_by_label(items)["pic"][1:] == (0, 2)


def test_sidebar_read_after_main_column():
    side = [mkline(f"S{i + 1}", 50, 100 + i * LH, 160, size=9) for i in range(5)]   # 110 pt wide
    main = column("M", 200, 550, 50, 15)                                             # 350 pt wide
    items = layout.reading_order(doc(page(side + main)))
    assert labels(items) == [f"M{i}" for i in range(1, 16)] + [f"S{i}" for i in range(1, 6)]
    r = regions_by_label(items)
    assert r["S1"][1:] == (0, 2) and r["M1"][1:] == (1, 2)
    assert r["S1"][0] > r["M15"][0]


def test_lone_centered_line_single_column():
    lines = [mkline("Chapter One", 260, 60, 340)] + column("p", 50, 550, 100, 5)
    items = layout.reading_order(doc(page(lines[::-1])))
    assert labels(items) == ["Chapter One"] + [f"p{i}" for i in range(1, 6)]
    assert {it.region_id for it in items} == {0}


def test_centered_title_above_three_columns_is_not_read_as_middle_column():
    title = mkline("Intro", 280, 30, 320, size=16, h=20)     # fits inside the middle column
    cols = [column("A", 50, 210, 60, 8), column("B", 225, 385, 60, 8), column("C", 400, 560, 60, 8)]
    items = layout.reading_order(doc(page([title] + [l for c in cols for l in c])))
    assert labels(items)[0] == "Intro"
    assert labels(items)[1:] == [f"{c}{i}" for c in "ABC" for i in range(1, 9)]


def test_hanging_list_markers_stay_in_their_rows():
    lines = []
    for i in range(4):
        y = 50 + i * LH
        lines.append(mkline("•", 50, y, 55))
        lines.append(mkline(f"item{i + 1} text that is long enough", 72, y, 400))
    items = layout.reading_order(doc(page(lines)))
    assert labels(items) == [x for i in range(4) for x in ("•", f"item{i + 1} text that is long enough")]
    assert {it.column_count for it in items} == {1}


def test_toc_with_page_number_column_reads_row_by_row():
    lines = []
    for i in range(6):
        y = 50 + i * LH
        lines.append(mkline(f"Chapter {i + 1}", 50, y, 200))
        lines.append(mkline(str(10 * (i + 1)), 520, y, 540))
    items = layout.reading_order(doc(page(lines)))
    assert labels(items)[:4] == ["Chapter 1", "10", "Chapter 2", "20"]


def test_footnotes_after_both_columns():
    left = column("L", 50, 290, 50, 20)
    right = column("R", 310, 550, 50, 20)
    notes = [mkline(f"note{i + 1}", 50, 700 + i * 10, 200, size=7, h=8) for i in range(2)]
    items = layout.reading_order(doc(page(notes + left + right)))
    assert labels(items)[-2:] == ["note1", "note2"]
    r = regions_by_label(items)
    assert r["note1"][0] > r["R20"][0]


def test_image_grid_reads_row_by_row():
    imgs = [mkimage("i1", 50, 50, 290, 200), mkimage("i2", 310, 50, 550, 200),
            mkimage("i3", 50, 260, 290, 410), mkimage("i4", 310, 260, 550, 410)]
    caps = [mkline("c1", 50, 205, 250), mkline("c2", 310, 205, 500),
            mkline("c3", 50, 415, 250), mkline("c4", 310, 415, 500)]
    items = layout.reading_order(doc(page(caps, imgs)))
    assert labels(items) == ["i1", "c1", "i2", "c2", "i3", "c3", "i4", "c4"]


def test_regions_increase_across_pages():
    p0 = page(column("a", 50, 550, 50, 3), index=0)
    p1 = page([mkline("b1", 50, 50, 550, page=1)], index=1)
    items = layout.reading_order(doc(p0, p1))
    assert [it.region_id for it in items] == [0, 0, 0, 1]
    assert [it.page_index for it in items] == [0, 0, 0, 1]


# --------------------------------------------------------------------------- robustness

def test_empty_pages():
    assert layout.reading_order(doc(page(), page(index=1))) == []
    assert layout.reading_order(Document(pages=())) == []


def test_line_spanning_the_gutter_is_treated_as_full_width():
    left = column("L", 50, 290, 50, 6)
    right = column("R", 310, 550, 50, 6)
    merged = mkline("merged", 50, 50 + 6 * LH, 550)          # extractor glued both columns
    left2 = column("l", 50, 290, 50 + 7 * LH, 6)
    right2 = column("r", 310, 550, 50 + 7 * LH, 6)
    items = layout.reading_order(doc(page(left + right + [merged] + left2 + right2)))
    labs = labels(items)
    assert labs.index("merged") == 12
    assert labs[:6] == [f"L{i}" for i in range(1, 7)] and labs[-6:] == [f"r{i}" for i in range(1, 7)]
    assert len(items) == 25


def test_garbage_and_rotated_text_do_not_crash():
    nan = float("nan")
    bad = Line(spans=(Span("bad", BBox(nan, 0, 10, 10), SIZE),), bbox=BBox(nan, 0, 10, 10), page_index=0)
    inf = Line(spans=(Span("inf", BBox(0, math.inf, 10, 10), SIZE),), bbox=BBox(0, math.inf, 10, 10),
               page_index=0)
    rotated = mkline("VERTICAL TEXT", 20, 100, 32, h=200)
    body = column("p", 50, 550, 50, 5)
    items = layout.reading_order(doc(page([bad, rotated, inf] + body)))
    labs = labels(items)
    assert labs[:5] == [f"p{i}" for i in range(1, 6)]
    assert set(labs[5:]) == {"bad", "inf", "VERTICAL TEXT"}
    weird = layout.reading_order(doc(page([bad], width=nan, height=-1)))
    assert labels(weird) == ["bad"]


def test_background_image_does_not_break_columns():
    bg = mkimage("bg", 0, 0, PW, PH)
    left = column("L", 50, 290, 50, 8)
    right = column("R", 310, 550, 50, 8)
    items = layout.reading_order(doc(page(left + right, [bg])))
    assert labels(items) == ["bg"] + [f"L{i}" for i in range(1, 9)] + [f"R{i}" for i in range(1, 9)]


def test_inputs_are_not_mutated_and_output_is_deterministic():
    left = column("L", 50, 290, 50, 8)
    right = column("R", 310, 550, 50, 8)
    d = doc(page(left + right))
    a = layout.reading_order(d)
    b = layout.reading_order(d)
    assert a == b
    assert d.pages[0].lines == tuple(left + right)


def test_thousand_lines_are_fast():
    cols = [column(f"c{k}-", 50 + k * 170, 200 + k * 170, 20, 334) for k in range(3)]
    lines = [l for c in cols for l in c][:1000]
    d = doc(page(lines, height=20 + 340 * LH))
    start = time.perf_counter()
    items = layout.reading_order(d)
    assert time.perf_counter() - start < 1.0
    assert len(items) == 1000


# --------------------------------------------------------------------------- integration

def test_gold_two_column_reading_order():
    d = furniture.strip_furniture(extract.extract_document(GOLD / "b_two_column.pdf"))
    items = layout.reading_order(d)
    labs = [it.line.text.strip() for it in items if it.line is not None]
    assert len(items) == sum(len(p.lines) + len(p.images) for p in d.pages)
    # the full-width title comes first and is single-column
    assert items[0].column_count == 1
    # page 0: the whole left column precedes the whole right column
    p0 = [it for it in items if it.page_index == 0 and it.column_count == 2]
    cols = [it.column for it in p0]
    assert cols == sorted(cols) and set(cols) == {0, 1}
    # the left column's last line is followed by the right column's first line
    first_right = next(i for i, it in enumerate(items) if it.page_index == 0 and it.column == 1)
    assert items[first_right - 1].bbox.y0 > items[first_right].bbox.y0
    ids = [it.region_id for it in items]
    assert ids == sorted(ids)
    assert items[-1].page_index == 1 and len(set(ids)) >= 5
    assert labs  # sanity


# --------------------------------------------------------------------------- region roles

def _roles(items):
    return {lab: it.region_role for lab, it in zip(labels(items), items)}


def test_region_role_main_for_plain_columns():
    left = column("L", 50, 290, 50, 6)
    right = column("R", 310, 550, 50, 6)
    items = layout.reading_order(doc(page(left + right)))
    assert {it.region_role for it in items} == {"main"}


def test_region_role_sidebar():
    side = [mkline(f"S{i + 1}", 50, 100 + i * LH, 160, size=9) for i in range(5)]
    main = column("M", 200, 550, 50, 15)
    roles = _roles(layout.reading_order(doc(page(side + main))))
    assert {roles[f"M{i}"] for i in range(1, 16)} == {"main"}
    assert {roles[f"S{i}"] for i in range(1, 6)} == {"sidebar"}


def test_region_role_footnote():
    body = column("p", 50, 550, 50, 20)
    notes = [mkline(f"note{i + 1}", 50, 700 + i * 10, 200, size=7, h=8) for i in range(2)]
    roles = _roles(layout.reading_order(doc(page(body + notes))))
    assert roles["note1"] == roles["note2"] == "footnote"
    assert {roles[f"p{i}"] for i in range(1, 21)} == {"main"}


def test_region_role_odd_for_background_and_rotated():
    bg = mkimage("bg", 0, 0, PW, PH)
    rotated = mkline("VERTICAL TEXT", 20, 100, 32, h=200)
    body = column("p", 50, 550, 50, 4)
    roles = _roles(layout.reading_order(doc(page(body + [rotated], [bg]))))
    assert roles["bg"] == "odd" and roles["VERTICAL TEXT"] == "odd"
    assert {roles[f"p{i}"] for i in range(1, 5)} == {"main"}


def test_fallback_path_uses_main_role(monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(layout, "_page_bands", boom)
    items = layout.reading_order(doc(page(column("p", 50, 550, 50, 3)[::-1])))
    assert labels(items) == ["p1", "p2", "p3"]
    assert {it.region_role for it in items} == {"main"}
    assert {it.region_id for it in items} == {0}
