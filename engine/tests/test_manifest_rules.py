"""
Tests for codex_engine/manifest_rules.py.

The problems() cases mirror the invalid_manifest cases of
supabase/tests/database/manifest_versions.test.sql (same inputs, built with the same
_t_block/_t_manifest shapes, same labels), so the Python rules and
codex_manifest_problem() are checked against one set of examples. The expected
messages are the SQL function's texts.
"""
from __future__ import annotations

import json
import random
import re

import pytest

from codex_engine import manifest_rules as mr
from codex_engine.models import CodexManifest

BBOX = {"x0": 0, "y0": 0, "x1": 0, "y1": 0}


def _t_block(id_, type_="p", content="text", extra=None):
    """Same shape as public._t_block() in the pgTAP file."""
    block = {"id": id_, "type": type_, "content": content, "bbox": dict(BBOX)}
    block.update(extra or {})
    return block


def _t_manifest(blocks, title="PDF title"):
    """Same shape as public._t_manifest() in the pgTAP file."""
    return {"meta": {"title": title, "author": "Ann", "base_size": 12}, "blocks": blocks}


def _no_id(block):
    block = dict(block)
    del block["id"]
    return block


YT = "dQw4w9WgXcQ"

# (label from the pgTAP file, manifest, expected first problem)
PGTAP_INVALID = [
    ("schema: a manifest without meta is rejected", {"blocks": []}, mr.MSG_SCHEMA),
    ("schema: an unknown block type is rejected",
     _t_manifest([_t_block("x1", "video")]), mr.MSG_SCHEMA),
    ("a block without id is rejected", _t_manifest([_no_id(_t_block("x1"))]), f"Block 1: {mr.MSG_BAD_ID}"),
    ("an empty block id is rejected", _t_manifest([_t_block("")]), f"Block 1: {mr.MSG_BAD_ID}"),
    ("a block id longer than 64 chars is rejected", _t_manifest([_t_block("a" * 65)]),
     f"Block 1: {mr.MSG_BAD_ID}"),
    ("a block id with invalid characters is rejected", _t_manifest([_t_block("a b")]),
     f"Block 1: {mr.MSG_BAD_ID}"),
    ("duplicate block ids are rejected", _t_manifest([_t_block("dup"), _t_block("dup")]),
     'Block id "dup" is used more than once.'),
    ("an absolute image src is rejected",
     _t_manifest([_t_block("i1", "image", "", {"src": "https://evil.example/x.webp"})]),
     f"Block 1: {mr.MSG_BAD_SRC}"),
    ("an image src outside assets/ is rejected",
     _t_manifest([_t_block("i1", "image", "", {"src": "assets/../other/x.webp"})]),
     f"Block 1: {mr.MSG_BAD_SRC}"),
    ("an image src with a non-raster extension is rejected",
     _t_manifest([_t_block("i1", "image", "", {"src": "assets/x.svg"})]), f"Block 1: {mr.MSG_BAD_SRC}"),
    ("alt text over 500 chars is rejected",
     _t_manifest([_t_block("i1", "image", "", {"src": "assets/x.webp", "alt": "a" * 501})]),
     f"Block 1: {mr.MSG_LONG_ALT}"),
    ("a non-YouTube widget is rejected",
     _t_manifest([_t_block("w1", "widget", "", {"properties": {"kind": "vimeo", "video_id": YT}})]),
     f"Block 1: {mr.MSG_BAD_WIDGET}"),
    ("a widget with extra properties is rejected",
     _t_manifest([_t_block("w1", "widget", "",
                           {"properties": {"kind": "youtube", "video_id": YT, "autoplay": True}})]),
     f"Block 1: {mr.MSG_BAD_WIDGET}"),
    ("a widget with a malformed video_id is rejected",
     _t_manifest([_t_block("w1", "widget", "", {"properties": {"kind": "youtube", "video_id": "short"}})]),
     f"Block 1: {mr.MSG_BAD_WIDGET}"),
    ("a widget with content is rejected",
     _t_manifest([_t_block("w1", "widget", "<iframe>", {"properties": {"kind": "youtube", "video_id": YT}})]),
     f"Block 1: {mr.MSG_BAD_WIDGET}"),
    ("a non-boolean hidden flag is rejected",
     _t_manifest([_t_block("h1", "p", "x", {"properties": {"hidden": "yes"}})]),
     f"Block 1: {mr.MSG_BAD_HIDDEN}"),
    ("a javascript: link is rejected",
     _t_manifest([_t_block("l1", "p", "click [here](javascript:alert(1))")]), f"Block 1: {mr.MSG_BAD_LINK}"),
    ("a data: link is rejected",
     _t_manifest([_t_block("l1", "p", "see [img](data:text/html;base64,AAAA)")]),
     f"Block 1: {mr.MSG_BAD_LINK}"),
    ("a link with a quote character is rejected",
     _t_manifest([_t_block("l1", "p", 'see [x](https://a.example/"onmouseover=x)')]),
     f"Block 1: {mr.MSG_BAD_LINK}"),
    ("a link longer than 2000 chars is rejected",
     _t_manifest([_t_block("l1", "p", "[x](https://a.example/" + "a" * 2000 + ")")]),
     f"Block 1: {mr.MSG_BAD_LINK}"),
    ("block content over 20 000 chars is rejected",
     _t_manifest([_t_block("c1", "p", "x" * 20001)]), f"Block 1: {mr.MSG_LONG_CONTENT}"),
    ("more than 20 000 blocks are rejected",
     _t_manifest([_t_block(f"b{g}") for g in range(1, 20002)]), mr.MSG_TOO_MANY_BLOCKS),
    ("a manifest over 5 MB is rejected",
     _t_manifest([_t_block(f"b{g}", "p", "x" * 19000) for g in range(1, 301)]), mr.MSG_TOO_BIG),
]

