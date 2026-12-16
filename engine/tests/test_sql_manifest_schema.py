"""Drift check for the manifest JSON Schema embedded in SQL (save_manifest's
pg_jsonschema check), plus behaviour checks of the tightened schema.

The embedded copy lives in the newest migration defining
public.codex_manifest_schema(); it must equal tighten(generated schema).
See supabase/scripts/sql_manifest_schema.py.
"""

import copy
import importlib.util
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "sql_manifest_schema", REPO_ROOT / "supabase" / "scripts" / "sql_manifest_schema.py")
sms = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sms)


def test_embedded_schema_matches_generated_schema():
    path, embedded = sms.embedded_schema()
    assert embedded == sms.expected_schema(), (
        f"{path.name} is stale: run python supabase/scripts/sql_manifest_schema.py "
        "and put the output in a new migration")


def test_check_cli_passes():
    assert sms.main(["--check"]) == 0


def test_schema_path_override(monkeypatch, tmp_path):
    custom = tmp_path / "codex.schema.json"
    custom.write_text(sms.find_generated_schema().read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("CODEX_SCHEMA_PATH", str(custom))
    assert sms.find_generated_schema() == custom
    monkeypatch.setenv("CODEX_SCHEMA_PATH", str(tmp_path / "missing.json"))
    with pytest.raises(FileNotFoundError):
        sms.find_generated_schema()


def test_check_detects_drift(monkeypatch, tmp_path):
    generated = json.loads(sms.find_generated_schema().read_text(encoding="utf-8"))
    changed = copy.deepcopy(generated)
    changed["$defs"]["CodexBlockType"]["enum"].append("table")
    custom = tmp_path / "codex.schema.json"
    custom.write_text(json.dumps(changed), encoding="utf-8")
    monkeypatch.setenv("CODEX_SCHEMA_PATH", str(custom))
    assert sms.main(["--check"]) == 1


def test_tighten_fails_loudly_on_unexpected_shape():
    generated = json.loads(sms.find_generated_schema().read_text(encoding="utf-8"))
    del generated["$defs"]["CodexBlock"]["properties"]["src"]
    with pytest.raises(KeyError):
        sms.tighten(generated)


# ---------------------------------------------------------------- behaviour (optional dependency)

BBOX = {"x0": 0, "y0": 0, "x1": 0, "y1": 0}


def _m(*blocks):
    return {"meta": {"title": "T", "author": "A", "base_size": 12}, "blocks": list(blocks)}


def _b(id_="b-1", type_="p", content="x", **kw):
    return {"id": id_, "type": type_, "content": content, "bbox": BBOX, **kw}


VALID = [
    _m(_b()),
    _m(_b("0f8fad5b-d9cb-469f-a165-70867728950e", "h1", "Parser id")),
    _m(_b(properties={"hidden": True})),
    _m(_b("i", "image", "", src="assets/a_1.png", alt="cat")),
    _m(_b("w", "widget", "", properties={"kind": "youtube", "video_id": "dQw4w9WgXcQ", "title": "T"})),
]
INVALID = [
    {"blocks": []},
    _m({"type": "p", "content": "x", "bbox": BBOX}),
    _m(_b("a b")),
    _m(_b("x" * 65)),
    _m(_b(type_="video")),
    _m(_b(content="x" * 20001)),
    _m(_b("i", "image", "", src="https://evil.example/a.webp")),
    _m(_b("i", "image", "", src="assets/../a.webp")),
    _m(_b("i", "image", "", src="assets/a.svg")),
    _m(_b("i", "image", "", src="assets/a.webp", alt="a" * 501)),
    _m(_b(properties={"hidden": "yes"})),
    _m(_b("w", "widget", "", properties={"kind": "vimeo", "video_id": "dQw4w9WgXcQ"})),
    _m(_b("w", "widget", "", properties={"kind": "youtube", "video_id": "short"})),
    _m(_b("w", "widget", "", properties={"kind": "youtube", "video_id": "dQw4w9WgXcQ", "autoplay": True})),
    _m(_b("w", "widget", "<iframe>", properties={"kind": "youtube", "video_id": "dQw4w9WgXcQ"})),
    _m(_b("w", "widget", "")),
]


@pytest.mark.parametrize("manifest", VALID)
def test_tightened_schema_accepts(manifest):
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(manifest, sms.expected_schema())


@pytest.mark.parametrize("manifest", INVALID)
def test_tightened_schema_rejects(manifest):
    jsonschema = pytest.importorskip("jsonschema")
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(manifest, sms.expected_schema())
