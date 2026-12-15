"""CLI wiring of the optional AI enhancer: ``parse --enhance {none,simulated,anthropic}``.

Only the simulated client and a missing-key Anthropic client are used: no network.
"""
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from codex_engine import main as cli
from codex_engine.pipeline import enhance as E

runner = CliRunner()
PDF = Path(__file__).resolve().parents[1] / "gold" / "pdfs" / "a_simple_prose.pdf"


def _blocks(path: Path) -> list:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [(b["type"], b["content"]) for b in data["blocks"]]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("CODEX_PIPELINE", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def test_simulated_enhancer_runs_and_prints_usage(tmp_path):
    out = tmp_path / "m.json"
    res = runner.invoke(cli.app, [str(PDF), "-o", str(out), "--enhance", "simulated"])
    assert res.exit_code == 0, res.output
    assert out.exists() and _blocks(out)
    assert "AI enhancer: simulated (simulated-heuristic)" in res.output
    assert "requests 1" in res.output
    assert "estimated cost: n/a" in res.output


def test_simulated_enhancer_is_passed_to_the_pipeline(tmp_path, monkeypatch):
    calls = []
    real = E.build_enhancer

    def spy(mode, *, model=None, options=None):
        enh = real(mode, model=model, options=options)
        calls.append((mode, model, enh))
        return enh

    monkeypatch.setattr(E, "build_enhancer", spy)
    res = runner.invoke(cli.app, [str(PDF), "-o", str(tmp_path / "m.json"),
                                  "--enhance", "simulated", "--enhance-model", "some-model"])
    assert res.exit_code == 0, res.output
    (mode, model, enh), = calls
    assert (mode, model) == ("simulated", "some-model")
    assert enh.runs == 1 and enh.last_result is not None


def test_anthropic_without_key_warns_and_converts_without_enhancer(tmp_path):
    plain, enhanced = tmp_path / "plain.json", tmp_path / "enh.json"
    assert runner.invoke(cli.app, [str(PDF), "-o", str(plain)]).exit_code == 0
    res = runner.invoke(cli.app, [str(PDF), "-o", str(enhanced), "--enhance", "anthropic"])
    assert res.exit_code == 0, res.output
    assert "AI enhancer unavailable" in res.output
    assert "AI enhancer:" not in res.output  # no usage summary: nothing ran
    assert _blocks(enhanced) == _blocks(plain)


def test_default_never_builds_an_enhancer(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("build_enhancer must not be called without --enhance")

    monkeypatch.setattr(E, "build_enhancer", boom)
    res = runner.invoke(cli.app, [str(PDF), "-o", str(tmp_path / "m.json")])
    assert res.exit_code == 0, res.output
    assert "AI enhancer" not in res.output


@pytest.mark.parametrize("args, env", [
    (["--enhance", "simulated", "--pipeline", "v1"], None),
    (["--enhance", "simulated"], "v1"),
    (["--enhance", "bogus"], None),
    (["--enhance-model", "x"], None),
])
def test_usage_errors(tmp_path, monkeypatch, args, env):
    if env:
        monkeypatch.setenv("CODEX_PIPELINE", env)
    out = tmp_path / "m.json"
    res = runner.invoke(cli.app, [str(PDF), "-o", str(out), *args])
    assert res.exit_code == 2, res.output
    assert not out.exists()


def test_convert_with_assets_rejects_enhancer_on_v1():
    enh = E.build_enhancer("simulated")
    with pytest.raises(ValueError):
        cli.convert_with_assets(PDF, pipeline="v1", enhancer=enh)
