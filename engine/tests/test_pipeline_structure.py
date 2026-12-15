"""Unit tests for the v2 structure stage, using hand-built ReadingItem sequences."""
from codex_engine.pipeline.ir import BBox, BlockKind, Document, ImageRef, Line, ReadingItem, Span
from codex_engine.pipeline.structure import build_blocks

BODY = 11.0
PITCH = 15.0        # baseline-to-baseline at body size (bbox height 15, i.e. no white space)
LEFT = 50.0
RIGHT = 360.0
DOC = Document(pages=())


class Page:
    """Small builder that stacks lines top to bottom like a typesetter would."""

    def __init__(self, page: int = 0, region: int = 0, y: float = 60.0, column: int = 0, column_count: int = 1,
                 role: str = "main"):
        self.page, self.region, self.y = page, region, y
        self.meta = dict(column=column, column_count=column_count, region_role=role)
        self.items: list[ReadingItem] = []

    def line(self, text, size=BODY, bold=False, italic=False, x0=LEFT, x1=None, gap=0.0, spans=None,
             same_row=False):
        if not same_row:
            self.y += gap
        h = size * 15.0 / 11.0
        if x1 is None:
            x1 = min(RIGHT, x0 + len(text) * size * 0.5)
        bbox = BBox(x0, self.y, x1, self.y + h)
        if spans is None:
            spans = (Span(text, bbox, size, bold=bold, italic=italic),)
        else:
            spans = tuple(Span(t, bbox, size, bold=b, italic=i) for t, b, i in spans)
        self.items.append(ReadingItem(kind="line", page_index=self.page, region_id=self.region,
                                      line=Line(spans=spans, bbox=bbox, page_index=self.page), **self.meta))
        if not same_row:
            self.y += h
        return self

    def para(self, *lines, gap=6.0, **kw):
        for k, t in enumerate(lines):
            last = k == len(lines) - 1
            self.line(t, gap=gap if k == 0 else 0.0, x1=None if last else RIGHT, **kw)
        return self

    def image(self, height=100.0, gap=6.0, image_id="p1-img1"):
        self.y += gap
        bbox = BBox(LEFT, self.y, 300.0, self.y + height)
        img = ImageRef(image_id=image_id, bbox=bbox, page_index=self.page, data=b"x", width_px=200, height_px=100)
        self.items.append(ReadingItem(kind="image", page_index=self.page, image=img, region_id=self.region))
        self.y += height
        return self


FILLER = [
    "Small routines, repeated often, tend to outlast ambitious plans written",
    "in a single burst of energy. The vegetable garden produced more",
    "courgettes than anyone could reasonably eat on a quiet evening.",
]


def blocks(*pages):
    items = [it for p in pages for it in p.items]
    return build_blocks(items, DOC)


def kinds(bs):
    return [b.kind for b in bs]


# --------------------------------------------------------------------------- paragraphs

def test_lines_join_into_one_paragraph_with_single_spaces():
    bs = blocks(Page().para("The dog insisted on a walk at precisely the moment   dinner",
                            "reached the table. The children learned to sort",
                            "recycling by colour."))
    assert kinds(bs) == [BlockKind.PARAGRAPH]
    assert bs[0].text == ("The dog insisted on a walk at precisely the moment dinner reached the table. "
                          "The children learned to sort recycling by colour.")


def test_vertical_gap_splits_paragraphs():
    p = Page().para(*FILLER).para("Another paragraph starts here after a clear gap and it keeps",
                                   "going for a while.", gap=6.0)
    bs = blocks(p)
    assert kinds(bs) == [BlockKind.PARAGRAPH, BlockKind.PARAGRAPH]
    assert bs[1].text.startswith("Another paragraph")


