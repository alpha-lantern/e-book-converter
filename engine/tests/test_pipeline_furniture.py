"""Furniture stage (v2): running headers/footers and page numbers."""
from codex_engine.pipeline.furniture import strip_furniture
from codex_engine.pipeline.ir import BBox, Document, ImageRef, Line, Page, Span

W, H = 420.0, 595.0


def L(text, y, page, x=50.0, size=11.0, bold=False):
    width = max(5.0, len(text) * size * 0.5)
    bbox = BBox(x, y, x + width, y + size * 1.2)
    return Line(spans=(Span(text, bbox, size, bold=bold),), bbox=bbox, page_index=page)


def body(page, n=6, start=120.0):
    return [L(f"Body line {k} of page {page} with ordinary prose text.", start + k * 15, page) for k in range(n)]


def make_doc(per_page_extra):
    pages = []
    for i, extra in enumerate(per_page_extra):
        pages.append(Page(index=i, width=W, height=H, lines=tuple(extra(i) + body(i))))
    return Document(pages=tuple(pages))


def texts(doc):
    return [[ln.text for ln in p.lines] for p in doc.pages]


def removed(doc):
    return [(ln.page_index, ln.text) for ln in doc.removed_furniture]


def test_running_header_and_page_numbers_are_removed():
    doc = make_doc([lambda i: [L("The Household Ledger · Notes", 25, i), L(str(i + 1), 560, i, x=205)]] * 4)
    out = strip_furniture(doc)
    assert all(not any("Ledger" in t or t.isdigit() for t in page) for page in texts(out))
    assert removed(out)[:2] == [(0, "The Household Ledger · Notes"), (0, "1")]
    assert len(out.removed_furniture) == 8
    # Input is not mutated.
    assert len(doc.pages[0].lines) == 8 and doc.removed_furniture == ()


def test_header_with_changing_number_is_one_group():
    doc = make_doc([lambda i: [L(f"Chapter notes — {i + 7}", 25, i)]] * 3)
    assert len(strip_furniture(doc).removed_furniture) == 3


def test_alternating_left_right_headers():
    def extra(i):
        if i % 2 == 0:
            return [L("A Book Title", 25, i, x=50)]
        return [L("Chapter One: Beginnings", 25, i, x=260)]
    doc = make_doc([extra] * 6)
    out = strip_furniture(doc)
    assert len(out.removed_furniture) == 6
    assert not any("Book Title" in t or "Beginnings" in t for page in texts(out) for t in page)


def test_alternating_header_only_on_one_parity_of_a_long_doc():
    # Odd pages carry the chapter head, even pages carry nothing: still a running head.
    doc = make_doc([lambda i: [L("Chapter One: Beginnings", 25, i)] if i % 2 else []] * 8)
    assert len(strip_furniture(doc).removed_furniture) == 4


def test_page_number_variants():
    variants = ["- 3 -", "Page 4", "Página 5", "6 / 40", "vii", "[8]", "9 de 40"]
    doc = make_doc([lambda i, v=v: [L(v, 560, i, x=200)] for v in variants])
    doc = Document(pages=tuple(Page(index=i, width=W, height=H, lines=tuple([L(v, 560, i, x=200)] + body(i)))
                               for i, v in enumerate(variants)))
    out = strip_furniture(doc)
    assert sorted(t for _, t in removed(out)) == sorted(variants)


def test_page_number_in_top_band():
    doc = make_doc([lambda i: [L(str(i + 10), 20, i, x=380)]] * 3)
    assert len(strip_furniture(doc).removed_furniture) == 3


def test_title_on_first_page_in_top_band_survives():
    def extra(i):
        out = [L("Field Notes", 25, i, size=8)]
        if i == 0:
            out.append(L("Field Notes", 40, i, size=24, bold=True))   # big title, also in the band
        return out
    doc = make_doc([extra] * 3)
    out = strip_furniture(doc)
    assert "Field Notes" in texts(out)[0]
    assert len(out.removed_furniture) == 3


def test_chapter_titles_and_body_near_margins_survive():
    def extra(i):
        return [L(f"Chapter {i + 1}", 30, i, size=20, bold=True), L(f"The {['first', 'second', 'third'][i]} page ends near its bottom edge.", 540, i)]
    doc = make_doc([extra] * 3)
    out = strip_furniture(doc)
    assert out.removed_furniture == ()
    assert out is doc or texts(out) == texts(doc)


def test_text_repeated_on_few_pages_survives():
    # A heading that happens to open 2 of 6 pages at the top is content, not a running head.
    doc = make_doc([lambda i: [L("Ingredients:", 25, i, bold=True)] if i in (1, 4) else []] * 6)
    assert strip_furniture(doc).removed_furniture == ()


def test_body_text_ending_with_number_is_kept():
    doc = make_doc([lambda i: [L("Mix the flour with 2", 560, i)]] * 1 + [lambda i: []] * 2)
    assert strip_furniture(doc).removed_furniture == ()


def test_single_page_document_only_loses_page_numbers():
    doc = Document(pages=(Page(index=0, width=W, height=H,
                               lines=tuple([L("Recipe Card", 25, 0), L("12", 560, 0, x=205), L("Page 12", 570, 0)]
                                           + body(0))),))
    out = strip_furniture(doc)
    assert removed(out) == [(0, "12")]
    assert "Recipe Card" in texts(out)[0] and "Page 12" in texts(out)[0]


def test_numbered_list_marker_is_not_a_page_number():
    doc = make_doc([lambda i: [L("12.", 560, i)]] * 1)
    assert strip_furniture(doc).removed_furniture == ()


def test_repeated_logo_in_band_is_dropped():
    logo = ImageRef("x", BBox(20, 10, 80, 40), 0, data=b"logo-bytes")
    photo = ImageRef("y", BBox(50, 200, 350, 400), 0, data=b"photo")
    pages = tuple(Page(index=i, width=W, height=H, lines=tuple(body(i)),
                       images=(ImageRef(f"p{i + 1}-img1", logo.bbox, i, logo.data),
                               ImageRef(f"p{i + 1}-img2", photo.bbox, i, photo.data + bytes([i]))))
                  for i in range(3))
    out = strip_furniture(Document(pages=pages))
    assert [[im.image_id for im in p.images] for p in out.pages] == [["p1-img2"], ["p2-img2"], ["p3-img2"]]


def test_empty_document():
    doc = Document(pages=())
    assert strip_furniture(doc) == doc
