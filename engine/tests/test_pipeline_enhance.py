"""Tests for the optional AI enhancer stage (pipeline/enhance.py). No network, no API key."""
import builtins
import json
import sys
from pathlib import Path

import pytest

from codex_engine.models import CodexManifest
from codex_engine.pipeline import enhance as E
from codex_engine.pipeline import run
from codex_engine.pipeline.ir import BBox, BlockKind, Document, ImageRef, ListInfo, StructBlock

GOLD = Path(__file__).resolve().parents[1] / "gold"
DOC = Document(pages=())
B = BBox(0, 0, 100, 10)


def P(text, page=0, size=11.0):
    return StructBlock(BlockKind.PARAGRAPH, text, page, B, font_size=size)


def H(text, level=1, size=24.0):
    return StructBlock(BlockKind.HEADING, text, 0, B, level=level, font_size=size)


def IMG():
    img = ImageRef("p1-img1", B, 0, b"x")
    return StructBlock(BlockKind.IMAGE, "", 0, B, image=img)


def canned(ops, **kw):
    return E.SimulatedEnhancerClient("canned", ops=ops, **kw)


def enhance(blocks, ops, **opts):
    return E.enhance_blocks(blocks, DOC, canned(ops), E.EnhanceOptions(**opts))


def reasons(res):
    return [r.reason for r in res.rejected]


# --------------------------------------------------------------------------- op schema / validation

def test_parse_op_schema():
    assert isinstance(E.parse_op({"op": "merge", "a": 0, "b": 1}), E.MergeOp)
    assert E.parse_op({"op": "set_kind", "i": 2, "kind": "heading", "level": 3}).level == 3
    for bad in ({"op": "rewrite", "i": 0, "text": "x"},                    # not in the closed set
                {"op": "merge", "a": 0, "b": 1, "text": "joined"},          # extra field
                {"op": "set_kind", "i": 0, "kind": "heading"},              # heading without level
                {"op": "set_kind", "i": 0, "kind": "heading", "level": 7},
                {"op": "set_kind", "i": 0, "kind": "paragraph", "level": 2},
                {"op": "set_kind", "i": 0, "kind": "image", "level": None},
                {"op": "set_list", "i": 0, "ordered": True, "list_id": 1, "depth": 9}):
        with pytest.raises(Exception):
            E.parse_op(bad)


def test_invalid_ops_rejected_individually():
    blocks = [P("one"), P("two"), IMG(), P("three"), H("Title")]
    res = enhance(blocks, [
        {"op": "merge", "a": 0, "b": 1},                       # valid
        {"op": "merge", "a": 7, "b": 8},                       # bad index
        {"op": "merge", "a": 0, "b": 3},                       # not adjacent
        {"op": "merge", "a": 1, "b": 2},                       # into an image
        {"op": "merge", "a": 3, "b": 4},                       # paragraph + heading
        {"op": "set_kind", "i": 2, "kind": "paragraph", "level": None},  # image target
        {"op": "set_kind", "i": 3, "kind": "heading", "level": 0},       # invalid level
        {"op": "set_kind", "i": 3, "kind": "banner", "level": None},     # invalid kind
        {"op": "set_list", "i": 3, "ordered": True, "list_id": 1, "depth": 0},  # not a list item
        {"op": "set_kind", "i": -1, "kind": "caption", "level": None},  # negative index
    ])
    assert [b.text for b in res.blocks if b.kind != BlockKind.IMAGE] == ["one two", "three", "Title"]
    assert len(res.applied) == 1 and len(res.rejected) == 9
    joined = " | ".join(reasons(res))
    for needle in ("out of range", "b == a + 1", "not a text block", "cannot merge paragraph into heading",
                   "schema", "not a list item"):
        assert needle in joined


def test_heading_merge_needs_same_level():
    res = enhance([H("A", 1), H("B", 2)], [{"op": "merge", "a": 0, "b": 1}])
    assert len(res.blocks) == 2 and "different levels" in reasons(res)[0]


