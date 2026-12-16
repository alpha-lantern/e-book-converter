"""
Tests for scripts/dev_worker.py: the localhost guard, job selection, locking,
step construction (secrets kept out of the parse step) and the failure path.

No network: HTTP is served by httpx.MockTransport and steps by a fake runner.
"""

import sys
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import dev_worker as dw  # noqa: E402

OWNER = "11111111-2222-4333-8444-555555555555"
BOOK_A = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
BOOK_B = "bbbbbbbb-bbbb-4ccc-8ddd-eeeeeeeeeeee"
FILE_ID = "99999999-8888-4777-8666-555555555555"
PATH = f"{OWNER}/my-book_{FILE_ID}.pdf"
LOCAL = "http://127.0.0.1:54321"
PDF_URL = f"{LOCAL}/storage/v1/object/public/raw_pdfs/{PATH}"
KEY = "local-test-key"
CFG = dw.Config(url=LOCAL, key=KEY)


def _book(book_id=BOOK_A, status="processing", url=PDF_URL):
    return {"id": book_id, "owner_id": OWNER, "original_pdf_url": url, "status": status}


def _req(req_id, book_id=BOOK_A, at="2026-12-16T10:00:00+00:00"):
    return {"id": req_id, "book_id": book_id, "requested_at": at}


# --------------------------------------------------------------------------- localhost guard


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:54321", "http://localhost:54321/", "http://host.docker.internal:54321",
            "http://[::1]:54321"],
)
def test_local_urls_are_accepted(url):
    assert dw.require_local_url(url) == url.rstrip("/")


@pytest.mark.parametrize(
    "url", ["https://abcdefgh.supabase.co", "http://127.0.0.1.evil.test", "http://localhost.example.com",
            "ftp://localhost", "http://10.0.0.5:54321", "", None],
)
def test_remote_or_missing_urls_are_refused(url):
    with pytest.raises(dw.WorkerError):
        dw.require_local_url(url)


def test_load_config_ignores_next_public_url_and_requires_key():
    with pytest.raises(dw.WorkerError):
        dw.load_config({"NEXT_PUBLIC_SUPABASE_URL": LOCAL, "SUPABASE_SERVICE_ROLE_KEY": KEY})
    with pytest.raises(dw.WorkerError):
        dw.load_config({"SUPABASE_URL": LOCAL})
    cfg = dw.load_config({"API_URL": LOCAL, "SERVICE_ROLE_KEY": KEY})
    assert cfg == CFG
    assert KEY not in repr(cfg)


def test_load_config_refuses_remote_even_with_key():
    with pytest.raises(dw.WorkerError, match="LOCAL"):
        dw.load_config({"SUPABASE_URL": "https://prod.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": KEY})


# --------------------------------------------------------------------------- selection


def test_selects_processing_books_with_a_request():
    jobs = dw.select_jobs([_book()], [_req("r1")], set(), log=lambda _m: None)
    assert jobs == [dw.Job(BOOK_A, "r1", PATH)]


def test_skips_books_without_request_or_not_processing():
    books = [_book(BOOK_A), _book(BOOK_B, status="completed")]
    assert dw.select_jobs(books, [_req("r2", BOOK_B)], set()) == []


def test_uses_newest_request_and_skips_attempted():
    reqs = [_req("old", at="2026-12-16T09:00:00+00:00"), _req("new", at="2026-12-16T11:00:00+00:00")]
    [job] = dw.select_jobs([_book()], reqs, set())
    assert job.request_id == "new"
    assert dw.select_jobs([_book()], reqs, {"new"}) == []
    # A fresh request_parse() call creates a new request: picked up again.
    reqs.append(_req("newer", at="2026-12-16T12:00:00+00:00"))
    assert [j.request_id for j in dw.select_jobs([_book()], reqs, {"new"})] == ["newer"]


def test_orders_jobs_oldest_request_first():
    books = [_book(BOOK_A), _book(BOOK_B)]
    reqs = [_req("ra", BOOK_A, "2026-12-16T12:00:00+00:00"), _req("rb", BOOK_B, "2026-12-16T08:00:00+00:00")]
    assert [j.book_id for j in dw.select_jobs(books, reqs, set())] == [BOOK_B, BOOK_A]


@pytest.mark.parametrize(
    "url", [None, "https://x.test/other/file.pdf", f"{LOCAL}/storage/v1/object/public/raw_pdfs/../etc/passwd",
            f"{LOCAL}/storage/v1/object/public/raw_pdfs/{OWNER}/x;rm -rf.pdf"],
)
def test_invalid_pdf_path_is_skipped_and_marked_attempted(url):
    attempted: set[str] = set()
    logs: list[str] = []
    assert dw.select_jobs([_book(url=url)], [_req("r1")], attempted, log=logs.append) == []
    assert attempted == {"r1"} and logs


