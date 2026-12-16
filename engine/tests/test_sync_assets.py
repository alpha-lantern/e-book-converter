"""
Tests for the asset part of scripts/sync_manifest.py and the asset helpers in
scripts/pipeline_security.py: name/path validation, size caps, WebP check,
upload requests, URL rewriting and the scanned-PDF rejection.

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


def test_rewrite_image_srcs():
    m = _manifest([_block("p", "x"), _block("image", src="assets/p1-img1.webp", alt="cat")])
    out = sync_manifest.rewrite_image_srcs(m, BASE, OWNER, BOOK)
    assert out["blocks"][1]["src"] == (
        f"{BASE}/storage/v1/object/public/book_assets/{OWNER}/{BOOK}/assets/p1-img1.webp")
    assert out["blocks"][1]["alt"] == "cat"
    assert out["blocks"][0] == m["blocks"][0]
    assert m["blocks"][1]["src"] == "assets/p1-img1.webp"  # input not mutated
    CodexManifest.model_validate(out)


# ------------------------------------------------------------------ end to end (mocked HTTP)


def test_sync_uploads_assets_and_stores_absolute_urls(tmp_path, monkeypatch, supabase_env):
    seen = []
    stored = {}

    def handler(request):
        seen.append((request.method, request.url.path))
        assert request.headers["authorization"] == f"Bearer {KEY}"
        if request.method == "GET":
            assert dict(request.url.params) == {"id": f"eq.{BOOK}", "select": "owner_id"}
            return httpx.Response(200, json=[{"owner_id": OWNER}])
        if request.url.path.startswith("/storage/"):
            assert request.headers["content-type"] == "image/webp"
            assert request.headers["x-upsert"] == "true"
            assert request.content == WEBP
            return httpx.Response(200, json={"Key": "x"})
        if request.method == "POST":
            stored.update(json.loads(request.content))
            return httpx.Response(201)
        assert json.loads(request.content)["status"] == "completed"
        return httpx.Response(200, json=[{"id": BOOK}])

    _patch_client(monkeypatch, handler)
    m = _manifest([_block("p", "text"), _block("image", src="assets/p1-img1.webp")])
    assert sync_manifest.sync_manifest(BOOK, _write(tmp_path, m, {"p1-img1.webp": WEBP})) == "completed"
    assert seen == [
        ("GET", "/rest/v1/books"),
        ("POST", f"/storage/v1/object/book_assets/{OWNER}/{BOOK}/assets/p1-img1.webp"),
        ("POST", "/rest/v1/codex_manifests"),
        ("PATCH", "/rest/v1/books"),
    ]
    assert stored["manifest_data"]["blocks"][1]["src"] == (
        f"{BASE}/storage/v1/object/public/book_assets/{OWNER}/{BOOK}/assets/p1-img1.webp")


def test_sync_without_images_makes_no_storage_calls(tmp_path, monkeypatch, supabase_env):
    seen = []

    def handler(request):
        seen.append(request.method)
        if request.method == "PATCH":
            return httpx.Response(200, json=[{"id": BOOK}])
        return httpx.Response(201)

    _patch_client(monkeypatch, handler)
    sync_manifest.sync_manifest(BOOK, _write(tmp_path, _manifest([_block("p", "x")])))
    assert seen == ["POST", "PATCH"]


@pytest.mark.parametrize("owner", [None, "", "not-a-uuid", BOOK.upper(), f"{OWNER}/../x", 7])
def test_sync_rejects_invalid_owner_from_db(tmp_path, monkeypatch, supabase_env, owner):
    patches = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json=[{"owner_id": owner}])
        if request.method == "PATCH":
            patches.append(json.loads(request.content))
            return httpx.Response(200, json=[{"id": BOOK}])
        pytest.fail(f"unexpected {request.method} {request.url.path}")

    _patch_client(monkeypatch, handler)
    m = _manifest([_block("image", src="assets/a.webp")])
    with pytest.raises(sync_manifest.SyncError):
        sync_manifest.sync_manifest(BOOK, _write(tmp_path, m, {"a.webp": WEBP}))
    assert patches == [{"status": "failed", "error_log": sync_manifest.GENERIC_FAILURE_LOG}]


def test_sync_upload_failure_is_generic_and_stores_nothing(tmp_path, monkeypatch, supabase_env, capsys):
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json=[{"owner_id": OWNER}])
        if request.url.path.startswith("/storage/"):
            return httpx.Response(400, text=f"bad mime {KEY} {OWNER}")
        if request.method == "PATCH":
            assert json.loads(request.content)["status"] == "failed"
            return httpx.Response(200, json=[{"id": BOOK}])
        pytest.fail("manifest must not be stored after a failed upload")

    _patch_client(monkeypatch, handler)
    m = _manifest([_block("image", src="assets/a.webp")])
    assert sync_manifest.main(["x", BOOK, _write(tmp_path, m, {"a.webp": WEBP})]) == 1
    out = capsys.readouterr().out
    assert "HTTP 400" in out
    assert KEY not in out and OWNER not in out and "a.webp" not in out


def test_sync_rejects_scanned_pdf_with_friendly_message(tmp_path, monkeypatch, supabase_env, capsys):
    patches = []

    def handler(request):
        assert request.method == "PATCH", "nothing may be stored for a scanned PDF"
        patches.append(json.loads(request.content))
        return httpx.Response(200, json=[{"id": BOOK}])

    _patch_client(monkeypatch, handler)
    m = _manifest([_block("p", "   ")], warnings=["no_text_layer: pages 1-3 contain no extractable text"])
    assert sync_manifest.main(["x", BOOK, _write(tmp_path, m)]) == 0
    assert patches == [{"status": "failed", "error_log": sync_manifest.SCANNED_PDF_ERROR_LOG}]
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
    assert patches == [{"status": "failed", "error_log": sync_manifest.SCANNED_OCR_FAILED_ERROR_LOG}]


def test_sync_stores_ocr_book(tmp_path, monkeypatch, supabase_env):
    methods = []

    def handler(request):
        methods.append(request.method)
        if request.method == "PATCH":
            assert json.loads(request.content)["status"] == "completed"
        return httpx.Response(201 if request.method == "POST" else 200, json=[{"id": BOOK}])

    _patch_client(monkeypatch, handler)
    m = _manifest([_block("p", "Text read with OCR")], warnings=["ocr_used: page 1 read with OCR"])
    assert sync_manifest.main(["x", BOOK, _write(tmp_path, m)]) == 0
    assert methods == ["POST", "PATCH"]


def test_workflow_uses_codex_out_dir_and_v2():
    text = (REPO_ROOT / ".github/workflows/parse.yml").read_text(encoding="utf-8")
    assert "CODEX_PIPELINE: ${{ vars.CODEX_PIPELINE || 'v2' }}" in text
    assert '--output "$RUNNER_TEMP/codex-out/manifest.json"' in text
    assert 'sync_manifest.py "$BOOK_ID" "$RUNNER_TEMP/codex-out/manifest.json"' in text
    assert 'rm -rf "$RUNNER_TEMP/input.pdf" "$RUNNER_TEMP/codex-out"' in text
