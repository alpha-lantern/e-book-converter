"""Integration guard for the v2 pipeline: every committed gold PDF converts to a valid manifest."""
import json
from pathlib import Path

import pytest

from codex_engine.main import convert
from codex_engine.models import CodexManifest
from codex_engine.pipeline import run
from codex_engine.pipeline.ir import BBox, Line, Span, line_to_markdown

GOLD_PDFS = sorted((Path(__file__).resolve().parents[1] / "gold" / "pdfs").glob("[a-z]_*.pdf"))


@pytest.mark.parametrize("pdf", GOLD_PDFS, ids=lambda p: p.stem)
def test_v2_converts_gold_pdf(pdf):
    result = run(pdf)
    manifest = CodexManifest.model_validate(json.loads(result.manifest.to_json()))
    assert manifest.blocks, "v2 produced no blocks"
    for path, data in result.assets.items():
        assert not path.startswith("/") and ".." not in path
        assert data


def test_convert_pipeline_switch(monkeypatch):
    pdf = GOLD_PDFS[0]
    assert convert(pdf, pipeline="v2").blocks
    monkeypatch.setenv("CODEX_PIPELINE", "v2")
    assert convert(pdf).blocks
    with pytest.raises(ValueError):
        convert(pdf, pipeline="v9")


def test_line_to_markdown_keeps_spaces_outside_markers():
    b = BBox(0, 0, 10, 10)
    line = Line(spans=(Span("Hello ", b, 11, bold=True), Span("world", b, 11, italic=True)), bbox=b, page_index=0)
    assert line_to_markdown(line) == "**Hello** *world*"
    assert line.text == "Hello world"