def test_first_line_indent_splits_paragraphs_without_gap():
    p = Page()
    p.line("    First paragraph text runs across the whole column width and", x0=LEFT + 15, x1=RIGHT)
    p.line("then ends right here, well before the margin.", x1=RIGHT - 20)
    p.line("Second paragraph is indented like a book would print it and", x0=LEFT + 15, x1=RIGHT)
    p.line("continues on the next line at the margin.", x1=RIGHT - 10)
    bs = blocks(p)
    assert kinds(bs) == [BlockKind.PARAGRAPH, BlockKind.PARAGRAPH]
    assert bs[1].text.startswith("Second paragraph")


def test_short_line_with_terminal_punctuation_ends_paragraph():
    p = Page()
    p.line("The washing machine announced the end of each cycle with an", x1=RIGHT)
    p.line("cheerful tune.", x1=130)
    p.line("Next paragraph begins at the margin with no gap and no indent", x1=RIGHT)
    p.line("at all, which some layouts do.", x1=220)
    bs = blocks(p)
    assert len(bs) == 2
    assert bs[0].text.endswith("cheerful tune.")


def test_short_line_without_punctuation_does_not_end_paragraph():
    p = Page()
    p.line("A list of chores was written on the fridge door and it said", x1=RIGHT)
    p.line("that the", x1=100)
    p.line("bins go out on Tuesday.", x1=200)
    assert len(blocks(p)) == 1


def test_short_last_line_is_not_a_heading():
    p = Page().para("The laundry basket in the hallway served as a quiet signal that",
                    "the week was running", "late.")
    p.para("A simple rota on the fridge ended most arguments about whose", "turn it was.")
    bs = blocks(p)
    assert kinds(bs) == [BlockKind.PARAGRAPH, BlockKind.PARAGRAPH]
    assert bs[0].text.endswith("running late.")


def test_paragraph_continues_across_page_and_sets_page_end():
    p1 = Page(page=0, region=0).para("Planning meals in advance meant fewer late-night trips to the",
                                     "corner shop. Old paint tins")
    p1.items[-1] = ReadingItem(kind="line", page_index=0, region_id=0, line=Line(
        spans=(Span("corner shop. Old paint tins", p1.items[-1].bbox, BODY),),
        bbox=BBox(LEFT, p1.items[-1].bbox.y0, RIGHT, p1.items[-1].bbox.y1), page_index=0))  # full-width last line
    p2 = Page(page=1, region=1).para("accumulated in the shed waiting for a project that never came.", gap=0)
    p2.para("Important documents were gathered into a single folder.")
    bs = blocks(p1, p2)
    assert len(bs) == 2
    assert bs[0].text.endswith("Old paint tins accumulated in the shed waiting for a project that never came.")
    assert bs[0].page_index == 0 and bs[0].page_end == 1
    assert bs[1].page_end is None


def test_page_break_after_short_finished_line_starts_new_paragraph():
    p1 = Page(page=0, region=0).para(*FILLER[:2], "a short end.")
    p2 = Page(page=1, region=1).para("The next page opens a fresh paragraph.", gap=0)
    bs = blocks(p1, p2)
    assert len(bs) == 2 and bs[0].page_end is None


def test_full_last_line_with_period_continues_into_next_column():
    # mid-paragraph sentence end that happens to fall at the column bottom
    p1 = Page(page=0, region=0, column=0, column_count=2)
    p1.line("Visitors rarely noticed the clutter, yet it weighed on the", x1=RIGHT)
    p1.line("people who lived there in the old flat by the river bank.", x1=RIGHT - 30)
    p2 = Page(page=0, region=1, column=1, column_count=2).para("Grandmother kept a ledger.", gap=0)
    assert len(blocks(p1, p2)) == 1
    # ... but not when the next column starts with a first-line indent
    p3 = Page(page=0, region=1, column=1, column_count=2)
    p3.line("Grandmother kept a ledger of every birthday in the extended", x0=LEFT + 15, x1=RIGHT)
    p3.para(*FILLER, gap=0)
    assert len(blocks(p1, p3)) == 2


def test_no_continuation_across_band_change():
    p1 = Page(page=0, region=0, column=1, column_count=2).para("The text of the right column ends without a")
    p2 = Page(page=0, region=1, column=0, column_count=1, y=400).para("sentence end above a full-width band.", gap=0)
    assert len(blocks(p1, p2)) == 2


