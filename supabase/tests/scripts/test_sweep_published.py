"""supabase/scripts/sweep_orphaned_images.py --scope published|all: only
published/<book>/<publication>/ folders without a publication row, and only
when their files are older than the minimum age. All HTTP is mocked.

Run: python -m pytest supabase/tests/scripts
(The images-only behaviour is covered by engine/tests/test_sweep_orphaned_images.py.)
"""

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "sweep_orphaned_images", REPO_ROOT / "supabase" / "scripts" / "sweep_orphaned_images.py")
sw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sw)

KEY = "secret-test-key"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
OLD = "2026-12-17T09:00:00.000Z"
FRESH = "2026-12-17T11:55:00.000Z"

BOOK = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
LIVE_PUB = "11111111-0000-4000-8000-000000000001"   # has a row
GONE_PUB = "11111111-0000-4000-8000-000000000002"   # no row, old files: removed
BUSY_PUB = "11111111-0000-4000-8000-000000000003"   # no row, fresh file: publish in flight


def f(name, ts=OLD):
    return {"name": name, "id": f"id-{name}", "created_at": ts, "updated_at": ts}


PUBLISHED = {
    "": [{"name": BOOK, "id": None}, {"name": "junk", "id": None}],
    BOOK: [{"name": LIVE_PUB, "id": None}, {"name": GONE_PUB, "id": None}, {"name": BUSY_PUB, "id": None}],
    f"{BOOK}/{GONE_PUB}": [f("cover.webp"), {"name": "assets", "id": None}],
    f"{BOOK}/{GONE_PUB}/assets": [f("a.webp"), f("b.png")],
    f"{BOOK}/{BUSY_PUB}": [{"name": "assets", "id": None}],
    f"{BOOK}/{BUSY_PUB}/assets": [f("a.webp"), f("c.webp", FRESH)],
    f"{BOOK}/{LIVE_PUB}": [f("cover.webp")],
}


class Fake:
    def __init__(self, remove_status=200):
        self.calls = []
        self.removed = {}
        self.remove_status = remove_status

    def __call__(self, request):
        assert request.headers["authorization"] == f"Bearer {KEY}"
        path = request.url.path
        self.calls.append((request.method, path))
        if request.method == "POST" and path == "/storage/v1/object/list/published":
            return httpx.Response(200, json=PUBLISHED.get(json.loads(request.content)["prefix"], []))
        if request.method == "POST" and path == "/storage/v1/object/list/book_images":
            return httpx.Response(200, json=[])
        if request.method == "GET" and path == "/rest/v1/publications":
            ids = request.url.params["id"].removeprefix("in.(").removesuffix(")").split(",")
            return httpx.Response(200, json=[{"id": i} for i in ids if i == LIVE_PUB])
        if request.method == "GET" and path == "/rest/v1/books":
            return httpx.Response(200, json=[])
        if request.method == "DELETE" and path.startswith("/storage/v1/object/"):
            bucket = path.rsplit("/", 1)[1]
            self.removed.setdefault(bucket, []).extend(json.loads(request.content)["prefixes"])
            return httpx.Response(self.remove_status, json=[])
        pytest.fail(f"unexpected {request.method} {path}")


def _run(monkeypatch, fake, **kw):
    monkeypatch.setenv("NEXT_PUBLIC_SUPABASE_URL", "http://127.0.0.1:54321")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", KEY)
    with httpx.Client(transport=httpx.MockTransport(fake)) as client:
        return sw.run(client=client, now=NOW, **kw)


def test_default_scope_does_not_touch_published(monkeypatch):
    fake = Fake()
    assert _run(monkeypatch, fake, apply=True, allow_production=False) == 0
    assert not any("published" in p or "publications" in p for _, p in fake.calls)


def test_dry_run_reports_and_deletes_nothing(monkeypatch, capsys):
    fake = Fake()
    assert _run(monkeypatch, fake, apply=False, allow_production=False, scope="published") == 0
    assert not any(m == "DELETE" for m, _ in fake.calls)
    out = capsys.readouterr().out
    assert f"publication {GONE_PUB} (book {BOOK}): 3 orphaned file(s) (dry run)" in out
    assert f"publication {BUSY_PUB} (book {BOOK}): changed recently, left alone" in out
    assert LIVE_PUB not in out
    assert "orphaned_publications 1" in out and "published_recent 1" in out and "skipped_names 1" in out


def test_apply_removes_only_the_settled_orphan(monkeypatch):
    fake = Fake()
    assert _run(monkeypatch, fake, apply=True, allow_production=False, scope="published") == 0
    assert sorted(fake.removed["published"]) == sorted([
        f"{BOOK}/{GONE_PUB}/cover.webp", f"{BOOK}/{GONE_PUB}/assets/a.webp", f"{BOOK}/{GONE_PUB}/assets/b.png"])
    assert "book_images" not in fake.removed


def test_min_age_zero_also_takes_recent_folders(monkeypatch):
    fake = Fake()
    assert _run(monkeypatch, fake, apply=True, allow_production=False, scope="published",
                min_age=timedelta(0)) == 0
    assert f"{BOOK}/{BUSY_PUB}/assets/c.webp" in fake.removed["published"]
    assert not any(LIVE_PUB in p for p in fake.removed["published"])


def test_scope_all_runs_both(monkeypatch):
    fake = Fake()
    assert _run(monkeypatch, fake, apply=False, allow_production=False, scope="all") == 0
    called = {p for _, p in fake.calls}
    assert "/storage/v1/object/list/book_images" in called and "/storage/v1/object/list/published" in called


def test_removal_failure_is_reported(monkeypatch, capsys):
    fake = Fake(remove_status=500)
    assert _run(monkeypatch, fake, apply=True, allow_production=False, scope="published") == 1
    out = capsys.readouterr().out
    assert "failed 3" in out and KEY not in out


def test_unreadable_timestamps_count_as_recent():
    assert not sw.is_settled([("x", {"name": "x"})], NOW, timedelta(minutes=60))
    assert sw.is_settled([("x", {"created_at": OLD, "updated_at": OLD})], NOW, timedelta(minutes=60))


def test_unknown_scope_is_refused(monkeypatch):
    with pytest.raises(sw.SweepError):
        _run(monkeypatch, Fake(), apply=False, allow_production=False, scope="everything")


def test_cli_parses_scope_and_min_age(monkeypatch):
    seen = {}
    monkeypatch.setattr(sw, "run", lambda apply, prod, **kw: seen.update(kw, apply=apply) or 0)
    assert sw.main(["--scope", "all", "--min-age-minutes", "5"]) == 0
    assert seen == {"scope": "all", "min_age": timedelta(minutes=5), "apply": False}
