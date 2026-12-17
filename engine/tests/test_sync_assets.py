"""
Tests for scripts/sync_manifest.py and the asset helpers in
scripts/pipeline_security.py: name/path validation, size caps, WebP check,
private image uploads, versioned commits (record_parse_version) with conflict
retries, progress stages and the scanned-PDF rejection.

All network calls are served by httpx.MockTransport; nothing leaves the machine.
"""

import json
import os
import sys
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pipeline_security as ps  # noqa: E402
import sync_manifest  # noqa: E402

from codex_engine.models import CodexBBox, CodexBlock, CodexManifest, CodexMeta  # noqa: E402

OWNER = "11111111-2222-4333-8444-555555555555"
BOOK = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
BASE = "https://project.example.test"
WEBP = b"RIFF\x20\x00\x00\x00WEBPVP8 " + b"\x00" * 20
KEY = "secret-test-key"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
COVER_WEBP = b"RIFF\x20\x00\x00\x00WEBPVP8 " + b"\x01" * 20


def _block(type_, content="", **kw) -> CodexBlock:
    return CodexBlock(type=type_, content=content, bbox=CodexBBox(x0=0, y0=0, x1=1, y1=1), **kw)


def _manifest(blocks=(), warnings=()) -> dict:
    return CodexManifest(meta=CodexMeta(title="T", author="A", base_size=12.0, warnings=list(warnings)),
                         blocks=list(blocks)).model_dump(mode="json")


def _write(tmp_path, manifest: dict, files: dict[str, bytes] | None = None) -> str:
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    if files:
        (tmp_path / "assets").mkdir(exist_ok=True)
        for name, data in files.items():
            (tmp_path / "assets" / name).write_bytes(data)
    return str(path)


def _patch_client(monkeypatch, handler):
    real_client = httpx.Client
    monkeypatch.setattr(sync_manifest.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler)))


@pytest.fixture
def supabase_env(monkeypatch):
    monkeypatch.setenv("NEXT_PUBLIC_SUPABASE_URL", BASE)
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", KEY)


# ------------------------------------------------------------------ validators


@pytest.mark.parametrize("name", ["p1-img1.webp", "img_2.webp", "A9.webp"])
def test_validate_asset_name_accepts(name):
    assert ps.validate_asset_name(name) == name


BAD_NAMES = ["", "../x.webp", "a/b.webp", "..webp", ".webp", "-x.webp", "x.png", "x.webp.png", "x.WEBP",
             "x .webp", "x\n.webp", "x.webp\n", "a\\b.webp", "x;id.webp", "$(id).webp", "%2e%2e.webp",
             "a.b.webp", "x" * 65 + ".webp", None, 3]


@pytest.mark.parametrize("name", BAD_NAMES)
def test_validate_asset_name_rejects(name):
    with pytest.raises(ps.ValidationError):
        ps.validate_asset_name(name)


@pytest.mark.parametrize("src", ["/assets/x.webp", "https://evil.example/x.webp", "javascript:alert(1)",
                                 "data:image/webp;base64,AAAA", "//evil.example/x.webp", "assets/../x.webp",
                                 "assets/sub/x.webp", "x.webp", None])
def test_asset_name_from_src_rejects(src):
    with pytest.raises(ps.ValidationError):
        ps.asset_name_from_src(src)


def test_image_object_path():
    assert ps.image_object_path(OWNER, BOOK, "p3", "a.webp") == f"{OWNER}/{BOOK}/p3/a.webp"
    for prefix in ["p0", "assets", "p1/..", "P1", "p", "p1x", "", None]:
        with pytest.raises(ps.ValidationError):
            ps.image_object_path(OWNER, BOOK, prefix, "a.webp")


@pytest.mark.parametrize("version,prefix", [(1, "p1"), (42, "p42")])
def test_asset_prefix_for_version(version, prefix):
    assert ps.asset_prefix_for_version(version) == prefix


@pytest.mark.parametrize("version", [0, -1, True, "1", 1.0, None, 10**9])
def test_asset_prefix_for_version_rejects(version):
    with pytest.raises(ps.ValidationError):
        ps.asset_prefix_for_version(version)


def test_asset_object_path():
    assert ps.asset_object_path(OWNER, BOOK, "p1-img1.webp") == f"{OWNER}/{BOOK}/assets/p1-img1.webp"
    for owner, book, name in [(BOOK.upper(), OWNER, "a.webp"), ("../x", BOOK, "a.webp"),
                              (OWNER, f"{BOOK}/..", "a.webp"), (OWNER, BOOK, "../a.webp")]:
        with pytest.raises(ps.ValidationError):
            ps.asset_object_path(owner, book, name)


# ------------------------------------------------------------------ collect / rewrite