PGTAP_VALID = _t_manifest([
    _t_block("b-AbCdEf1234", "p", "***bi*** **b** *i* [site](https://example.org/a?b=1) "
             "[mail](mailto:a@example.org) [old](http://example.org)"),
    _t_block("0f8fad5b-d9cb-469f-a165-70867728950e", "h1", "Parser uuid id"),
    _t_block("hid", "p", "hidden", {"properties": {"hidden": True}}),
    _t_block("img", "image", "", {"src": "assets/p1-img_1.png", "alt": "a cat", "aspect_ratio": 1.5}),
    _t_block("vid", "widget", "", {"properties": {"kind": "youtube", "video_id": YT, "title": "Intro",
                                                  "hidden": False}}),
    {"id": "new", "type": "p", "content": "editor block", "bbox": dict(BBOX)},
])


# --------------------------------------------------------------------------- problems()


@pytest.mark.parametrize("label,manifest,expected", PGTAP_INVALID, ids=[c[0] for c in PGTAP_INVALID])
def test_problems_match_the_sql_cases(label, manifest, expected):
    assert mr.first_problem(manifest) == expected


def test_everything_section_2_allows_has_no_problems():
    assert mr.problems(PGTAP_VALID) == []


def test_not_an_object_and_blocks_not_an_array():
    assert mr.problems([]) == [mr.MSG_NOT_OBJECT]
    assert mr.problems({"meta": {}, "blocks": {}}) == [mr.MSG_BLOCKS_NOT_ARRAY]


def test_block_not_an_object_is_reported_with_its_position():
    assert mr.first_problem(_t_manifest([_t_block("a"), "x"])) == f"Block 2: {mr.MSG_BLOCK_NOT_OBJECT}"


def test_problems_lists_every_offending_block_in_order():
    m = _t_manifest([_t_block("ok"), _t_block("a b"), _t_block("l", "p", "[x](ftp://a)"),
                     _t_block("ok")])
    assert mr.problems(m) == [f"Block 2: {mr.MSG_BAD_ID}", f"Block 3: {mr.MSG_BAD_LINK}",
                              'Block id "ok" is used more than once.']


def test_block_rule_order_matches_sql():
    # A block breaking the id and content rules reports the id (checked first in SQL).
    assert mr.block_problem(_t_block("a b", "p", "x" * 20001)) == mr.MSG_BAD_ID
    # Content length before links.
    assert mr.block_problem(_t_block("a", "p", "[x](javascript:1)" + "x" * 20001)) == mr.MSG_LONG_CONTENT


