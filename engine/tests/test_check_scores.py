"""scripts/check_scores.py (CI quality gate): checker logic on fabricated reports."""
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_scores  # noqa: E402

MINIMUMS = {"text_f1": 0.99, "segmentation_f1": 0.93, "heading_f1": 0.95, "order": 0.98}


def _agg(**over):
    agg = {"documents": 3, "labelled_scored": 3, "converted": 3, "crashed": 0, "missing_pdf": 0,
           "text_f1": 0.999, "segmentation_f1": 0.957, "heading_f1": 0.978, "list_f1": None,
           "image_f1": 1.0, "order": 0.991}
    agg.update(over)
    return agg


def _thresholds(tmp_path, sets=None, targets=None):
    path = tmp_path / "thresholds.json"
    path.write_text(json.dumps({"acceptance_targets": targets or {"text_f1": 0.99},
                                "sets": sets or {"gold": MINIMUMS, "holdout": MINIMUMS}}))
    return path


def test_check_passes_at_and_above_minimum():
    rows = check_scores.check(_agg(segmentation_f1=0.93), MINIMUMS)
    assert all(r["ok"] for r in rows)
    assert [r["metric"] for r in rows][-2:] == ["crashed", "missing_pdf"]


def test_check_flags_regressions_missing_metrics_and_crashes():
    rows = check_scores.check(_agg(heading_f1=0.94, order=None, crashed=1), MINIMUMS)
    failed = {r["metric"] for r in rows if not r["ok"]}
    assert failed == {"heading_f1", "order", "crashed"}


def test_main_exits_nonzero_with_failure_table(tmp_path, capsys):
    reports = {"gold": _agg(), "holdout": _agg(segmentation_f1=0.90, text_f1=0.95)}
    rc = check_scores.main(["--thresholds", str(_thresholds(tmp_path))],
                           scorer=lambda doc_set, pipeline: reports[doc_set])
    out = capsys.readouterr().out
    assert rc == 1
    assert "QUALITY GATE FAILED: 2 check(s)" in out
    assert "| holdout | segmentation_f1 | 0.900 | 0.930 | FAIL |" in out
    assert "| holdout | text_f1 | 0.950 | 0.990 | FAIL |" in out
    failures = out.split("QUALITY GATE FAILED")[1]
    assert "| gold |" not in failures


def test_main_passes_and_respects_set_and_pipeline(tmp_path, capsys):
    calls = []

    def scorer(doc_set, pipeline):
        calls.append((doc_set, pipeline))
        return _agg()

    rc = check_scores.main(["--set", "holdout", "--thresholds", str(_thresholds(tmp_path))], scorer=scorer)
    assert rc == 0 and calls == [("holdout", "v2")]
    assert "Quality gate passed." in capsys.readouterr().out


def test_thresholds_below_acceptance_target_are_rejected(tmp_path, capsys):
    path = _thresholds(tmp_path, sets={"gold": {"text_f1": 0.95}})
    with pytest.raises(ValueError, match="acceptance target"):
        check_scores.load_thresholds(path)
    assert check_scores.main(["--thresholds", str(path)], scorer=lambda *a: _agg()) == 2


def test_missing_set_in_thresholds_is_an_error(tmp_path):
    path = _thresholds(tmp_path, sets={"gold": MINIMUMS})
    assert check_scores.main(["--set", "holdout", "--thresholds", str(path)], scorer=lambda *a: _agg()) == 2


def test_committed_thresholds_are_valid_and_cover_every_set():
    data = check_scores.load_thresholds()
    assert set(data["sets"]) == set(check_scores.SETS)
    assert set(check_scores.DEFAULT_SETS) == {"gold", "holdout"}
    for name, minimums in data["sets"].items():
        if name == "holdout_ocr":
            # scanned pages have no raster figures to score, so images are not gated
            assert set(minimums) == set(data["acceptance_targets"]) - {"image_f1"}
        else:
            assert set(minimums) == set(data["acceptance_targets"])