def test_collect_assets_reads_only_referenced_files(tmp_path):
    m = _manifest([_block("image", src="assets/p1-img1.webp"), _block("image", src="assets/p1-img1.webp")])
    _write(tmp_path, m, {"p1-img1.webp": WEBP, "unreferenced.webp": WEBP})
    assert sync_manifest.collect_assets(m, str(tmp_path / "assets")) == {"p1-img1.webp": WEBP}


@pytest.mark.parametrize("src", ["https://evil.example/x.webp", "assets/../../etc/passwd", "javascript:x", None])
def test_collect_assets_rejects_invalid_src(tmp_path, src):
    m = _manifest()
    m["blocks"] = [{"type": "image", "content": "", "src": src, "page": 1,
                    "bbox": {"x0": 0, "y0": 0, "x1": 1, "y1": 1}}]
    with pytest.raises(sync_manifest.SyncError):
        sync_manifest.collect_assets(m, str(tmp_path))


def test_collect_assets_rejects_missing_file(tmp_path):
    m = _manifest([_block("image", src="assets/p1-img1.webp")])
    with pytest.raises(sync_manifest.SyncError):
        sync_manifest.collect_assets(m, str(tmp_path / "assets"))


def test_collect_assets_rejects_non_webp(tmp_path):
    m = _manifest([_block("image", src="assets/p1-img1.webp")])
    _write(tmp_path, m, {"p1-img1.webp": b"<svg onload=alert(1)>"})
    with pytest.raises(sync_manifest.SyncError, match="WebP"):
        sync_manifest.collect_assets(m, str(tmp_path / "assets"))


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unavailable")
def test_collect_assets_rejects_symlink(tmp_path):
    secret = tmp_path / "secret.webp"
    secret.write_bytes(WEBP)
    (tmp_path / "assets").mkdir()
    os.symlink(secret, tmp_path / "assets" / "p1-img1.webp")
    m = _manifest([_block("image", src="assets/p1-img1.webp")])
    with pytest.raises(sync_manifest.SyncError):
        sync_manifest.collect_assets(m, str(tmp_path / "assets"))


def test_collect_assets_enforces_per_file_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(sync_manifest, "MAX_ASSET_BYTES", 16)
    m = _manifest([_block("image", src="assets/a.webp")])
    _write(tmp_path, m, {"a.webp": WEBP})
    with pytest.raises(sync_manifest.SyncError, match="size limit"):
        sync_manifest.collect_assets(m, str(tmp_path / "assets"))


def test_collect_assets_enforces_per_book_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(sync_manifest, "MAX_BOOK_ASSET_BYTES", len(WEBP) + 1)
    m = _manifest([_block("image", src="assets/a.webp"), _block("image", src="assets/b.webp")])
    _write(tmp_path, m, {"a.webp": WEBP, "b.webp": WEBP})
    with pytest.raises(sync_manifest.SyncError, match="per-book"):
        sync_manifest.collect_assets(m, str(tmp_path / "assets"))


def test_collect_assets_enforces_count_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(sync_manifest, "MAX_ASSET_COUNT", 1)
    m = _manifest([_block("image", src="assets/a.webp"), _block("image", src="assets/b.webp")])
    with pytest.raises(sync_manifest.SyncError, match="too many"):
        sync_manifest.collect_assets(m, str(tmp_path / "assets"))


# ------------------------------------------------------------------ end to end (mocked HTTP)


class FakeSupabase:
    """httpx.MockTransport handler emulating the PostgREST/Storage calls of a parse sync."""

    def __init__(self, owner=OWNER, latest_version=None, conflicts=0, upload_status=200,
                 book_exists=True, deleted_on_commit=False, remove_status=200, cover_upload_status=200):
        self.owner = owner
        self.cover_upload_status = cover_upload_status
        self.book_exists = book_exists
        self.deleted_on_commit = deleted_on_commit
        self.remove_status = remove_status
        self.removed = []
        self.latest_version = latest_version
        self.conflicts = conflicts
        self.upload_status = upload_status
        self.seen = []
        self.patches = []
        self.uploads = []
        self.commits = []

    def __call__(self, request):
        self.seen.append((request.method, request.url.path))
        assert request.headers["authorization"] == f"Bearer {KEY}"
        path = request.url.path
        if request.method == "GET" and path == "/rest/v1/books":
            assert dict(request.url.params) == {"id": f"eq.{BOOK}", "select": "owner_id"}
            return httpx.Response(200, json=[{"owner_id": self.owner}] if self.book_exists else [])
        if request.method == "GET" and path == "/rest/v1/manifest_versions":
            assert dict(request.url.params) == {"book_id": f"eq.{BOOK}", "select": "version",
                                                "order": "version.desc", "limit": "1"}
            rows = [] if self.latest_version is None else [{"version": self.latest_version}]
            return httpx.Response(200, json=rows)
        if request.method == "DELETE" and path == "/storage/v1/object/book_images":
            body = json.loads(request.content)
            self.removed.extend(body["prefixes"])
            return httpx.Response(self.remove_status, json=[])
        if path.startswith("/storage/"):
            if path.endswith(".png"):
                assert request.headers["content-type"] == "image/png"
                assert request.content == PNG
            else:
                assert request.headers["content-type"] == "image/webp"
                assert request.content in (WEBP, COVER_WEBP)
            self.uploads.append(path)
            status = self.cover_upload_status if "/cover" in path else self.upload_status
            return httpx.Response(status, text=f"bad mime {KEY} {OWNER}")
        if request.method == "POST" and path == "/rest/v1/rpc/record_parse_version":
            body = json.loads(request.content)
            self.commits.append(body)
            if self.deleted_on_commit and not self.conflicts:
                return httpx.Response(400, json={"code": "P0001", "message": "not_found"})
            if self.conflicts:
                self.conflicts -= 1
                self.latest_version = body["p_version"]  # someone else took it
                return httpx.Response(400, json={"code": "P0001", "message": "version_conflict"})
            return httpx.Response(200, json=[{"version": body["p_version"], "revision": 7}])
        if request.method == "PATCH" and path == "/rest/v1/books":
            self.patches.append((dict(request.url.params), json.loads(request.content)))
            gone = not self.book_exists or (self.deleted_on_commit and self.commits)
            return httpx.Response(200, json=[] if gone else [{"id": BOOK}])
        pytest.fail(f"unexpected {request.method} {path}")