@pytest.mark.parametrize("url,ok", [
    ("https://example.org", True), ("HTTP://EXAMPLE.ORG", True), ("mailto:a@b.c", True),
    ("https:x", True),                        # SQL only asks for one char after the scheme
    ("https:", False), ("ftp://a", False), ("javascript:alert(1)", False), ("/relative", False),
    ("https://a.example/<b>", False), ("https://a b", False), ("https://a\tb", False),
    ("https://a" + "a" * 1991, True), ("https://a" + "a" * 1992, False),
])
def test_link_rule(url, ok):
    assert mr.has_bad_link(f"see [x]({url}) here") is not ok


def test_text_without_links_and_brackets_is_fine():
    assert not mr.has_bad_link("a [bracket] and (parens) and ](")
    assert not mr.has_bad_link("")


def test_src_null_is_allowed_and_other_image_extensions_pass():
    assert mr.block_problem(_t_block("a", "p", "x", {"src": None})) is None
    for ext in ("webp", "png", "jpg", "jpeg"):
        assert mr.block_problem(_t_block("a", "image", "", {"src": f"assets/a_b-1.{ext}"})) is None
    assert mr.block_problem(_t_block("a", "image", "", {"src": 5})) == mr.MSG_BAD_SRC


def test_widget_title_rule():
    def widget(props):
        return _t_block("w", "widget", "", {"properties": {"kind": "youtube", "video_id": YT, **props}})
    assert mr.block_problem(widget({"title": "t" * 200})) is None
    assert mr.block_problem(widget({"title": "t" * 201})) == mr.MSG_BAD_WIDGET
    assert mr.block_problem(widget({"title": 5})) == mr.MSG_BAD_WIDGET
    assert mr.block_problem(_t_block("w", "widget", "", None)) == mr.MSG_BAD_WIDGET


def test_serialized_size_matches_jsonb_text_format():
    # jsonb::text prints {"a": 1, "b": [1, 2]} with raw UTF-8.
    assert mr.serialized_size({"a": 1, "b": [1, 2]}) == len('{"a": 1, "b": [1, 2]}')
    assert mr.serialized_size({"a": "é"}) == len('{"a": "é"}'.encode())


def test_too_large_message():
    m = _t_manifest([_t_block(f"b{g}", "p", "x") for g in range(23456)])
    msg = mr.too_large_message(m)
    assert re.fullmatch(r"This PDF is too large for one book \(23 456 blocks / \d+\.\d MB; the limits are "
                        r"20 000 blocks and 5 MB\)\. Split it into smaller PDFs\.", msg), msg


def test_too_large_message_never_rounds_down_to_the_limit():
    m = {"blocks": [], "pad": "x" * (5 * 1024 * 1024)}
    assert "/ 5.1 MB;" in mr.too_large_message(m)


# --------------------------------------------------------------------------- normalize()


def test_normalize_does_not_modify_its_input():
    m = _t_manifest([_t_block("a b", "p", "x" * 30000)])
    before = json.dumps(m)
    mr.normalize(m)
    assert json.dumps(m) == before


def test_normalize_fills_missing_invalid_and_repeated_ids():
    m = _t_manifest([_no_id(_t_block("x")), _t_block(""), _t_block("a" * 65), _t_block("ok"),
                     _t_block("ok"), _t_block(5)])
    out = mr.normalize(m)
    ids = [b["id"] for b in out["blocks"]]
    assert ids[3] == "ok"                       # the first holder keeps a valid id
    assert len(set(ids)) == len(ids)
    assert all(mr.BLOCK_ID_RE.fullmatch(i) for i in ids)
    assert mr.problems(out) == []


def test_normalize_fresh_ids_never_collide_with_later_blocks(monkeypatch):
    seq = iter(["taken", "taken", "fresh"])
    monkeypatch.setattr(mr.uuid, "uuid4", lambda: next(seq))
    out = mr.normalize(_t_manifest([_t_block("a b"), _t_block("taken")]))
    assert [b["id"] for b in out["blocks"]] == ["fresh", "taken"]


def test_normalize_turns_unsafe_links_into_text():
    m = _t_manifest([_t_block("l", "p", "a [here](javascript:alert(1)) and [ok](https://x.org) "
                              "and [q](https://a/\"x)")])
    out = mr.normalize(m)
    assert out["blocks"][0]["content"] == "a here) and [ok](https://x.org) and q"
    assert mr.problems(out) == []