def test_footnote_and_sidebar_never_merge_with_body():
    body = Page(page=0, region=0).para("The body text mentions a footnote at the end of this line and")
    note = Page(page=0, region=1, role="footnote", y=500).para("1 the footnote text is small and", size=8, gap=0)
    nxt = Page(page=1, region=2).para("continues on the following page as one paragraph.", gap=0)
    bs = blocks(body, note, nxt)
    assert [b.text for b in bs] == [
        "The body text mentions a footnote at the end of this line and continues on the following page as one "
        "paragraph.",
        "1 the footnote text is small and"]
    assert bs[0].page_end == 1
    side = Page(page=0, region=1, role="sidebar", y=60).para("lowercase sidebar text that must stay apart.")
    bs = blocks(Page(page=0, region=0).para("Body text without an end"), side)
    assert len(bs) == 2


def test_table_header_row_is_not_a_heading():
    p = Page().para(*FILLER)
    p.line("x", spans=[("Item", True, False)], gap=8)
    p.items[-1] = ReadingItem(kind="line", page_index=0, region_id=0, line=Line(
        spans=(Span("Item", BBox(LEFT, p.y - 15, 80, p.y), BODY, bold=True),
               Span("Price", BBox(250, p.y - 15, 280, p.y), BODY, bold=True)),
        bbox=BBox(LEFT, p.y - 15, 280, p.y), page_index=0))
    p.line("Milk 1.20", x1=280)
    assert not [b for b in blocks(p) if b.kind == BlockKind.HEADING]


def test_lowercase_start_continues_across_column_even_after_period():
    p1 = Page(page=0, region=0, column=0, column_count=2).para("Some abbreviations end a line, e.g. the word etc.")
    p2 = Page(page=0, region=1, column=1, column_count=2).para("and the sentence goes on in the next column.", gap=0)
    bs = blocks(p1, p2)
    assert len(bs) == 1


def test_inline_markdown_is_kept_for_paragraphs():
    p = Page().line("x", spans=[("Tip: ", True, False), ("the herbs need ", False, False),
                                ("water", False, True), (" daily and more in summer.", False, False)],
                    x1=RIGHT)
    p.line("Otherwise the leaves turn yellow.", x1=250)
    bs = blocks(p)
    assert bs[0].kind == BlockKind.PARAGRAPH
    assert bs[0].text.startswith("**Tip:** the herbs need *water* daily")


# --------------------------------------------------------------------------- hyphenation

def _joined(*lines):
    p = Page().para(*lines)
    bs = blocks(p)
    assert len(bs) == 1
    return bs[0].text


def test_hyphen_before_lowercase_is_removed():
    assert _joined("The heating engineer explained that the radi-", "ator was wrong.") == \
        "The heating engineer explained that the radiator was wrong."


def test_spanish_hyphenation():
    assert "canción" in _joined("Cantaron juntos una can-", "ción muy antigua.")
    assert "ñandú" in _joined("En el campo vimos un ña-", "ndú corriendo.")
    assert "árbol" in _joined("Se sentaron bajo el ár-", "bol grande.")


def test_compound_hyphen_is_kept():
    assert "state-of-the-art" in _joined("They bought a state-of-the-", "art thermostat.")
    assert "Jean-Paul" in _joined("The neighbour, Jean-", "Paul, helped.")
    assert "COVID-19" in _joined("During the COVID-", "19 years.")


def test_mid_line_compound_untouched():
    assert "state-of-the-art thermostat" in _joined("A state-of-the-art", "thermostat was recommended.")


def test_soft_hyphen_is_removed():
    assert "maintenance" in _joined("They compared main­", "tenance contracts.")


def test_hyphen_inside_bold_markdown():
    p = Page().line("x", spans=[("Read the ", False, False), ("instruc-", True, False)], x1=RIGHT)
    p.line("x", spans=[("tions", True, False), (" before starting.", False, False)], x1=250)
    bs = blocks(p)
    assert bs[0].text == "Read the **instructions** before starting."


