"""supabase/scripts/backfill_book_images.py: dry-run default, production guard,
copy paths. All HTTP is mocked."""

import importlib.util
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "backfill_book_images", REPO_ROOT / "supabase" / "scripts" / "backfill_book_images.py")
bf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bf)

OWNER = "11111111-2222-4333-8444-555555555555"
BOOK = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
KEY = "secret-test-key"
WEBP = b"RIFF\x20\x00\x00\x00WEBPVP8 " + b"\x00" * 20
ROW = {"book_id": BOOK, "books": {"owner_id": OWNER},
       "manifest": {"blocks": [{"type": "image", "src": "assets/a.webp"},
                               {"type": "image", "src": "assets/a.webp"},
                               {"type": "image", "src": "https://elsewhere.example/x.webp"},
                               {"type": "p", "content": "x"}]}}


class Fake:
    def __init__(self, source_status=200, body=WEBP):
        self.calls = []
        self.source_status = source_status
        self.body = body

    def __call__(self, request):
        self.calls.append((request.method, request.url.path))
        if request.url.path == "/rest/v1/manifest_versions":
            assert request.url.params["select"] == "book_id,manifest,books(owner_id)"
            return httpx.Response(200, json=[ROW])
        if request.method == "GET":
            return httpx.Response(self.source_status, content=self.body)
        assert request.headers["x-upsert"] == "true"
        return httpx.Response(200, json={})


def _run(monkeypatch, fake, url="http://127.0.0.1:54321", **kw):
    monkeypatch.setenv("NEXT_PUBLIC_SUPABASE_URL", url)
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", KEY)
    with httpx.Client(transport=httpx.MockTransport(fake)) as client:
        return bf.run(client=client, **kw)


def test_dry_run_is_default_and_writes_nothing(monkeypatch, capsys):
    fake = Fake()
    monkeypatch.setenv("NEXT_PUBLIC_SUPABASE_URL", "http://127.0.0.1:54321")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", KEY)
    real_client = httpx.Client
    monkeypatch.setattr(bf.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(fake)))
    assert bf.main([]) == 0
    assert fake.calls == [("GET", "/rest/v1/manifest_versions")]
    assert "dry run" in capsys.readouterr().out


@pytest.mark.parametrize("url", ["https://abcd.supabase.co", "http://10.0.0.5:54321"])
def test_refuses_non_local_without_flag(monkeypatch, url, capsys):
    monkeypatch.setenv("NEXT_PUBLIC_SUPABASE_URL", url)
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", KEY)
    monkeypatch.setattr(bf.httpx, "Client", lambda **kw: pytest.fail("no request expected"))
    assert bf.main(["--apply"]) == 2
    assert "i-know-this-is-production" in capsys.readouterr().out


def test_production_flag_allows_https_only(monkeypatch):
    assert bf.check_target("https://abcd.supabase.co", True) == "https://abcd.supabase.co"
    with pytest.raises(bf.BackfillError):
        bf.check_target("http://abcd.supabase.co", True)


def test_apply_copies_into_p1(monkeypatch):
    fake = Fake()
    assert _run(monkeypatch, fake, apply=True, allow_production=False) == 0
    assert fake.calls == [
        ("GET", "/rest/v1/manifest_versions"),
        ("GET", f"/storage/v1/object/book_assets/{OWNER}/{BOOK}/assets/a.webp"),
        ("POST", f"/storage/v1/object/book_images/{OWNER}/{BOOK}/p1/a.webp"),
    ]


def test_missing_source_is_reported_not_fatal(monkeypatch, capsys):
    assert _run(monkeypatch, Fake(source_status=404), apply=True, allow_production=False) == 0
    assert "missing 1" in capsys.readouterr().out


def test_non_webp_source_fails(monkeypatch):
    assert _run(monkeypatch, Fake(body=b"<svg/>"), apply=True, allow_production=False) == 1


def test_plan_rejects_invalid_owner():
    with pytest.raises(bf.ValidationError):
        bf.plan_copies({**ROW, "books": {"owner_id": "../x"}})