def test_storage_path_strips_query():
    assert dw.storage_path_from_url(PDF_URL + "?t=1") == PATH


# --------------------------------------------------------------------------- locking


def test_lock_is_exclusive_and_released(tmp_path):
    path = tmp_path / "w.lock"
    first = dw.WorkerLock(path)
    first.acquire()
    with pytest.raises(dw.AlreadyRunning):
        dw.WorkerLock(path).acquire()
    first.release()
    with dw.WorkerLock(path):
        pass


def test_lock_path_depends_on_stack_url():
    assert dw.WorkerLock.default_path(LOCAL) != dw.WorkerLock.default_path("http://localhost:64321")


# --------------------------------------------------------------------------- steps


def test_parse_step_gets_no_secrets(tmp_path):
    env = {"PATH": "/usr/bin", "HOME": "/home/x", "NEXT_PUBLIC_SUPABASE_URL": "https://prod.supabase.co",
           "SUPABASE_SERVICE_ROLE_KEY": "prod", "GEMINI_API_KEY": "g", "GITHUB_PAT": "p", "JWT_SECRET": "j"}
    steps = dw.build_steps(dw.Job(BOOK_A, "r1", PATH), CFG, tmp_path, "py", env)
    parse = steps["parse"].env
    assert parse["PATH"] == "/usr/bin" and parse["CODEX_PIPELINE"] == "v2"
    assert not any(dw.is_secret_name(k) for k in parse)
    assert KEY not in parse.values()
    for name in ("download", "sync", "mark_failed"):
        e = steps[name].env
        # Always the local stack, never the inherited production values.
        assert e["NEXT_PUBLIC_SUPABASE_URL"] == LOCAL and e["SUPABASE_SERVICE_ROLE_KEY"] == KEY
        assert "GEMINI_API_KEY" not in e and "GITHUB_PAT" not in e
    assert steps["download"].argv[1:4] == [str(dw.SCRIPTS_DIR / "download_pdf.py"), BOOK_A, PATH]
    assert steps["parse"].argv[1:3] == ["-m", "codex_engine.main"]
    assert steps["sync"].argv[2] == BOOK_A
    assert steps["mark_failed"].argv[2:] == ["--mark-failed", BOOK_A]


def _runner(fail_at=None):
    calls: list[str] = []

    def run(step):
        calls.append(step.name)
        return 1 if step.name == fail_at else 0

    return run, calls


def test_run_job_success():
    run, calls = _runner()
    assert dw.run_job(dw.Job(BOOK_A, "r1", PATH), CFG, runner=run, base_env={}, log=lambda _m: None)
    assert calls == ["download", "parse", "sync"]


def test_failed_download_does_not_mark_failed():
    run, calls = _runner("download")
    assert not dw.run_job(dw.Job(BOOK_A, "r1", PATH), CFG, runner=run, base_env={}, log=lambda _m: None)
    assert calls == ["download"]


def test_failed_parse_marks_failed():
    run, calls = _runner("parse")
    assert not dw.run_job(dw.Job(BOOK_A, "r1", PATH), CFG, runner=run, base_env={}, log=lambda _m: None)
    assert calls == ["download", "parse", "mark_failed"]


# --------------------------------------------------------------------------- polling


def test_poll_once_fetches_claims_and_runs():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.headers["apikey"] == KEY
        if request.url.path == "/rest/v1/books":
            assert request.url.params["status"] == "eq.processing"
            return httpx.Response(200, json=[_book()])
        assert request.url.path == "/rest/v1/parse_requests"
        assert request.url.params["book_id"] == f"in.({BOOK_A})"
        return httpx.Response(200, json=[_req("r1")])

    run, calls = _runner()
    attempted: set[str] = set()
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert dw.poll_once(client, CFG, attempted, runner=run, log=lambda _m: None) == 1
        assert dw.poll_once(client, CFG, attempted, runner=run, log=lambda _m: None) == 0
    assert attempted == {"r1"} and calls == ["download", "parse", "sync"]


def test_poll_once_with_no_books_skips_request_query():
    def handler(request):
        assert request.url.path == "/rest/v1/books"
        return httpx.Response(200, json=[])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert dw.poll_once(client, CFG, set(), runner=_runner()[0]) == 0


def test_main_refuses_remote_url(monkeypatch, capsys):
    monkeypatch.setenv("SUPABASE_URL", "https://prod.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "should-not-print")
    assert dw.main(["--once"]) == 2
    out = capsys.readouterr()
    assert "LOCAL" in out.err and "should-not-print" not in out.err + out.out
