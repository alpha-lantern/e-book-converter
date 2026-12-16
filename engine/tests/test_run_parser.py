"""scripts/run_parser.py delegates storage, progress and failures to sync_manifest.

No network: the download is replaced by a local fixture copy and the
sync_manifest calls are recorded.
"""

import json
import shutil
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import run_parser  # noqa: E402

BOOK = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
FIXTURE = Path(__file__).parent / "fixtures" / "regression.pdf"


@pytest.fixture
def recorded(monkeypatch):
    calls = []
    monkeypatch.setenv("NEXT_PUBLIC_SUPABASE_URL", "https://project.example.test")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "secret-test-key")
    monkeypatch.setattr(run_parser, "create_client", lambda url, key: object())
    monkeypatch.setattr(run_parser.sync_manifest, "report_stage",
                        lambda book_id, stage: calls.append(("stage", book_id, stage)) or True)
    monkeypatch.setattr(run_parser.sync_manifest, "mark_failed",
                        lambda book_id: calls.append(("failed", book_id)))
    return calls


def test_run_parser_stores_through_sync_manifest(monkeypatch, recorded):
    monkeypatch.setattr(run_parser, "download_pdf", lambda client, src, dest: shutil.copyfile(FIXTURE, dest))

    def fake_sync(book_id, manifest_path):
        with open(manifest_path, encoding="utf-8") as fh:
            data = json.load(fh)
        recorded.append(("sync", book_id, bool(data.get("blocks"))))
        return "completed"

    monkeypatch.setattr(run_parser.sync_manifest, "sync_manifest", fake_sync)
    result = CliRunner().invoke(run_parser.app, ["raw_pdfs/x/y.pdf", BOOK])
    assert result.exit_code == 0, result.output
    assert recorded == [("stage", BOOK, "downloading"), ("stage", BOOK, "converting"), ("sync", BOOK, True)]


def test_run_parser_marks_failed_on_error(monkeypatch, recorded):
    def boom(client, src, dest):
        raise RuntimeError("download failed")

    monkeypatch.setattr(run_parser, "download_pdf", boom)
    monkeypatch.setattr(run_parser.sync_manifest, "sync_manifest",
                        lambda *a: pytest.fail("nothing may be stored"))
    result = CliRunner().invoke(run_parser.app, ["raw_pdfs/x/y.pdf", BOOK])
    assert result.exit_code == 1
    assert recorded[-1] == ("failed", BOOK)