def test_set_kind_and_set_list():
    blocks = [P("**Getting Started**"), P("•"), P("Water the herbs"),
              StructBlock(BlockKind.LIST_ITEM, "Old item", 0, B,
                          list_info=ListInfo(ordered=False, list_id=4, marker="•"))]
    res = enhance(blocks, [
        {"op": "set_kind", "i": 0, "kind": "heading", "level": 2},
        {"op": "set_kind", "i": 1, "kind": "list_item", "level": None},
        {"op": "set_list", "i": 1, "ordered": False, "list_id": 4, "depth": 1},
        {"op": "merge", "a": 1, "b": 2},
        {"op": "set_list", "i": 3, "ordered": True, "list_id": 77, "depth": 0},
    ])
    h, li, old = res.blocks
    assert h.kind == BlockKind.HEADING and h.level == 2 and h.text == "Getting Started"
    assert li.kind == BlockKind.LIST_ITEM and li.text == "• Water the herbs"
    assert li.list_info.list_id == 4 and li.list_info.depth == 1   # id seen in the request: kept
    assert old.list_info.list_id not in (4, 77) and old.list_info.marker == "•"  # new id remapped
    assert old.list_info.ordered is True


def test_set_kind_list_item_without_set_list_gets_list_info():
    res = enhance([P("a"), P("b")], [{"op": "set_kind", "i": 0, "kind": "list_item", "level": None},
                                     {"op": "set_kind", "i": 1, "kind": "list_item", "level": None}])
    assert res.blocks[0].list_info is not None
    assert res.blocks[0].list_info.list_id == res.blocks[1].list_info.list_id


# --------------------------------------------------------------------------- application

def test_chained_merges_are_deterministic_and_order_independent():
    blocks = [P("Alpha"), P("one"), P("two"), P("three"), P("Beta"), P("four")]
    ops = [{"op": "merge", "a": 4, "b": 5}, {"op": "merge", "a": 2, "b": 3},
           {"op": "merge", "a": 0, "b": 1}, {"op": "merge", "a": 1, "b": 2}]
    first = enhance(blocks, ops)
    second = enhance(blocks, list(reversed(ops)))
    assert [b.text for b in first.blocks] == ["Alpha one two three", "Beta four"]
    assert [b.text for b in second.blocks] == [b.text for b in first.blocks]


def test_merge_keeps_first_block_attributes_and_page_span():
    blocks = [P("A paragraph broken by", page=0), P("a page boundary.", page=1)]
    res = enhance(blocks, [{"op": "merge", "a": 0, "b": 1}])
    (b,) = res.blocks
    assert b.page_index == 0 and b.page_end == 1 and b.bbox == blocks[0].bbox


@pytest.mark.parametrize("left,right,expected,hyph", [
    ("the radi-", "ator had", "the radiator had", True),
    ("the radi­", "ator", "the radiator", True),
    ("state-of-the-", "Art", "state-of-the- Art", False),   # uppercase: not a line-break hyphen
    ("pages 10 -", "lower", "pages 10 - lower", False),      # hyphen not after a letter
    ("ends here  ", "  next", "ends here next", False),
])
def test_join_texts(left, right, expected, hyph):
    assert E.join_texts(left, right) == (expected, hyph)


def test_hyphen_join_passes_fidelity():
    res = enhance([P("The heating engineer explained that the radi-"), P("ator had been installed")],
                  [{"op": "merge", "a": 0, "b": 1}])
    assert res.blocks[0].text == "The heating engineer explained that the radiator had been installed"
    assert not res.warnings


# --------------------------------------------------------------------------- guards

def test_fidelity_guard_discards_whole_chunk(monkeypatch):
    blocks = [P("Alpha"), P("beta"), P("Gamma"), P("delta")]
    real_join = E.join_texts

    def corrupting_join(a, b):  # simulate a bug that would change words
        text, hyph = real_join(a, b)
        return text.replace("beta", "BETA"), hyph

    monkeypatch.setattr(E, "join_texts", corrupting_join)
    res = enhance(blocks, [{"op": "merge", "a": 0, "b": 1}, {"op": "merge", "a": 2, "b": 3}])
    assert [b.text for b in res.blocks] == ["Alpha", "beta", "Gamma", "delta"]
    assert res.applied == [] and any(w.startswith("enhance_fidelity") for w in res.warnings)
    assert sum("text-fidelity" in r for r in reasons(res)) == 2


def test_fidelity_check_detects_word_changes():
    blocks = [P("one two"), P("three")]
    plan = E._Plan()
    ok, why = E._fidelity_ok(blocks, [P("one two"), P("tree")], plan, set())
    assert not ok and "three" in why
    ok, _ = E._fidelity_ok(blocks, [P("**one** two"), P("three")], plan, set())
    assert ok  # emphasis markers are normalized away


