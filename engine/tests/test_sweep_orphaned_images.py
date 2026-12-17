"""supabase/scripts/sweep_orphaned_images.py: dry-run default, production guard,
only folders of missing books are removed. All HTTP is mocked."""

import importlib.util
import json
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "sweep_orphaned_images", REPO_ROOT / "supabase" / "scripts" / "sweep_orphaned_images.py")
sw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sw)

KEY = "secret-test-key"
OWNER = "11111111-2222-4333-8444-555555555555"
LIVE = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
GONE = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"

# <owner>/<book>/p<N>/<file>, plus a stray top-level name that is not a UUID.
TREE = {
    "": [{"name": OWNER, "id": None}, {"name": "not-a-uuid", "id": None}],
    OWNER: [{"name": LIVE, "id": None}, {"name": GONE, "id": None}],
    f"{OWNER}/{GONE}": [{"name": "p1", "id": None}, {"name": "p2", "id": None}],
    f"{OWNER}/{GONE}/p1": [{"name": "a.webp", "id": "o1"}, {"name": "b.webp", "id": "o2"}],
    f"{OWNER}/{GONE}/p2": [{"name": "a.webp", "id": "o3"}],
    f"{OWNER}/{LIVE}": [{"name": "p1", "id": None}],
    f"{OWNER}/{LIVE}/p1": [{"name": "keep.webp", "id": "o4"}],
}


class Fake:
    def __init__(self, remove_status=200):
        self.calls = []
        self.removed = []
        self.remove_status = remove_status

    def __call__(self, request):
        assert request.headers["authorization"] == f"Bearer {KEY}"
        path = request.url.path
        self.calls.append((request.method, path))
        if request.method == "POST" and path == "/storage/v1/object/list/book_images":
            body = json.loads(request.content)
            return httpx.Response(200, json=TREE.get(body["prefix"], []))
        if request.method == "GET" and path == "/rest/v1/books":
            ids = request.url.params["id"].removeprefix("in.(").removesuffix(")").split(",")
            return httpx.Response(200, json=[{"id": i} for i in ids if i == LIVE])
        if request.method == "DELETE" and path == "/storage/v1/object/book_images":
            self.removed.extend(json.loads(request.content)["prefixes"])
            return httpx.Response(self.remove_status, json=[])
        pytest.fail(f"unexpected {request.method} {path}")


def _run(monkeypatch, fake, url="http://127.0.0.1:54321", **kw):
    monkeypatch.setenv("NEXT_PUBLIC_SUPABASE_URL", url)
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", KEY)
    with httpx.Client(transport=httpx.MockTransport(fake)) as client:
        return sw.run(client=client, **kw)


def test_dry_run_is_default_and_deletes_nothing(monkeypatch, capsys):
    fake = Fake()
    monkeypatch.setenv("NEXT_PUBLIC_SUPABASE_URL", "http://127.0.0.1:54321")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", KEY)
    real_client = httpx.Client
    monkeypatch.setattr(sw.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(fake)))
    assert sw.main([]) == 0
    assert not any(m == "DELETE" for m, _ in fake.calls)
    out = capsys.readouterr().out
    assert f"book {GONE}: 3 orphaned file(s) (dry run)" in out
    assert LIVE not in out
    assert "orphaned_folders 1" in out and "skipped_names 1" in out


@pytest.mark.parametrize("url", ["https://abcd.supabase.co", "http://10.0.0.5:54321"])
def test_refuses_non_local_without_flag(monkeypatch, url, capsys):
    monkeypatch.setenv("NEXT_PUBLIC_SUPABASE_URL", url)
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", KEY)
    monkeypatch.setattr(sw.httpx, "Client", lambda **kw: pytest.fail("no request expected"))
    assert sw.main(["--apply"]) == 2
    assert "i-know-this-is-production" in capsys.readouterr().out


def test_production_flag_allows_https_only():
    assert sw.check_target("https://abcd.supabase.co", True) == "https://abcd.supabase.co"
    with pytest.raises(sw.SweepError):
        sw.check_target("http://abcd.supabase.co", True)


def test_apply_removes_only_the_missing_book_folder(monkeypatch):
    fake = Fake()
    assert _run(monkeypatch, fake, apply=True, allow_production=False) == 0
    assert sorted(fake.removed) == sorted([f"{OWNER}/{GONE}/p1/a.webp", f"{OWNER}/{GONE}/p1/b.webp",
                                           f"{OWNER}/{GONE}/p2/a.webp"])


def test_apply_reports_removal_failures(monkeypatch, capsys):
    fake = Fake(remove_status=500)
    assert _run(monkeypatch, fake, apply=True, allow_production=False) == 1
    out = capsys.readouterr().out
    assert "failed 3" in out and KEY not in out