@pytest.mark.parametrize("content", [
    "[a [b](javascript:x)](javascript:y)",
    "[[x](javascript:y)](javascript:z)",
    "[](javascript:x)",
    "[x](" + "a" * 3000 + ")",
])
def test_normalize_unwraps_nested_and_odd_links(content):
    out = mr.normalize(_t_manifest([_t_block("l", "p", content)]))
    assert mr.problems(out) == []


def test_normalize_fixes_alt_and_hidden():
    m = _t_manifest([_t_block("i", "image", "", {"src": "assets/a.webp", "alt": "a" * 600}),
                     _t_block("h", "p", "x", {"properties": {"hidden": "yes", "other": 1}})])
    out = mr.normalize(m)
    assert len(out["blocks"][0]["alt"]) == 500
    assert out["blocks"][1]["properties"] == {"other": 1}
    assert mr.problems(out) == []


def test_normalize_leaves_what_it_cannot_fix():
    m = _t_manifest([_t_block("i", "image", "", {"src": "https://evil/x.webp"})])
    assert mr.first_problem(mr.normalize(m)) == f"Block 1: {mr.MSG_BAD_SRC}"


def test_normalize_keeps_a_valid_manifest_unchanged():
    assert mr.normalize(PGTAP_VALID) == PGTAP_VALID


# ------------------------------------------------------------------ splitting


def _sentences(n, seed=0):
    rnd = random.Random(seed)
    words = ["alpha", "beta", "gamma", "delta", "**bold words**", "*it*", "***both***", "[l](https://e.org)"]
    out = []
    for _ in range(n):
        out.append(" ".join(rnd.choice(words) for _ in range(rnd.randint(3, 15))) + rnd.choice(".!?"))
    return " ".join(out)


def _split_block(content, type_="p", extra=None):
    out = mr.normalize(_t_manifest([_t_block("orig", type_, content, extra)]))
    return out["blocks"]


def _assert_parts_ok(blocks, content):
    assert blocks[0]["id"] == "orig"
    assert len({b["id"] for b in blocks}) == len(blocks)
    assert all(0 < len(b["content"]) <= mr.MAX_CONTENT_CHARS for b in blocks)
    # Nothing is lost but whitespace at the cuts (and markers added around cuts in spans).
    joined = re.sub(r"\s+", "", "".join(b["content"] for b in blocks))
    assert joined.replace("*", "") == re.sub(r"\s+", "", content).replace("*", "")


def test_split_prefers_paragraph_breaks():
    para = ("word " * 1999 + "end.").strip()          # ~10 000 chars
    content = "\n\n".join([para] * 5)                  # ~50 000 chars
    blocks = _split_block(content, "li", {"list": {"ordered": False, "list_id": 0}, "page": 3})
    assert [b["type"] for b in blocks] == ["li"] * len(blocks)
    assert all(b["page"] == 3 and b["list"] == {"ordered": False, "list_id": 0} for b in blocks)
    assert all(b["content"].endswith("end.") for b in blocks)
    assert len(blocks) == 3
    _assert_parts_ok(blocks, content)


def test_split_falls_back_to_sentences():
    content = _sentences(3000)
    assert "\n" not in content and len(content) > 40000
    blocks = _split_block(content)
    assert all(re.search(r"[.!?]\**$", b["content"]) for b in blocks[:-1])
    _assert_parts_ok(blocks, content)


def test_split_falls_back_to_whitespace():
    content = " ".join(["word"] * 9000)                # no sentence ends
    blocks = _split_block(content)
    assert all(not b["content"].startswith(" ") and not b["content"].endswith(" ") for b in blocks)
    assert all(set(b["content"].split(" ")) == {"word"} for b in blocks)
    _assert_parts_ok(blocks, content)


def test_split_hard_when_there_is_no_whitespace():
    content = "x" * 45000
    blocks = _split_block(content)
    assert [len(b["content"]) for b in blocks] == [20000, 20000, 5000]


def test_split_never_cuts_a_marker_run():
    # Hard cut: position 20 000 falls between the two stars of a "**" run.
    content = "x" * 19999 + "**y**" + "x" * 5000
    blocks = _split_block(content)
    for b in blocks:
        assert b["content"].count("**") % 2 == 0, b["content"][-10:]
        assert not b["content"].startswith("*x") and not b["content"].endswith("x*")