def test_spaced_dash_at_line_end_keeps_space():
    assert "rain – and" in _joined("It started to rain –", "and nobody minded.")


# --------------------------------------------------------------------------- headings

def test_heading_levels_by_size():
    p = Page().line("Household Guide", size=24, bold=True)
    p.para(*FILLER)
    p.line("Why Routines Matter", size=18, bold=True, gap=10)
    p.para(*FILLER)
    p.line("Starting Small", size=14, bold=True, gap=10)
    p.para(*FILLER)
    p.line("Another Section", size=18, bold=True, gap=10)
    p.para(*FILLER)
    bs = blocks(p)
    heads = [(b.text, b.level) for b in bs if b.kind == BlockKind.HEADING]
    assert heads == [("Household Guide", 1), ("Why Routines Matter", 2), ("Starting Small", 3),
                     ("Another Section", 2)]


def test_bold_body_size_heading_and_level_below_title():
    p = Page().line("A Practical Guide", size=24, bold=True)
    p.para(*FILLER)
    p.line("Planning the Route", bold=True, gap=10)
    p.para(*FILLER, gap=5)
    bs = blocks(p)
    assert [(b.kind, b.level) for b in bs] == [(BlockKind.HEADING, 1), (BlockKind.PARAGRAPH, None),
                                              (BlockKind.HEADING, 2), (BlockKind.PARAGRAPH, None)]


def test_equal_size_bold_ranks_above_regular():
    p = Page().line("Bold Section", size=16, bold=True)
    p.para(*FILLER)
    p.line("Regular Section", size=16, gap=10)
    p.para(*FILLER)
    heads = [(b.text, b.level) for b in blocks(p) if b.kind == BlockKind.HEADING]
    assert heads == [("Bold Section", 1), ("Regular Section", 2)]


def test_wrapped_title_is_one_heading():
    p = Page().line("A Practical Guide to", size=24, bold=True).line("Errands", size=24, bold=True, gap=-1)
    p.para(*FILLER)
    bs = blocks(p)
    assert bs[0].kind == BlockKind.HEADING and bs[0].text == "A Practical Guide to Errands"
    assert bs[0].level == 1 and len(bs) == 2


def test_run_in_bold_is_a_paragraph():
    p = Page().para(*FILLER)
    p.line("x", spans=[("Tip:", True, False), (" The vegetable garden produced more courgettes", False, False)],
           gap=6, x1=RIGHT)
    p.line("than anyone could reasonably eat.", x1=220)
    bs = blocks(p)
    assert kinds(bs) == [BlockKind.PARAGRAPH, BlockKind.PARAGRAPH]
    assert bs[1].text.startswith("**Tip:** The vegetable")


def test_bold_line_inside_paragraph_is_not_a_heading():
    p = Page()
    p.line("Remember that the most important rule of the house is to", x1=RIGHT)
    p.line("always close the garden gate", bold=True, x1=220)
    p.line("Because the dog escapes otherwise.", x1=240)
    bs = blocks(p)
    assert all(b.kind == BlockKind.PARAGRAPH for b in bs)


def test_bold_line_followed_by_lowercase_continuation_is_not_a_heading():
    p = Page().para(*FILLER)
    p.line("Never leave the oven on", bold=True, gap=6, x1=200)
    p.line("when nobody is at home.", x1=200)
    assert all(b.kind == BlockKind.PARAGRAPH for b in blocks(p))


def test_whole_bold_paragraph_is_not_a_heading():
    p = Page().para(*FILLER)
    p.para("Important: every appliance in the house seemed to need servicing",
           "during the same rainy month, so plan for it.", bold=True)
    bs = blocks(p)
    assert all(b.kind == BlockKind.PARAGRAPH for b in bs)