def test_drop_furniture_and_cap():
    body = [P(" ".join(["word"] * 20)) for _ in range(5)]        # 100 words
    blocks = body[:2] + [P("12")] + body[2:]
    res = enhance(blocks, [{"op": "drop_furniture", "i": 2}])
    assert len(res.blocks) == 5 and res.applied

    header = P("The Household Ledger Quarterly Notes Volume Two")    # 7 words > 5% of 107
    res = enhance(body[:2] + [header] + body[2:], [{"op": "drop_furniture", "i": 2}])
    assert len(res.blocks) == 6 and "drop cap" in reasons(res)[0]

    long_block = P(" ".join(["text"] * 30))
    res = enhance([long_block] + body * 20, [{"op": "drop_furniture", "i": 0}], chunk_size=200)
    assert "too long" in reasons(res)[0]


def test_drop_conflicting_with_merge_is_rejected():
    res = enhance([P("one"), P("two"), P("three " * 30)],
                  [{"op": "merge", "a": 0, "b": 1}, {"op": "drop_furniture", "i": 1}])
    assert res.blocks[0].text == "one two" and "part of a merge" in reasons(res)[0]


# --------------------------------------------------------------------------- chunking

def test_chunks_have_context_and_edge_ops_are_deduplicated():
    blocks = [P(f"line {k}") for k in range(10)]

    def every_chunk_proposes_everything(req):
        return [{"op": "merge", "a": r["i"], "b": r["i"] + 1} for r in req.blocks
                if r["i"] + 1 < len(blocks) and r["i"] in (3, 4, 5)]

    client = canned(every_chunk_proposes_everything)
    res = E.enhance_blocks(blocks, DOC, client, E.EnhanceOptions(chunk_size=4, context=2))
    assert res.chunks_total == res.chunks_sent == 3
    first, second = client.calls[0], client.calls[1]
    assert (first.core_start, first.core_end) == (0, 4)
    assert [r["i"] for r in first.blocks] == [0, 1, 2, 3, 4, 5]
    assert [r.get("context", False) for r in second.blocks] == [True, True, False, False, False, False,
                                                                True, True]
    # Each merge was proposed by two chunks; only the owner of block a is accepted.
    assert len(res.applied) == 3
    assert all("outside chunk" in r for r in reasons(res))
    assert [b.text for b in res.blocks][3] == "line 3 line 4 line 5 line 6"


def test_payload_truncates_long_text_but_merge_uses_full_text():
    long_text = "word " * 400
    blocks = [P(long_text.strip()), P("tail end")]
    client = canned([{"op": "merge", "a": 0, "b": 1}])
    res = E.enhance_blocks(blocks, DOC, client, E.EnhanceOptions(max_text_chars=100))
    row = client.calls[0].blocks[0]
    assert len(row["text"]) < 120 and row["truncated_chars"] > 0
    assert res.blocks[0].text == long_text.strip() + " tail end"


def test_cross_chunk_conflict_rejected_in_combined_pass():
    blocks = [P("a"), P("b"), P("c"), P("12")]

    def ops(req):
        return [{"op": "merge", "a": 1, "b": 2}, {"op": "set_kind", "i": 2, "kind": "heading", "level": 1}]

    res = E.enhance_blocks(blocks, DOC, canned(ops), E.EnhanceOptions(chunk_size=2, context=1))
    # chunk 0 owns the merge (1,2); chunk 1 owns set_kind(2): together they conflict.
    assert any("cross-chunk conflict" in r for r in reasons(res))
    assert not res.warnings


# --------------------------------------------------------------------------- failures / caps / usage

def test_client_error_falls_back_with_warning():
    blocks = [P("one"), P("two")]
    client = canned([], raise_error=TimeoutError("simulated timeout"))
    res = E.enhance_blocks(blocks, DOC, client)
    assert res.blocks == blocks and "enhance_chunk_failed" in res.warnings[0]


def test_consecutive_errors_stop_calling():
    blocks = [P(f"l{k}") for k in range(20)]
    client = canned([], raise_error=RuntimeError("down"))
    res = E.enhance_blocks(blocks, DOC, client, E.EnhanceOptions(chunk_size=2, max_consecutive_errors=2))
    assert len(client.calls) == 2 and any("in a row" in w for w in res.warnings)