def test_split_inside_a_huge_emphasis_span_closes_and_reopens_it():
    content = "**" + " ".join(["bold"] * 9000) + "**"
    blocks = _split_block(content)
    assert len(blocks) >= 3
    for b in blocks:
        assert b["content"].startswith("**") and b["content"].endswith("**")
        assert len(b["content"]) <= mr.MAX_CONTENT_CHARS
    assert mr.problems({"meta": {"title": "t", "author": "a", "base_size": 12}, "blocks": blocks}) == []


def test_split_does_not_cut_inside_a_link():
    filler = "x" * 19990
    content = filler + " [a link](https://example.org/path) " + "y" * 3000
    blocks = _split_block(content)
    assert blocks[0]["content"] == filler
    assert blocks[1]["content"].startswith("[a link](https://example.org/path)")


def test_split_moves_the_cut_before_an_emphasis_span():
    content = "a " * 9990 + "**bold words that cross the limit**" + " tail" * 100
    blocks = _split_block(content)
    assert "**bold words that cross the limit**" in blocks[1]["content"]
    assert blocks[0]["content"].count("**") == 0


def test_split_content_short_text_is_untouched():
    assert mr.split_content("abc") == ["abc"]
    assert mr.split_content("x" * 20000) == ["x" * 20000]


def test_images_and_widgets_are_not_split():
    m = _t_manifest([_t_block("i", "image", "x" * 25000, {"src": "assets/a.webp"})])
    assert len(mr.normalize(m)["blocks"]) == 1


# ------------------------------------------------------------------ properties


def _random_content(rnd: random.Random) -> str:
    pieces = ["word", " ", "  ", "\n", "\n\n", ".", "!", "?", "*", "**", "***", "[", "]", "(", ")",
              "](", "[x](https://ok.example/a)", "[y](javascript:alert(1))", "[z](https://a b)",
              "é", "…", "\t", "x" * 50, "mailto:", "\"", "<"]
    size = rnd.choice([10, 1000, 19999, 20001, 25000, 60000])
    out = []
    total = 0
    while total < size:
        piece = rnd.choice(pieces)
        out.append(piece)
        total += len(piece)
    return "".join(out)


def _random_id(rnd: random.Random):
    return rnd.choice([None, "", "ok", "dup", "a b", "x" * 65, 7, "b-AbCdEf1234", "dup"])


@pytest.mark.parametrize("seed", range(40))
def test_property_normalize_leaves_no_problems_but_size(seed):
    rnd = random.Random(seed)
    blocks = []
    for _ in range(rnd.randint(1, 8)):
        kind = rnd.choice(["p", "h1", "li", "caption", "image"])
        extra = {"src": "assets/a.webp", "alt": "a" * rnd.choice([0, 600])} if kind == "image" else {}
        if kind == "li":
            extra = {"list": {"ordered": True, "list_id": 1, "depth": 0}}
        if rnd.random() < 0.2:
            extra["properties"] = {"hidden": rnd.choice([True, "no", 1])}
        block = _t_block("tmp", kind, "" if kind == "image" else _random_content(rnd), extra)
        bid = _random_id(rnd)
        if bid is None:
            del block["id"]
        else:
            block["id"] = bid
        blocks.append(block)
    out = mr.normalize(_t_manifest(blocks))
    assert mr.size_problems(mr.problems(out)) == mr.problems(out)
    # Idempotent: a normalized manifest is a fixed point.
    assert mr.normalize(out) == out
    # And it is still a CodexManifest.
    CodexManifest.model_validate(out)


def test_property_only_size_problems_remain_for_a_huge_book():
    m = _t_manifest([_t_block(f"b{g}", "p", "x" * 30) for g in range(20001)])
    out = mr.normalize(m)
    assert mr.problems(out) == [mr.MSG_TOO_MANY_BLOCKS]
    assert mr.size_problems(mr.problems(out)) == [mr.MSG_TOO_MANY_BLOCKS]


def test_real_parser_manifest_round_trips():
    from codex_engine.models import CodexBBox, CodexBlock, CodexMeta
    m = CodexManifest(meta=CodexMeta(title="T", author="A", base_size=11.0),
                      blocks=[CodexBlock(type="p", content="hello", bbox=CodexBBox(x0=0, y0=0, x1=1, y1=1))])
    data = m.model_dump(mode="json")
    assert mr.problems(data) == []
    assert mr.normalize(data) == data