def test_numbered_heading_keeps_number():
    p = Page().para(*FILLER)
    p.line("1.2 Methods", size=14, bold=True, gap=10)
    p.para(*FILLER)
    p.line("2. Results", size=14, bold=True, gap=10)
    p.para(*FILLER)
    heads = [b.text for b in blocks(p) if b.kind == BlockKind.HEADING]
    assert heads == ["1.2 Methods", "2. Results"]


def test_numeric_line_is_not_a_heading():
    p = Page().para(*FILLER)
    p.line("2024 1,250 3.4%", size=16, bold=True, gap=10)
    p.para(*FILLER)
    assert not [b for b in blocks(p) if b.kind == BlockKind.HEADING]


def test_long_large_text_is_not_a_heading():
    p = Page().para("This introduction is set in a larger font and runs over several lines",
                    "like a lead paragraph, so it must not become a heading at all.", size=14)
    p.para(*FILLER)
    assert not [b for b in blocks(p) if b.kind == BlockKind.HEADING]


def test_all_caps_heading_and_heading_text_is_plain():
    p = Page().para(*FILLER)
    p.line("x", spans=[("INGREDIENTS AND TOOLS", False, False)], gap=10, x1=200)
    p.para(*FILLER)
    bs = blocks(p)
    assert bs[1].kind == BlockKind.HEADING and bs[1].text == "INGREDIENTS AND TOOLS"
    p = Page().line("x", spans=[("Weekly ", True, False), ("Reviews", True, True)], size=18)
    p.para(*FILLER)
    assert blocks(p)[0].text == "Weekly Reviews"


def test_question_heading_allowed():
    p = Page().para(*FILLER)
    p.line("Why Do Routines Work?", size=16, bold=True, gap=10)
    p.para(*FILLER)
    assert blocks(p)[1].kind == BlockKind.HEADING


# --------------------------------------------------------------------------- lists

def _bullet_list(p, marker, texts, gap_first=6.0, x_marker=52.0, x_text=66.0, separate=True):
    for k, t in enumerate(texts):
        g = gap_first if k == 0 else 1.0
        if separate:
            box = BBox(x_marker, p.y + g, x_marker + 4, p.y + g + 15)
            p.items.append(ReadingItem(kind="line", page_index=p.page, region_id=p.region,
                                       line=Line(spans=(Span(marker, box, BODY),), bbox=box, page_index=p.page)))
            p.line(t, x0=x_text, gap=g)
        else:
            p.line(f"{marker} {t}", x0=x_marker, gap=g)
    return p


def test_bullets_drawn_as_separate_objects():
    p = Page().para(*FILLER)
    _bullet_list(p, "•", ["Water the balcony herbs", "Take the recycling down", "Return the library books"])
    p.para(*FILLER)
    bs = blocks(p)
    items = [b for b in bs if b.kind == BlockKind.LIST_ITEM]
    assert [b.text for b in items] == ["Water the balcony herbs", "Take the recycling down",
                                       "Return the library books"]
    assert {b.list_info.list_id for b in items} == {items[0].list_info.list_id}
    assert all(b.list_info.marker == "•" and not b.list_info.ordered for b in items)
    assert bs[-1].kind == BlockKind.PARAGRAPH


def test_bullet_glued_to_text():
    p = Page().para(*FILLER)
    p.line("•Water the herbs", x0=52, gap=6).line("•Return the books", x0=52, gap=1)
    items = [b for b in blocks(p) if b.kind == BlockKind.LIST_ITEM]
    assert [b.text for b in items] == ["Water the herbs", "Return the books"]


def test_numbered_list_with_wrapped_item():
    p = Page().para(*FILLER)
    p.line("1. Empty the pantry shelf by shelf.", x0=52, gap=6)
    p.line("2. Move older tins to the front so they are used first, and note", x0=52, x1=RIGHT, gap=1)
    p.line("anything that has expired.", x0=66)
    p.line("3. Write the missing staples on the list.", x0=52, gap=1)
    p.para(*FILLER)
    bs = blocks(p)
    items = [b for b in bs if b.kind == BlockKind.LIST_ITEM]
    assert [b.text for b in items] == ["Empty the pantry shelf by shelf.",
                                       "Move older tins to the front so they are used first, and note anything "
                                       "that has expired.",
                                       "Write the missing staples on the list."]
    assert [b.list_info.marker for b in items] == ["1.", "2.", "3."]
    assert all(b.list_info.ordered for b in items)
    assert bs[-1].kind == BlockKind.PARAGRAPH


