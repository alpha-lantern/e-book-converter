"""Unit tests for the v2 assemble stage (StructBlock list -> manifest + assets)."""
import json

import pytest

from codex_engine.models import CodexManifest
from codex_engine.pipeline.assemble import IMAGE_ID_RE, asset_path, to_manifest
from codex_engine.pipeline.ir import BBox, BlockKind, Document, ImageRef, ListInfo, StructBlock

B = BBox(10, 20, 110, 40)
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 fake"


def doc(**kw) -> Document:
    return Document(pages=(), **kw)


def heading(text, level, page=0):
    return StructBlock(BlockKind.HEADING, text, page, B, level=level, font_size=20.0)


def para(text, page=0, size=11.0):
    return StructBlock(BlockKind.PARAGRAPH, text, page, B, font_size=size)


def li(text, list_id, ordered=False, depth=0, page=0):
    return StructBlock(BlockKind.LIST_ITEM, text, page, B, font_size=11.0,
                       list_info=ListInfo(ordered=ordered, list_id=list_id, depth=depth, marker="•"))


def image(image_id="p1-img1", alt="A cat", data=WEBP, mime="image/webp", w=400, h=200, page=0):
    ref = ImageRef(image_id=image_id, bbox=B, page_index=page, data=data, mime=mime, width_px=w, height_px=h)
    return StructBlock(BlockKind.IMAGE, alt, page, B, image=ref)


def dump(result) -> dict:
    """Round-trip through JSON and re-validate, as the sync script does."""
    data = json.loads(result.manifest.to_json())
    CodexManifest.model_validate(data)
    return data


def test_full_mapping_and_one_based_pages():
    blocks = [
        heading("Intro", 1),
        para("Hello **world**"),
        li("first", 7, ordered=True),
        li("nested", 7, ordered=True, depth=1, page=1),
        image(page=1),
        StructBlock(BlockKind.CAPTION, "Figure 1: *a cat*", 1, B, font_size=9.0),
        heading("Deep", 5, page=2),
    ]
    data = dump(to_manifest(blocks, doc(), "my_book"))
    types = [b["type"] for b in data["blocks"]]
    assert types == ["h1", "p", "li", "li", "image", "caption", "h5"]
    assert [b["page"] for b in data["blocks"]] == [1, 1, 1, 2, 2, 2, 3]
    assert data["blocks"][1]["content"] == "Hello **world**"
    assert data["blocks"][2]["list"] == {"ordered": True, "list_id": 7, "depth": 0}
    assert data["blocks"][3]["list"]["depth"] == 1
    assert "marker" not in data["blocks"][2]["list"]
    assert "list" not in data["blocks"][1]
    assert data["blocks"][5]["content"] == "Figure 1: *a cat*"


def test_image_block_and_asset():
    result = to_manifest([image()], doc(), "b")
    data = dump(result)
    img = data["blocks"][0]
    assert img["src"] == "assets/p1-img1.webp"
    assert img["alt"] == "A cat"
    assert img["aspect_ratio"] == pytest.approx(2.0)
    assert result.assets == {"assets/p1-img1.webp": WEBP}


def test_image_without_pixel_size_uses_bbox_ratio():
    data = dump(to_manifest([image(w=0, h=0)], doc(), "b"))
    assert data["blocks"][0]["aspect_ratio"] == pytest.approx(B.width / B.height)


@pytest.mark.parametrize("bad_id", ["../evil", "a/b", "..", ".hidden", "a.b", "a\\b", "", "-x", "x" * 65, "p1 img"])
def test_unsafe_image_ids_are_dropped_with_warning(bad_id):
    result = to_manifest([image(image_id=bad_id), para("text")], doc(), "b")
    data = dump(result)
    assert [b["type"] for b in data["blocks"]] == ["p"]
    assert result.assets == {}
    assert any(w.startswith("image_skipped:") for w in data["meta"]["warnings"])


@pytest.mark.parametrize("bad_id", ["../evil", "a/b", "..", "a.b"])
def test_asset_path_rejects_unsafe_ids(bad_id):
    with pytest.raises(ValueError):
        asset_path(bad_id)


def test_image_id_pattern_accepts_expected_ids():
    for ok in ["p1-img1", "p12-img3", "img_7", "A1"]:
        assert IMAGE_ID_RE.match(ok)


def test_non_webp_and_empty_images_are_dropped():
    result = to_manifest([image(mime="image/png"), image(image_id="p2-img1", data=b"")], doc(), "b")
    assert result.manifest.blocks == []
    assert result.assets == {}
    assert len(result.manifest.meta.warnings) == 2


def test_duplicate_image_id_with_different_bytes_is_dropped():
    result = to_manifest([image(), image(data=WEBP + b"x")], doc(), "b")
    assert len(result.manifest.blocks) == 1
    assert result.assets["assets/p1-img1.webp"] == WEBP