def test_sync_uploads_private_images_and_commits_a_parse_version(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase(latest_version=2)
    _patch_client(monkeypatch, fake)
    m = _manifest([_block("p", "text"), _block("image", src="assets/p1-img1.webp")])
    assert sync_manifest.sync_manifest(BOOK, _write(tmp_path, m, {"p1-img1.webp": WEBP})) == "completed"
    assert fake.seen == [
        ("PATCH", "/rest/v1/books"),                       # status_detail "Saving the book"
        ("GET", "/rest/v1/books"),                         # owner
        ("GET", "/rest/v1/manifest_versions"),             # next version = 3
        ("POST", f"/storage/v1/object/book_images/{OWNER}/{BOOK}/p3/p1-img1.webp"),
        ("POST", "/rest/v1/rpc/record_parse_version"),
    ]
    assert fake.patches == [({"id": f"eq.{BOOK}", "status": "eq.processing"},
                             {"status_detail": "Saving the book"})]
    commit = fake.commits[0]
    assert commit["p_book_id"] == BOOK and commit["p_version"] == 3
    assert commit["p_parser_version"] == sync_manifest.PARSER_VERSION
    # Image srcs stay manifest-relative: the editor signs them, Phase 3 publishes them.
    assert commit["p_manifest"]["blocks"][1]["src"] == "assets/p1-img1.webp"


def test_sync_first_parse_is_version_1(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase(latest_version=None)
    _patch_client(monkeypatch, fake)
    sync_manifest.sync_manifest(BOOK, _write(tmp_path, _manifest([_block("p", "x")])))
    assert fake.commits[0]["p_version"] == 1


def test_sync_retries_on_version_conflict_with_a_new_prefix(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase(latest_version=1, conflicts=1)
    _patch_client(monkeypatch, fake)
    m = _manifest([_block("image", src="assets/a.webp")])
    assert sync_manifest.sync_manifest(BOOK, _write(tmp_path, m, {"a.webp": WEBP})) == "completed"
    assert [c["p_version"] for c in fake.commits] == [2, 3]
    assert fake.uploads == [f"/storage/v1/object/book_images/{OWNER}/{BOOK}/p2/a.webp",
                            f"/storage/v1/object/book_images/{OWNER}/{BOOK}/p3/a.webp"]


def test_sync_gives_up_after_repeated_conflicts(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase(latest_version=1, conflicts=99)
    _patch_client(monkeypatch, fake)
    with pytest.raises(sync_manifest.SyncError, match="allocate"):
        sync_manifest.sync_manifest(BOOK, _write(tmp_path, _manifest([_block("p", "x")])))
    assert len(fake.commits) == sync_manifest.MAX_VERSION_ATTEMPTS
    assert fake.patches[-1][1] == {"status": "failed", "error_log": sync_manifest.GENERIC_FAILURE_LOG,
                                   "status_detail": None}


def test_sync_without_images_makes_no_storage_calls(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase()
    _patch_client(monkeypatch, fake)
    sync_manifest.sync_manifest(BOOK, _write(tmp_path, _manifest([_block("p", "x")])))
    assert [m for m, _ in fake.seen] == ["PATCH", "GET", "POST"]
    assert not fake.uploads


def test_sync_ignores_progress_failures(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase()

    def handler(request):
        if request.method == "PATCH":
            return httpx.Response(503)
        return fake(request)

    _patch_client(monkeypatch, handler)
    assert sync_manifest.sync_manifest(BOOK, _write(tmp_path, _manifest([_block("p", "x")]))) == "completed"


@pytest.mark.parametrize("owner", [None, "", "not-a-uuid", BOOK.upper(), f"{OWNER}/../x", 7])
def test_sync_rejects_invalid_owner_from_db(tmp_path, monkeypatch, supabase_env, owner):
    fake = FakeSupabase(owner=owner)
    _patch_client(monkeypatch, fake)
    m = _manifest([_block("image", src="assets/a.webp")])
    with pytest.raises(sync_manifest.SyncError):
        sync_manifest.sync_manifest(BOOK, _write(tmp_path, m, {"a.webp": WEBP}))
    assert not fake.uploads and not fake.commits
    assert fake.patches[-1][1] == {"status": "failed", "error_log": sync_manifest.GENERIC_FAILURE_LOG,
                                   "status_detail": None}


def test_sync_upload_failure_is_generic_and_stores_nothing(tmp_path, monkeypatch, supabase_env, capsys):
    fake = FakeSupabase(upload_status=400)
    _patch_client(monkeypatch, fake)
    m = _manifest([_block("image", src="assets/a.webp")])
    assert sync_manifest.main(["x", BOOK, _write(tmp_path, m, {"a.webp": WEBP})]) == 1
    assert not fake.commits, "no version may be committed after a failed upload"
    assert fake.patches[-1][1]["status"] == "failed"
    out = capsys.readouterr().out
    assert "HTTP 400" in out
    assert KEY not in out and OWNER not in out and "a.webp" not in out


def test_sync_book_deleted_before_upload_uploads_nothing(tmp_path, monkeypatch, supabase_env, capsys):
    fake = FakeSupabase(book_exists=False)
    _patch_client(monkeypatch, fake)
    m = _manifest([_block("image", src="assets/a.webp")])
    assert sync_manifest.main(["x", BOOK, _write(tmp_path, m, {"a.webp": WEBP})]) == 0
    assert not fake.uploads and not fake.commits and not fake.removed
    assert "deleted during the parse" in capsys.readouterr().out


def test_sync_book_deleted_during_commit_removes_its_uploads(tmp_path, monkeypatch, supabase_env):
    # The first commit conflicts (p2 uploaded), the retry finds the book gone (p3 uploaded).
    fake = FakeSupabase(latest_version=1, conflicts=1, deleted_on_commit=True)
    _patch_client(monkeypatch, fake)
    m = _manifest([_block("image", src="assets/a.webp"), _block("image", src="assets/b.webp")])
    out = sync_manifest.sync_manifest(BOOK, _write(tmp_path, m, {"a.webp": WEBP, "b.webp": WEBP}))
    assert out == "book_deleted"
    assert len(fake.uploads) == 4
    assert sorted(fake.removed) == sorted(
        f"{OWNER}/{BOOK}/{p}/{n}" for p in ("p2", "p3") for n in ("a.webp", "b.webp"))
    assert not any(body.get("status") == "failed" for _, body in fake.patches)


def test_sync_book_deleted_without_images_removes_nothing(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase(deleted_on_commit=True)
    _patch_client(monkeypatch, fake)
    assert sync_manifest.sync_manifest(BOOK, _write(tmp_path, _manifest([_block("p", "x")]))) == "book_deleted"
    assert ("DELETE", "/storage/v1/object/book_images") not in fake.seen


def test_sync_book_deleted_and_cleanup_fails_exits_nonzero(tmp_path, monkeypatch, supabase_env, capsys):
    fake = FakeSupabase(deleted_on_commit=True, remove_status=500)
    _patch_client(monkeypatch, fake)
    m = _manifest([_block("image", src="assets/a.webp")])
    assert sync_manifest.main(["x", BOOK, _write(tmp_path, m, {"a.webp": WEBP})]) == 1
    out = capsys.readouterr().out
    assert "could not remove the uploaded images" in out
    assert KEY not in out and OWNER not in out


def test_remove_objects_batches_by_1000(monkeypatch):
    calls = []

    def handler(request):
        calls.append(len(json.loads(request.content)["prefixes"]))
        return httpx.Response(200, json=[])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        sync_manifest.remove_objects(client, BASE, KEY, [f"x/{i}" for i in range(2001)])
        sync_manifest.remove_objects(client, BASE, KEY, [])
    assert calls == [1000, 1000, 1]


def test_record_parse_version_other_400_is_an_http_error(monkeypatch):
    def handler(request):
        return httpx.Response(400, json={"code": "P0001", "message": "invalid_manifest"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            sync_manifest.record_parse_version(client, BASE, KEY, BOOK, 1, {"meta": {}})


@pytest.mark.parametrize("rows", [{"x": 1}, [{"version": "2"}], [{"version": 0}], [{"version": True}], ["x"]])
def test_next_version_rejects_unexpected_rows(rows):
    def handler(request):
        return httpx.Response(200, json=rows)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(sync_manifest.SyncError):
            sync_manifest.next_version(client, BASE, KEY, BOOK)


# ------------------------------------------------------------------ progress (--stage)


def test_stage_cli_writes_fixed_text_while_processing(monkeypatch, supabase_env):
    fake = FakeSupabase()
    _patch_client(monkeypatch, fake)
    assert sync_manifest.main(["x", "--stage", BOOK, "converting"]) == 0
    assert fake.patches == [({"id": f"eq.{BOOK}", "status": "eq.processing"},
                             {"status_detail": sync_manifest.STAGE_TEXTS["converting"]})]


@pytest.mark.parametrize("args", [[BOOK, "rm -rf"], [BOOK, "Saving"], ["not-a-uuid", "saving"]])
def test_stage_cli_rejects_unknown_input_without_failing(monkeypatch, supabase_env, args, capsys):
    _patch_client(monkeypatch, lambda request: pytest.fail("no request expected"))
    assert sync_manifest.main(["x", "--stage", *args]) == 0
    assert "Warning" in capsys.readouterr().out


def test_stage_cli_never_fails_the_run(monkeypatch, supabase_env, capsys):
    _patch_client(monkeypatch, lambda request: httpx.Response(500))
    assert sync_manifest.main(["x", "--stage", BOOK, "downloading"]) == 0


def test_mark_failed_clears_status_detail(monkeypatch, supabase_env):
    fake = FakeSupabase()
    _patch_client(monkeypatch, fake)
    assert sync_manifest.main(["x", "--mark-failed", BOOK]) == 0
    assert fake.patches == [({"id": f"eq.{BOOK}"},
                             {"status": "failed", "error_log": "Parsing pipeline failed.", "status_detail": None})]


def test_sync_rejects_scanned_pdf_with_friendly_message(tmp_path, monkeypatch, supabase_env, capsys):
    patches = []

    def handler(request):
        assert request.method == "PATCH", "nothing may be stored for a scanned PDF"
        patches.append(json.loads(request.content))
        return httpx.Response(200, json=[{"id": BOOK}])

    _patch_client(monkeypatch, handler)
    m = _manifest([_block("p", "   ")], warnings=["no_text_layer: pages 1-3 contain no extractable text"])
    assert sync_manifest.main(["x", BOOK, _write(tmp_path, m)]) == 0
    assert patches == [{"status": "failed", "error_log": sync_manifest.SCANNED_PDF_ERROR_LOG, "status_detail": None}]
    assert sync_manifest.SCANNED_PDF_ERROR_LOG == (
        "This PDF has no selectable text (it looks scanned). Scanned PDFs aren't supported yet.")


def test_scanned_detection():
    warn = ["no_text_layer: pages 2-3"]
    assert sync_manifest.is_scanned_without_text(_manifest(warnings=warn))
    assert sync_manifest.is_scanned_without_text(_manifest([_block("image", src="assets/a.webp")], warnings=warn))
    # Partially scanned: some text survived, so the book is stored with its warning.
    assert not sync_manifest.is_scanned_without_text(_manifest([_block("li", "item")], warnings=warn))
    assert not sync_manifest.is_scanned_without_text(_manifest())
    assert not sync_manifest.is_scanned_without_text(_manifest(warnings=["other: no_text_layer"]))


def test_scanned_detection_with_ocr():
    # OCR recovered every page: no no_text_layer warning, text blocks -> stored normally.
    assert not sync_manifest.is_scanned_without_text(
        _manifest([_block("p", "Recovered text")], warnings=["ocr_used: pages 1-3 read with OCR"]))
    # OCR recovered some pages only: the rest keep no_text_layer, but text exists -> stored.
    assert not sync_manifest.is_scanned_without_text(
        _manifest([_block("p", "Recovered")], warnings=["no_text_layer: page 3", "ocr_used: pages 1-2",
                                                        "ocr_no_text: OCR found no text on page 3"]))
    # OCR unavailable or found nothing: still rejected.
    for extra in ("ocr_unavailable: Tesseract OCR is not installed", "ocr_no_text: page 1",
                  "ocr_failed: page 1", "ocr_skipped: page 1"):
        assert sync_manifest.is_scanned_without_text(_manifest(warnings=["no_text_layer: page 1", extra]))


def test_scanned_error_log_says_whether_ocr_was_tried():
    plain = _manifest(warnings=["no_text_layer: page 1"])
    unavailable = _manifest(warnings=["no_text_layer: page 1", "ocr_unavailable: not installed"])
    tried = _manifest(warnings=["no_text_layer: page 1", "ocr_no_text: OCR found no text on page 1"])
    failed = _manifest(warnings=["no_text_layer: page 1", "ocr_failed: OCR raised an error on page 1"])
    assert sync_manifest.scanned_error_log(plain) == sync_manifest.SCANNED_PDF_ERROR_LOG
    assert sync_manifest.scanned_error_log(unavailable) == sync_manifest.SCANNED_PDF_ERROR_LOG
    assert sync_manifest.scanned_error_log(tried) == sync_manifest.SCANNED_OCR_FAILED_ERROR_LOG
    assert sync_manifest.scanned_error_log(failed) == sync_manifest.SCANNED_OCR_FAILED_ERROR_LOG


def test_sync_rejects_unreadable_scan_after_ocr(tmp_path, monkeypatch, supabase_env):
    patches = []

    def handler(request):
        assert request.method == "PATCH", "nothing may be stored when OCR found no text"
        patches.append(json.loads(request.content))
        return httpx.Response(200, json=[{"id": BOOK}])

    _patch_client(monkeypatch, handler)
    m = _manifest([], warnings=["no_text_layer: page 1", "ocr_no_text: OCR found no text on page 1"])
    assert sync_manifest.main(["x", BOOK, _write(tmp_path, m)]) == 0
    assert patches == [{"status": "failed", "error_log": sync_manifest.SCANNED_OCR_FAILED_ERROR_LOG,
                        "status_detail": None}]


def test_sync_stores_ocr_book(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase()
    _patch_client(monkeypatch, fake)
    m = _manifest([_block("p", "Text read with OCR")], warnings=["ocr_used: page 1 read with OCR"])
    assert sync_manifest.main(["x", BOOK, _write(tmp_path, m)]) == 0
    assert len(fake.commits) == 1


def test_workflow_uses_codex_out_dir_and_v2():
    text = (REPO_ROOT / ".github/workflows/parse.yml").read_text(encoding="utf-8")
    assert "CODEX_PIPELINE: ${{ vars.CODEX_PIPELINE || 'v2' }}" in text
    assert '--output "$RUNNER_TEMP/codex-out/manifest.json"' in text
    assert 'sync_manifest.py "$BOOK_ID" "$RUNNER_TEMP/codex-out/manifest.json"' in text
    assert 'rm -rf "$RUNNER_TEMP/input.pdf" "$RUNNER_TEMP/codex-out"' in text


def _workflow_steps() -> dict[str, str]:
    text = (REPO_ROOT / ".github/workflows/parse.yml").read_text(encoding="utf-8")
    steps = {}
    for chunk in text.split("\n      - name: ")[1:]:
        name, _, body = chunk.partition("\n")
        steps[name.strip()] = body
    return steps


def test_workflow_untrusted_payload_only_via_env():
    for name, body in _workflow_steps().items():
        run = body.split("run:", 1)[1] if "run:" in body else ""
        assert "client_payload" not in run, f"payload interpolated in run of {name!r}"
        assert "${{" not in run, f"expression interpolated in run of {name!r}"


def test_workflow_gemini_key_only_in_enhanced_parse_step():
    steps = _workflow_steps()
    holders = [name for name, body in steps.items() if "GEMINI_API_KEY" in body]
    assert holders == ["Run Parser with AI enhancer"]
    enhanced = steps["Run Parser with AI enhancer"]
    assert "if: steps.enhancer.outputs.enhance == 'true'" in enhanced
    assert "--enhance gemini" in enhanced
    assert "SUPABASE_SERVICE_ROLE_KEY" not in enhanced
    plain = steps["Run Parser"]
    assert "if: steps.enhancer.outputs.enhance != 'true'" in plain
    assert "secrets." not in plain and "--enhance" not in plain


def _run_step(name: str, env: dict[str, str], tmp_path) -> tuple[int, str]:
    import subprocess
    import textwrap
    body = _workflow_steps()[name]
    script = textwrap.dedent(body[body.index("run: |") + len("run: |"):].strip("\n"))
    out = tmp_path / "github_output"
    out.write_text("")
    proc = subprocess.run(["bash", "-c", script], env={"PATH": "/usr/bin:/bin", "GITHUB_OUTPUT": str(out), **env},
                          capture_output=True, text=True, check=False)
    return proc.returncode, out.read_text()


VALID_PAYLOAD = {"BOOK_ID": BOOK, "STORAGE_PATH": f"{OWNER}/my-book_{BOOK}.pdf"}


@pytest.mark.parametrize("consent,ok", [(None, True), ("", True), ("true", True), ("false", True),
                                        ("True", False), ("1", False), ("true; id", False), ('"true"', False)])
def test_workflow_validates_enhancer_consent(tmp_path, consent, ok):
    env = dict(VALID_PAYLOAD)
    if consent is not None:
        env["ENHANCER_CONSENT"] = consent
    code, _ = _run_step("Validate dispatch payload", env, tmp_path)
    assert (code == 0) == ok


@pytest.mark.parametrize("env,expected", [
    ({}, "false"),
    ({"ENHANCER_CONSENT": "true"}, "false"),                                   # operator switch off
    ({"CODEX_ENHANCER": "gemini"}, "false"),                                   # no consent
    ({"ENHANCER_CONSENT": "false", "CODEX_ENHANCER": "gemini"}, "false"),
    ({"ENHANCER_CONSENT": "true", "CODEX_ENHANCER": "anthropic"}, "false"),
    ({"ENHANCER_CONSENT": "true", "CODEX_ENHANCER": "gemini"}, "true"),        # free tier allowed by default
    ({"ENHANCER_CONSENT": "true", "CODEX_ENHANCER": "gemini", "CODEX_REQUIRE_PAID_ENHANCER": "true"}, "false"),
    ({"ENHANCER_CONSENT": "true", "CODEX_ENHANCER": "gemini", "CODEX_REQUIRE_PAID_ENHANCER": "true",
      "CODEX_GEMINI_TIER": "free"}, "false"),
    ({"ENHANCER_CONSENT": "true", "CODEX_ENHANCER": "gemini", "CODEX_REQUIRE_PAID_ENHANCER": "true",
      "CODEX_GEMINI_TIER": "paid"}, "true"),
])
def test_workflow_enhancer_decision(tmp_path, env, expected):
    code, output = _run_step("Decide AI enhancer", env, tmp_path)
    assert code == 0
    assert output == f"enhance={expected}\n"


def test_workflow_enhancer_decision_has_no_secrets():
    assert "secrets." not in _workflow_steps()["Decide AI enhancer"]


def test_workflow_reports_progress_stages():
    steps = _workflow_steps()
    assert '--stage "$BOOK_ID" downloading' in steps["Report progress (downloading)"]
    assert '--stage "$BOOK_ID" converting' in steps["Report progress (converting)"]
    for name in ("Report progress (downloading)", "Report progress (converting)"):
        assert "continue-on-error: true" in steps[name]


def test_workflow_actions_stay_pinned():
    text = (REPO_ROOT / ".github/workflows/parse.yml").read_text(encoding="utf-8")
    import re
    for ref in re.findall(r"uses:\s*(\S+)", text):
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref


# ------------------------------------------------------------------ manifest rules (phase 3)


def test_sync_commits_the_normalized_manifest(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase()
    _patch_client(monkeypatch, fake)
    long_text = ("A sentence of words. " * 1500).strip()     # ~31 500 chars
    m = _manifest([_block("p", long_text), _block("p", "a [bad](javascript:x) link")])
    first_id = m["blocks"][0]["id"]
    assert sync_manifest.sync_manifest(BOOK, _write(tmp_path, m)) == "completed"
    blocks = fake.commits[0]["p_manifest"]["blocks"]
    assert [b["type"] for b in blocks] == ["p", "p", "p"]
    assert blocks[0]["id"] == first_id and len({b["id"] for b in blocks}) == 3
    assert all(len(b["content"]) <= 20000 for b in blocks)
    assert blocks[2]["content"] == "a bad link"


def test_sync_rejects_a_too_large_book_before_uploading(tmp_path, monkeypatch, supabase_env, capsys):
    fake = FakeSupabase()
    _patch_client(monkeypatch, fake)
    m = _manifest([_block("p", f"b{i}") for i in range(20001)])
    path = _write(tmp_path, m, {"cover.webp": COVER_WEBP})
    assert sync_manifest.main(["x", BOOK, path]) == 0
    assert "too_large" in capsys.readouterr().out
    assert [method for method, _ in fake.seen] == ["PATCH"]       # nothing uploaded or committed
    body = fake.patches[0][1]
    assert body["status"] == "failed" and body["status_detail"] is None
    assert body["error_log"].startswith("This PDF is too large for one book (20 001 blocks / ")
    assert body["error_log"].endswith(
        " MB; the limits are 20 000 blocks and 5 MB). Split it into smaller PDFs.")


def test_sync_fails_generically_on_a_rule_normalize_cannot_fix(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase()
    _patch_client(monkeypatch, fake)
    m = _manifest([_block("widget", "", properties={"kind": "vimeo", "video_id": "x"})])
    with pytest.raises(sync_manifest.SyncError, match="Block 1: only YouTube widgets"):
        sync_manifest.sync_manifest(BOOK, _write(tmp_path, m))
    assert not fake.commits and not fake.uploads
    assert fake.patches[-1][1]["error_log"] == sync_manifest.GENERIC_FAILURE_LOG


# ------------------------------------------------------------------ parsed cover (phase 3)


def _cover_files(tmp_path):
    for name, data in (("cover.webp", COVER_WEBP), ("cover-192.png", PNG), ("cover-512.png", PNG)):
        (tmp_path / name).write_bytes(data)


def test_cover_file_names_match_the_engine():
    from codex_engine.cover import COVER_FILES
    assert tuple(sync_manifest.COVER_CONTENT_TYPES) == COVER_FILES


def test_sync_uploads_the_cover_with_the_images_and_says_so(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase(latest_version=1)
    _patch_client(monkeypatch, fake)
    m = _manifest([_block("image", src="assets/a.webp")])
    path = _write(tmp_path, m, {"a.webp": WEBP})
    _cover_files(tmp_path)
    assert sync_manifest.sync_manifest(BOOK, path) == "completed"
    prefix = f"/storage/v1/object/book_images/{OWNER}/{BOOK}/p2"
    assert fake.uploads == [f"{prefix}/a.webp", f"{prefix}/cover.webp", f"{prefix}/cover-192.png",
                            f"{prefix}/cover-512.png"]
    assert fake.commits[0]["p_has_cover"] is True


def test_sync_cover_without_images_still_reads_the_owner(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase()
    _patch_client(monkeypatch, fake)
    path = _write(tmp_path, _manifest([_block("p", "x")]))
    _cover_files(tmp_path)
    assert sync_manifest.sync_manifest(BOOK, path) == "completed"
    assert len(fake.uploads) == 3 and fake.commits[0]["p_has_cover"] is True


def test_sync_without_cover_passes_false(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase()
    _patch_client(monkeypatch, fake)
    sync_manifest.sync_manifest(BOOK, _write(tmp_path, _manifest([_block("p", "x")])))
    assert fake.commits[0]["p_has_cover"] is False


@pytest.mark.parametrize("breakage", ["missing", "not_png", "not_webp", "symlink", "too_big"])
def test_sync_unusable_cover_only_warns(tmp_path, monkeypatch, supabase_env, capsys, breakage):
    fake = FakeSupabase()
    _patch_client(monkeypatch, fake)
    path = _write(tmp_path, _manifest([_block("p", "x")]))
    _cover_files(tmp_path)
    if breakage == "missing":
        (tmp_path / "cover-512.png").unlink()
    elif breakage == "not_png":
        (tmp_path / "cover-192.png").write_bytes(WEBP)
    elif breakage == "not_webp":
        (tmp_path / "cover.webp").write_bytes(PNG)
    elif breakage == "symlink":
        (tmp_path / "cover-512.png").unlink()
        (tmp_path / "cover-512.png").symlink_to(tmp_path / "cover-192.png")
    else:
        monkeypatch.setattr(sync_manifest, "MAX_ASSET_BYTES", 10)
    assert sync_manifest.sync_manifest(BOOK, path) == "completed"
    assert "Warning" in capsys.readouterr().out
    assert not fake.uploads and fake.commits[0]["p_has_cover"] is False


def test_sync_cover_upload_failure_only_warns(tmp_path, monkeypatch, supabase_env, capsys):
    fake = FakeSupabase(cover_upload_status=500)
    _patch_client(monkeypatch, fake)
    path = _write(tmp_path, _manifest([_block("p", "x")]))
    _cover_files(tmp_path)
    assert sync_manifest.sync_manifest(BOOK, path) == "completed"
    out = capsys.readouterr().out
    assert "cover upload failed with HTTP 500" in out and KEY not in out
    assert fake.commits[0]["p_has_cover"] is False


def test_sync_cover_is_skipped_when_an_image_has_a_cover_name(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase()
    _patch_client(monkeypatch, fake)
    m = _manifest([_block("image", src="assets/cover.webp")])
    path = _write(tmp_path, m, {"cover.webp": WEBP})
    _cover_files(tmp_path)
    sync_manifest.sync_manifest(BOOK, path)
    assert fake.uploads == [f"/storage/v1/object/book_images/{OWNER}/{BOOK}/p1/cover.webp"]
    assert fake.commits[0]["p_has_cover"] is False


def test_sync_cover_is_uploaded_again_on_a_version_conflict(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase(latest_version=1, conflicts=1)
    _patch_client(monkeypatch, fake)
    path = _write(tmp_path, _manifest([_block("p", "x")]))
    _cover_files(tmp_path)
    assert sync_manifest.sync_manifest(BOOK, path) == "completed"
    assert [u.rsplit("/", 2)[1] for u in fake.uploads] == ["p2"] * 3 + ["p3"] * 3
    assert [c["p_has_cover"] for c in fake.commits] == [True, True]


def test_sync_book_deleted_removes_the_cover_too(tmp_path, monkeypatch, supabase_env):
    fake = FakeSupabase(deleted_on_commit=True)
    _patch_client(monkeypatch, fake)
    path = _write(tmp_path, _manifest([_block("p", "x")]))
    _cover_files(tmp_path)
    assert sync_manifest.sync_manifest(BOOK, path) == "book_deleted"
    assert sorted(fake.removed) == sorted(f"{OWNER}/{BOOK}/p1/{n}" for n in sync_manifest.COVER_CONTENT_TYPES)


def test_cover_object_path_rejects_other_names():
    with pytest.raises(sync_manifest.SyncError):
        sync_manifest.cover_object_path(OWNER, BOOK, "p1", "../x.png")
    with pytest.raises(ps.ValidationError):
        sync_manifest.cover_object_path(OWNER, BOOK, "../p1", "cover.webp")