def test_new_list_after_paragraph_gets_new_id():
    p = Page()
    _bullet_list(p, "•", ["One", "Two"], separate=False)
    p.para(*FILLER)
    _bullet_list(p, "•", ["Three", "Four"], separate=False)
    items = [b for b in blocks(p) if b.kind == BlockKind.LIST_ITEM]
    ids = [b.list_info.list_id for b in items]
    assert ids[0] == ids[1] and ids[2] == ids[3] and ids[0] != ids[2]


def test_number_starting_paragraph_is_not_a_list():
    p = Page().para("2024 was the year the family finally organised the garage and",
                    "sold the old bicycles.")
    p.para("3. This line merely starts with a number and a dot, but no other",
           "item follows it, so it stays a paragraph.")
    bs = blocks(p)
    assert all(b.kind == BlockKind.PARAGRAPH for b in bs)
    assert bs[1].text.startswith("3. This line")


def test_spanish_dialogue_dash_is_not_a_list():
    p = Page().para("—¿Vienes mañana? —preguntó la abuela.")
    p.para("—Sí, claro —respondió el niño.")
    bs = blocks(p)
    assert all(b.kind == BlockKind.PARAGRAPH for b in bs)
    assert bs[0].text.startswith("—¿Vienes")


def test_dash_bullets_need_repetition():
    p = Page().para(*FILLER)
    p.line("- buy milk", gap=6).line("- buy bread", gap=1)
    items = [b for b in blocks(p) if b.kind == BlockKind.LIST_ITEM]
    assert [b.text for b in items] == ["buy milk", "buy bread"]
    p = Page().para("- a lone dash line at the margin is just text.")
    assert blocks(p)[0].kind == BlockKind.PARAGRAPH


def test_nested_list_depth():
    p = Page().para(*FILLER)
    p.line("● Kitchen", x0=52, gap=6)
    p.line("○ Clean the oven", x0=70, gap=1)
    p.line("○ Defrost the freezer", x0=70, gap=1)
    p.line("● Garden", x0=52, gap=1)
    items = [b for b in blocks(p) if b.kind == BlockKind.LIST_ITEM]
    assert [b.list_info.depth for b in items] == [0, 1, 1, 0]
    assert len({b.list_info.list_id for b in items}) == 1


def test_emoji_bullets():
    p = Page().para(*FILLER)
    p.line("💡 Label the freezer bags", x0=52, gap=6)
    p.line("✅ Check the smoke alarm", x0=52, gap=1)
    p.line("👉 Share the rota", x0=52, gap=1)
    items = [b for b in blocks(p) if b.kind == BlockKind.LIST_ITEM]
    assert [b.text for b in items] == ["Label the freezer bags", "Check the smoke alarm", "Share the rota"]
    assert items[0].list_info.marker == "💡"


def test_alpha_and_paren_markers():
    p = Page().para(*FILLER)
    p.line("a) first option", x0=60, gap=6).line("b) second option", x0=60, gap=1)
    p.line("(1) numbered in parens", x0=60, gap=6).line("(2) again", x0=60, gap=1)
    items = [b for b in blocks(p) if b.kind == BlockKind.LIST_ITEM]
    assert [b.list_info.marker for b in items] == ["a)", "b)", "(1)", "(2)"]
    assert all(b.list_info.ordered for b in items)


def test_list_followed_by_unspaced_paragraph_at_margin():
    p = Page().para(*FILLER)
    _bullet_list(p, "•", ["Water the herbs", "Return the books"], separate=False)
    p.line("The next paragraph starts at the margin directly below the list", x1=RIGHT, gap=1)
    p.line("without any spacing.", x1=200)
    bs = blocks(p)
    assert bs[-1].kind == BlockKind.PARAGRAPH and bs[-1].text.startswith("The next paragraph")
    assert bs[-2].text == "Return the books"