def test_chapters_from_h1_h2():
    blocks = [heading("**Part** One", 1), heading("Ch 1", 2, page=1), heading("Sub", 3, page=2), para("x")]
    chapters = to_manifest(blocks, doc(), "b").manifest.meta.chapters
    assert [(c.title, c.page) for c in chapters] == [("Part One", 1), ("Ch 1", 2)]


def test_chapters_fall_back_to_h3():
    blocks = [heading("A", 3), para("x"), heading("B", 3, page=4), heading("small", 4)]
    chapters = to_manifest(blocks, doc(), "b").manifest.meta.chapters
    assert [(c.title, c.page) for c in chapters] == [("A", 1), ("B", 5)]


def test_heading_level_is_clamped():
    blocks = [heading("x", 9), heading("y", 0), heading("z", None)]
    types = [b.type.value for b in to_manifest(blocks, doc(), "b").manifest.blocks]
    assert types == ["h6", "h1", "h2"]


def test_base_size_is_dominant_paragraph_size():
    blocks = [para("short", size=9.0), para("a much longer body paragraph", size=11.0), heading("H", 1)]
    assert to_manifest(blocks, doc(), "b").manifest.meta.base_size == 11.0
    assert to_manifest([heading("H", 1)], doc(), "b").manifest.meta.base_size == 12.0


def test_warnings_and_metadata_are_copied():
    d = doc(title="Real Title", author="Ann", warnings=("no_text_layer: pages 1-3 contain no text",))
    data = dump(to_manifest([], d, "file_name"))
    assert data["meta"]["warnings"] == ["no_text_layer: pages 1-3 contain no text"]
    assert data["meta"]["title"] == "Real Title"
    assert data["meta"]["author"] == "Ann"


def test_no_warnings_key_when_clean():
    data = dump(to_manifest([para("x")], doc(), "my_book"))
    assert "warnings" not in data["meta"]
    assert data["meta"]["title"] == "My Book"


def test_list_item_without_list_info_becomes_paragraph():
    blocks = [StructBlock(BlockKind.LIST_ITEM, "orphan", 0, B)]
    assert to_manifest(blocks, doc(), "b").manifest.blocks[0].type.value == "p"


# ------------------------------------------------------------------ CLI: assets next to the manifest

from pathlib import Path  # noqa: E402

from typer.testing import CliRunner  # noqa: E402

from codex_engine import main as cli  # noqa: E402

GOLD_PDF = Path(__file__).resolve().parents[1] / "gold" / "pdfs" / "a_simple_prose.pdf"


def _fake_run(pdf_path):
    return to_manifest([para("x"), image()], doc(), "fake")


def test_write_assets_writes_next_to_manifest(tmp_path):
    (tmp_path / "out").mkdir()
    n = cli.write_assets(tmp_path / "out" / "m.json", {"assets/p1-img1.webp": WEBP})
    assert n == 1
    assert (tmp_path / "out" / "assets" / "p1-img1.webp").read_bytes() == WEBP


@pytest.mark.parametrize("rel", ["assets/../x.webp", "../x.webp", "assets/a/b.webp", "/etc/x.webp",
                                 "assets/x.png", "assets/.webp", "x.webp", "assets/a.b.webp"])
def test_write_assets_rejects_unsafe_paths(tmp_path, rel):
    with pytest.raises(ValueError):
        cli.write_assets(tmp_path / "m.json", {rel: WEBP})
    assert not (tmp_path / "assets").exists()


def test_parse_cli_v2_writes_assets(tmp_path, monkeypatch):
    import codex_engine.pipeline as pipeline_pkg

    monkeypatch.setattr(pipeline_pkg, "run", _fake_run)
    out = tmp_path / "manifest.json"
    res = CliRunner().invoke(cli.app, [str(GOLD_PDF), "--output", str(out), "--pipeline", "v2"])
    assert res.exit_code == 0, res.output
    data = json.loads(out.read_text())
    assert data["blocks"][1]["src"] == "assets/p1-img1.webp"
    assert (tmp_path / "assets" / "p1-img1.webp").read_bytes() == WEBP


def test_parse_cli_v1_writes_no_assets(tmp_path):
    out = tmp_path / "manifest.json"
    res = CliRunner().invoke(cli.app, [str(GOLD_PDF), "--output", str(out), "--pipeline", "v1"])
    assert res.exit_code == 0, res.output
    assert json.loads(out.read_text())["blocks"]
    assert not (tmp_path / "assets").exists()


def test_convert_with_assets_v1_matches_convert():
    manifest, assets = cli.convert_with_assets(GOLD_PDF, pipeline="v1")
    assert assets == {}
    assert [b.content for b in manifest.blocks] == [b.content for b in cli.convert(GOLD_PDF, pipeline="v1").blocks]