def test_malformed_client_output_falls_back():
    class Bad:
        model = "bad"

        def propose(self, req):
            return E.ClientResponse(ops="not a list", usage=E.Usage(requests=1))

    res = E.enhance_blocks([P("x"), P("y")], DOC, Bad())
    assert res.blocks[0].text == "x" and "malformed" in res.warnings[0]


def test_chunk_and_token_caps():
    blocks = [P(f"line {k}") for k in range(10)]
    res = enhance(blocks, [], chunk_size=2, max_chunks=2)
    assert res.chunks_sent == 2 and "chunk cap" in res.warnings[0]
    res = enhance(blocks, [], chunk_size=2, max_total_tokens=10)
    assert res.chunks_sent == 0 and "token cap" in res.warnings[0]


def test_usage_accumulates_and_cost_uses_price_table():
    blocks = [P(f"line {k}") for k in range(9)]
    res = enhance(blocks, [], chunk_size=3)
    u = res.usage
    assert u.requests == 3 and u.input_tokens > 0 and u.cache_read_input_tokens > 0
    assert u.cost_usd is None and u.estimated  # simulated model: no price, tokens are estimates

    priced = E.Usage(requests=1, input_tokens=1_000_000, output_tokens=1_000_000,
                     cache_read_input_tokens=1_000_000)
    assert E.estimate_cost("claude-haiku-5-5", priced) == pytest.approx(
        0.50 * 1 + 2.50 * 1 + 0.05)  # >100K prompt: long-prompt rate card
    small = E.Usage(requests=1, input_tokens=1000, output_tokens=100)
    assert E.estimate_cost("claude-haiku-5-5", small) == pytest.approx((1000 * 0.10 + 100 * 0.50) / 1e6)
    assert E.estimate_cost("unknown-model", small) is None
    total = E.Usage()
    total.add(E.Usage(requests=1, input_tokens=5, cost_usd=0.1))
    total.add(E.Usage(requests=1, input_tokens=7, cost_usd=0.2))
    assert total.requests == 2 and total.input_tokens == 12 and total.cost_usd == pytest.approx(0.3)
    total.add(E.Usage(requests=1, cost_usd=None))
    assert total.cost_usd is None


# --------------------------------------------------------------------------- simulated heuristic

def test_simulated_heuristic_improves_line_per_block_input():
    blocks = [
        P("**Notes on Maintenance**", size=24.0),
        P("The heating engineer explained that the radi-"),
        P("ator had been installed incorrectly, which ex-"),
        P("plained the persistent noise."),
        P("Afterwards the family compared several main-"),
        P("tenance contracts."),
        P("•"), P("Water the balcony herbs"),
        P("•"), P("Return the library books"),
        P("Figure 1. Herb pots arranged by how often they need"),
        P("watering"),
    ]
    res = E.enhance_blocks(blocks, DOC, E.SimulatedEnhancerClient())
    got = [(b.kind.value, b.level, b.text) for b in res.blocks]
    assert got[0] == ("heading", 1, "Notes on Maintenance")
    assert got[1][2] == ("The heating engineer explained that the radiator had been installed "
                         "incorrectly, which explained the persistent noise.")
    assert got[2][2] == "Afterwards the family compared several maintenance contracts."
    assert [k for k, _, _ in got[3:5]] == ["list_item", "list_item"]
    assert res.blocks[3].list_info.list_id == res.blocks[4].list_info.list_id
    assert got[5] == ("caption", None, "Figure 1. Herb pots arranged by how often they need watering")
    assert not res.warnings and not res.rejected


def test_simulated_heuristic_demotes_long_heading():
    long = H(" ".join(["word"] * 25), level=2, size=11.0)
    res = E.enhance_blocks([P("Intro text."), long], DOC, E.SimulatedEnhancerClient())
    assert res.blocks[1].kind == BlockKind.PARAGRAPH and res.blocks[1].level is None


# --------------------------------------------------------------------------- wiring

