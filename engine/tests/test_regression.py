import json
from pathlib import Path
from typer.testing import CliRunner
from codex_engine.main import app

runner = CliRunner()

def test_regression(tmp_path):
    """Legacy golden-master test for the v1 parser, pinned explicitly to ``--pipeline v1``.

    v2 (the default) is regression-tested by the gold and holdout sets instead
    (scripts/check_scores.py, engine/gold/thresholds.json).
    """
    fixtures_dir = Path(__file__).parent / "fixtures"
    pdf_path = fixtures_dir / "regression.pdf"
    expected_path = fixtures_dir / "regression_expected.json"
    
    assert pdf_path.exists(), "Regression PDF fixture missing"
    assert expected_path.exists(), "Regression expected JSON fixture missing"
    
    output_path = tmp_path / "output.json"
    
    # Run the full v1 pipeline via the CLI entrypoint
    result = runner.invoke(app, [str(pdf_path), "--output", str(output_path), "--pipeline", "v1"])
    assert result.exit_code == 0, f"Command failed with {result.exit_code}: {result.stdout}"
    
    with open(expected_path, "r", encoding="utf-8") as f:
        expected = json.load(f)
        
    with open(output_path, "r", encoding="utf-8") as f:
        actual = json.load(f)
        
    # Strip runtime-generated UUIDs from blocks before comparison
    for block in expected.get("blocks", []):
        block.pop("id", None)
    for block in actual.get("blocks", []):
        block.pop("id", None)
        
    # block_map is a runtime-only lookup and must never be serialized
    assert "block_map" not in actual

    assert actual == expected, "Parsed JSON does not match the expected golden master"