# --------------------------------------------------------------------------- images and captions

def test_image_followed_by_caption():
    p = Page().para(*FILLER)
    p.image()
    p.line("Figure 1. Herb pots arranged by how often they need watering.", size=9, italic=True, gap=4)
    p.para(*FILLER)
    bs = blocks(p)
    assert kinds(bs) == [BlockKind.PARAGRAPH, BlockKind.IMAGE, BlockKind.CAPTION, BlockKind.PARAGRAPH]
    assert bs[1].text == "" and bs[1].image is not None
    assert bs[2].text == "*Figure 1. Herb pots arranged by how often they need watering.*"


def test_small_text_below_image_is_caption_without_prefix():
    p = Page().para(*FILLER)
    p.image()
    p.line("The balcony in early spring", size=9, gap=4)
    p.para(*FILLER)
    assert kinds(blocks(p))[2] == BlockKind.CAPTION


def test_caption_above_image():
    p = Page().para(*FILLER)
    p.line("Tabla 2: Gastos mensuales", gap=8)
    p.image(gap=3)
    p.para(*FILLER, gap=10)
    bs = blocks(p)
    assert kinds(bs) == [BlockKind.PARAGRAPH, BlockKind.CAPTION, BlockKind.IMAGE, BlockKind.PARAGRAPH]


def test_body_paragraph_after_image_is_not_caption():
    p = Page().para(*FILLER)
    p.image()
    p.para(*FILLER, gap=8)
    assert kinds(blocks(p)) == [BlockKind.PARAGRAPH, BlockKind.IMAGE, BlockKind.PARAGRAPH]


def test_prefixed_small_caption_without_image():
    p = Page().para(*FILLER)
    p.line("Figure 3. A vector chart.", size=9, italic=True, gap=8)
    p.para(*FILLER)
    assert kinds(blocks(p))[1] == BlockKind.CAPTION


def test_paragraph_flows_around_image():
    p = Page()
    p.line("The kitchen calendar had become a patchwork of sticky notes and", x1=RIGHT)
    p.items.append(ReadingItem(kind="image", page_index=0, region_id=0,
                               image=ImageRef("p1-img1", BBox(300, p.y, 360, p.y + 30), 0, b"x")))
    p.line("half-erased reminders.", x1=200)
    bs = blocks(p)
    assert kinds(bs) == [BlockKind.PARAGRAPH, BlockKind.IMAGE]
    assert bs[0].text.endswith("and half-erased reminders.")


# --------------------------------------------------------------------------- misc

def test_drop_cap_joins_first_word():
    p = Page()
    p.para(*FILLER)
    y = p.y + 8
    cap_box = BBox(LEFT, y, LEFT + 25, y + 40)
    p.items.append(ReadingItem(kind="line", page_index=0, region_id=0,
                               line=Line(spans=(Span("T", cap_box, 36.0),), bbox=cap_box, page_index=0)))
    p.y = y
    p.line("he story begins on a rainy Tuesday when the family decided", x0=LEFT + 28, x1=RIGHT)
    p.line("to clear out the attic once and for all.", x0=LEFT + 28, x1=260)
    bs = blocks(p)
    assert bs[-1].text.startswith("The story begins")
    assert not any(b.kind == BlockKind.HEADING for b in bs)


def test_empty_input():
    assert build_blocks([], DOC) == []


def test_text_is_never_dropped():
    words = []
    p = Page().line("Guide", size=20, bold=True)
    words += ["Guide"]
    for t in FILLER:
        words += t.split()
    p.para(*FILLER)
    _bullet_list(p, "•", ["Alpha beta", "Gamma delta"], separate=False)
    words += ["Alpha", "beta", "Gamma", "delta"]
    out = " ".join(b.text for b in blocks(p)).replace("*", "").split()
    assert sorted(out) == sorted(words)