def test_pipeline_run_with_simulated_enhancer_on_gold_pdf():
    enhancer = E.build_enhancer("simulated")
    pdf = GOLD / "pdfs" / "e_hyphenation.pdf"
    plain = run(pdf)
    result = run(pdf, enhancer=enhancer)
    manifest = CodexManifest.model_validate(json.loads(result.manifest.to_json()))
    # The rule-based structure stage may already be correct, leaving nothing to merge:
    # the enhancer must never make things worse (more blocks, lost text).
    assert manifest.blocks and len(manifest.blocks) <= len(plain.manifest.blocks)
    assert " ".join(b.content for b in manifest.blocks).split() == \
        " ".join(b.content for b in plain.manifest.blocks).split() or enhancer.last_result.applied
    assert enhancer.last_result is not None and not enhancer.last_result.warnings
    assert enhancer.total_usage.requests == 1
    assert any("radiator" in b.content for b in manifest.blocks)


def test_pipeline_run_survives_an_enhancer_that_raises():
    class Exploding:
        def __call__(self, blocks, doc):
            raise RuntimeError("boom")

    pdf = GOLD / "pdfs" / "a_simple_prose.pdf"
    assert len(run(pdf, enhancer=Exploding()).manifest.blocks) == len(run(pdf).manifest.blocks)


def test_parser_works_without_anthropic(monkeypatch):
    real_import = builtins.__import__

    def no_anthropic(name, *args, **kwargs):
        if name == "anthropic" or name.startswith("anthropic."):
            raise ImportError("No module named 'anthropic'")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "anthropic", raising=False)
    monkeypatch.setattr(builtins, "__import__", no_anthropic)
    pdf = GOLD / "pdfs" / "a_simple_prose.pdf"
    assert run(pdf).manifest.blocks
    assert run(pdf, enhancer=E.build_enhancer("simulated")).manifest.blocks
    assert E.build_enhancer("none") is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-placeholder")
    with pytest.raises(E.EnhancerUnavailable, match="not installed"):
        E.build_enhancer("anthropic")


def test_anthropic_client_requires_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(E.EnhancerUnavailable, match="ANTHROPIC_API_KEY"):
        E.AnthropicEnhancerClient()


class _FakeSDK:
    """Stand-in for the `anthropic` module: records the request, returns a canned Message."""

    class APIStatusError(Exception):
        status_code = 500

    class APIConnectionError(Exception):
        pass

    def __init__(self, text, stop_reason="end_turn", raise_exc=None):
        self.text, self.stop_reason, self.raise_exc, self.params = text, stop_reason, raise_exc, None
        sdk = self

        class _Messages:
            def create(self, **params):
                sdk.params = params
                if sdk.raise_exc:
                    raise sdk.raise_exc
                block = type("TextBlock", (), {"type": "text", "text": sdk.text})()
                usage = type("Usage", (), {"input_tokens": 100, "output_tokens": 20,
                                           "cache_creation_input_tokens": 0,
                                           "cache_read_input_tokens": 1000})()
                return type("Message", (), {"content": [block], "usage": usage,
                                            "stop_reason": sdk.stop_reason})()

        class Anthropic:
            def __init__(self, **kwargs):
                assert kwargs["api_key"] == "test-placeholder"
                self.messages = _Messages()

        self.Anthropic = Anthropic


@pytest.mark.parametrize("text,stop,exc,ok", [
    (json.dumps({"ops": [{"op": "merge", "a": 0, "b": 1}]}), "end_turn", None, True),
    ("not json", "end_turn", None, False),
    (json.dumps({"ops": []}), "refusal", None, False),
    ("", "end_turn", _FakeSDK.APIStatusError("server"), False),
    ("", "end_turn", _FakeSDK.APIConnectionError("timeout"), False),
])
def test_anthropic_client_request_and_failure_modes(monkeypatch, text, stop, exc, ok):
    fake = _FakeSDK(text, stop, exc)
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-placeholder")
    client = E.AnthropicEnhancerClient()
    res = E.enhance_blocks([P("first"), P("second")], DOC, client)
    p = fake.params
    assert p["model"] == E.DEFAULT_MODEL
    assert p["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert p["output_config"]["format"]["type"] == "json_schema"
    assert "test-placeholder" not in json.dumps(p)
    if ok:
        assert res.blocks[0].text == "first second"
        assert res.usage.cache_read_input_tokens == 1000 and res.usage.cost_usd > 0
    else:
        assert [b.text for b in res.blocks] == ["first", "second"]
        assert "enhance_chunk_failed" in res.warnings[0]
        assert "test-placeholder" not in res.warnings[0]
