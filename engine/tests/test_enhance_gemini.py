"""Tests for the Gemini enhancer client (pipeline/enhance.py). No network, no API key, no SDK:
a fake ``google.genai`` package is injected into sys.modules."""
import builtins
import json
import sys
import types

import pytest

from codex_engine import scoring
from codex_engine.pipeline import enhance as E
from codex_engine.pipeline.ir import BBox, BlockKind, Document, StructBlock

DOC = Document(pages=())
B = BBox(0, 0, 100, 10)
KEY = "test-placeholder-gemini-key"
MERGE = json.dumps({"ops": [{"op": "merge", "a": 0, "b": 1}]})


def P(text):
    return StructBlock(BlockKind.PARAGRAPH, text, 0, B, font_size=11.0)


class FakeAPIError(Exception):
    """Mirrors google.genai.errors.APIError: code, status, details, response."""

    def __init__(self, code, status, details=None, headers=None):
        super().__init__(f"{code} {status}. {details} key={KEY}")  # str() must never be echoed
        self.code, self.status, self.details = code, status, details or {}
        self.response = types.SimpleNamespace(headers=headers or {})


def _response(text, finish="STOP", prompt=1200, cached=1000, out=30, thoughts=5, block=None):
    usage = types.SimpleNamespace(prompt_token_count=prompt, cached_content_token_count=cached,
                                  candidates_token_count=out, thoughts_token_count=thoughts)
    cand = types.SimpleNamespace(finish_reason=types.SimpleNamespace(name=finish))
    return types.SimpleNamespace(text=text, usage_metadata=usage, candidates=[cand],
                                 prompt_feedback=types.SimpleNamespace(block_reason=block))


class FakeGenAI:
    """Installs fake google, google.genai and google.genai.errors modules.

    ``script`` is a list of responses or exceptions, consumed one per generate_content call
    (the last item repeats)."""

    def __init__(self, monkeypatch, script):
        self.script, self.calls, self.client_kwargs = list(script), [], None
        fake = self
        google = types.ModuleType("google")
        genai = types.ModuleType("google.genai")
        errors = types.ModuleType("google.genai.errors")
        errors.APIError = FakeAPIError

        class _Models:
            def generate_content(self, **params):
                fake.calls.append(params)
                item = fake.script.pop(0) if len(fake.script) > 1 else fake.script[0]
                if isinstance(item, Exception):
                    raise item
                return item

        class Client:
            def __init__(self, **kwargs):
                fake.client_kwargs = kwargs
                self.models = _Models()

        genai.Client, genai.errors = Client, errors
        google.genai = genai
        for name, mod in (("google", google), ("google.genai", genai), ("google.genai.errors", errors)):
            monkeypatch.setitem(sys.modules, name, mod)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for var in ("GOOGLE_API_KEY", "GEMINI_API_KEY", E.GEMINI_TIER_ENV, E.GEMINI_MIN_INTERVAL_ENV):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setattr(E, "_free_tier_warned", False)


def client(**kw):
    sleeps = []
    kw.setdefault("sleep", sleeps.append)
    kw.setdefault("clock", lambda: 0.0)
    c = E.GeminiEnhancerClient(**kw)
    return c, sleeps


def run(c, blocks=None):
    return E.enhance_blocks(blocks or [P("first"), P("second")], DOC, c)


def no_key_anywhere(res, fake, capsys=None):
    blob = json.dumps(res.report()) + json.dumps(fake.calls, default=str)
    if capsys is not None:
        captured = capsys.readouterr()
        blob += captured.out + captured.err
    assert KEY not in blob


# --------------------------------------------------------------------------- request / parsing

def test_request_shape_and_parsing(monkeypatch, capsys):
    fake = FakeGenAI(monkeypatch, [_response(MERGE)])
    c, _ = client(tier="paid")
    res = run(c)
    (params,) = fake.calls
    assert params["model"] == E.GEMINI_DEFAULT_MODEL == c.model
    cfg = params["config"]
    assert cfg["system_instruction"] is E.SYSTEM_PROMPT          # shared with the Anthropic client
    assert cfg["response_mime_type"] == "application/json"
    assert cfg["response_json_schema"] == E.GEMINI_OPS_JSON_SCHEMA
    assert json.loads(params["contents"])["core"] == [0, 1]
    assert fake.client_kwargs["api_key"] == KEY and fake.client_kwargs["vertexai"] is False
    assert fake.client_kwargs["http_options"]["retry_options"] == {"attempts": 1}
    assert res.blocks[0].text == "first second" and len(res.applied) == 1
    u = res.usage
    assert (u.input_tokens, u.cache_read_input_tokens, u.output_tokens) == (200, 1000, 35)
    assert u.cost_usd == pytest.approx((200 * 0.30 + 35 * 2.50 + 1000 * 0.03) / 1e6)
    assert "cost_note" not in u.as_dict()
    no_key_anywhere(res, fake, capsys)


def test_gemini_schema_uses_supported_subset():
    blob = json.dumps(E.GEMINI_OPS_JSON_SCHEMA)
    assert '"const"' not in blob
    items = E.GEMINI_OPS_JSON_SCHEMA["properties"]["ops"]["items"]["anyOf"]
    assert [i["properties"]["op"] for i in items] == [
        {"type": "string", "enum": [op]} for op in ("merge", "set_kind", "set_list", "drop_furniture")]
    set_kind = items[1]["properties"]
    assert set_kind["level"] == {"type": ["integer", "null"]}
    assert set_kind["kind"]["type"] == "string"
    assert E.OPS_JSON_SCHEMA["properties"]["ops"]["items"]["anyOf"][0]["properties"]["op"] == {
        "const": "merge"}  # the Anthropic schema is unchanged


def test_google_api_key_takes_precedence(monkeypatch):
    fake = FakeGenAI(monkeypatch, [_response(MERGE)])
    monkeypatch.setenv("GOOGLE_API_KEY", "other-placeholder")
    client(tier="paid")
    assert fake.client_kwargs["api_key"] == "other-placeholder"


def test_thinking_level_is_optional(monkeypatch):
    fake = FakeGenAI(monkeypatch, [_response(MERGE)])
    c, _ = client(tier="paid", thinking_level="minimal")
    run(c)
    assert fake.calls[0]["config"]["thinking_config"] == {"thinking_level": "minimal"}
    c2, _ = client(tier="paid")
    assert "thinking_config" not in c2.build_params(E.build_requests([P("x")], E.EnhanceOptions())[0])["config"]


# --------------------------------------------------------------------------- rate limits / failures

def test_429_then_success_retries_with_backoff(monkeypatch):
    fake = FakeGenAI(monkeypatch, [FakeAPIError(429, "RESOURCE_EXHAUSTED"),
                                   FakeAPIError(503, "UNAVAILABLE"), _response(MERGE)])
    c, sleeps = client(tier="paid", base_delay=1.0, max_delay=30.0)
    res = run(c)
    assert len(fake.calls) == 3 and res.blocks[0].text == "first second" and not res.warnings
    assert len(sleeps) == 2 and 1.0 <= sleeps[0] <= 2.0 and 2.0 <= sleeps[1] <= 3.0


def test_retry_hint_is_respected(monkeypatch):
    details = {"error": {"code": 429, "details": [
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "17s"}]}}
    fake = FakeGenAI(monkeypatch, [FakeAPIError(429, "RESOURCE_EXHAUSTED", details), _response(MERGE)])
    c, sleeps = client(tier="paid", base_delay=1.0)
    run(c)
    assert sleeps == [17.0] and len(fake.calls) == 2

    fake = FakeGenAI(monkeypatch, [FakeAPIError(429, "X", headers={"retry-after": "9"}), _response(MERGE)])
    c, sleeps = client(tier="paid", base_delay=1.0)
    run(c)
    assert sleeps == [9.0]


def test_repeated_429_falls_back_with_warning_and_stops_calling(monkeypatch, capsys):
    fake = FakeGenAI(monkeypatch, [FakeAPIError(429, "RESOURCE_EXHAUSTED")])
    c, sleeps = client(tier="paid", max_retries=2)
    blocks = [P(f"line {k}") for k in range(6)]
    res = E.enhance_blocks(blocks, DOC, c, E.EnhanceOptions(chunk_size=2))
    assert res.blocks == blocks                        # rule-based blocks kept
    assert len(fake.calls) == 3 and len(sleeps) == 2   # 1 + 2 retries, then no more requests
    assert "rate limited (429" in res.warnings[0] and "enhance_chunk_failed" in res.warnings[0]
    assert any("not called" in w for w in res.warnings[1:])
    no_key_anywhere(res, fake, capsys)


def test_daily_quota_hint_beyond_max_delay_gives_up_immediately(monkeypatch):
    details = {"error": {"details": [{"retryDelay": "3600s"}]}}
    fake = FakeGenAI(monkeypatch, [FakeAPIError(429, "RESOURCE_EXHAUSTED", details)])
    c, sleeps = client(tier="paid", max_delay=60.0)
    res = run(c)
    assert len(fake.calls) == 1 and sleeps == [] and "rate limited" in res.warnings[0]


@pytest.mark.parametrize("script,needle", [
    ([_response("not json")], "not valid JSON"),
    ([_response(json.dumps({"no_ops": []}))], "no 'ops' list"),
    ([_response(MERGE, finish="MAX_TOKENS")], "finish_reason=MAX_TOKENS"),
    ([_response(MERGE, block="SAFETY")], "prompt blocked"),
    ([_response(None)], "no text"),
    ([FakeAPIError(400, "INVALID_ARGUMENT")], "API error 400"),
    ([TimeoutError(f"timed out {KEY}")], "request failed: TimeoutError"),
])
def test_failures_fall_back_without_leaking_key(monkeypatch, capsys, script, needle):
    fake = FakeGenAI(monkeypatch, script)
    c, sleeps = client(tier="paid")
    res = run(c)
    assert [b.text for b in res.blocks] == ["first", "second"]
    assert needle in res.warnings[0] and sleeps == []
    no_key_anywhere(res, fake, capsys)


def test_min_interval_paces_requests(monkeypatch):
    FakeGenAI(monkeypatch, [_response(json.dumps({"ops": []}))])
    now = [100.0]
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        now[0] += s

    c = E.GeminiEnhancerClient(tier="paid", min_interval=5.0, sleep=sleep, clock=lambda: now[0])
    E.enhance_blocks([P(f"l{k}") for k in range(6)], DOC, c, E.EnhanceOptions(chunk_size=2))
    assert sleeps == [5.0, 5.0]


def test_min_interval_defaults_by_tier_and_env(monkeypatch, capsys):
    FakeGenAI(monkeypatch, [_response(MERGE)])
    assert client(tier="free")[0].min_interval == E.GEMINI_FREE_MIN_INTERVAL
    assert client(tier="paid")[0].min_interval == 0.0
    monkeypatch.setenv(E.GEMINI_MIN_INTERVAL_ENV, "2.5")
    assert client(tier="free")[0].min_interval == 2.5
    monkeypatch.setenv(E.GEMINI_MIN_INTERVAL_ENV, "soon")
    with pytest.raises(E.EnhancerUnavailable, match="must be a number"):
        client(tier="paid")


# --------------------------------------------------------------------------- availability

def test_missing_key_raises_unavailable(monkeypatch):
    FakeGenAI(monkeypatch, [_response(MERGE)])
    monkeypatch.delenv("GEMINI_API_KEY")
    with pytest.raises(E.EnhancerUnavailable, match="GEMINI_API_KEY"):
        E.build_enhancer("gemini")


def test_missing_sdk_raises_unavailable(monkeypatch, capsys):
    real_import = builtins.__import__

    def no_google(name, *args, **kwargs):
        if name == "google" or name.startswith("google."):
            raise ImportError(f"No module named {name!r}")
        return real_import(name, *args, **kwargs)

    for mod in [m for m in sys.modules if m == "google" or m.startswith("google.")]:
        monkeypatch.delitem(sys.modules, mod)
    monkeypatch.setattr(builtins, "__import__", no_google)
    monkeypatch.setattr("importlib.import_module", lambda name, *a: no_google(name))
    with pytest.raises(E.EnhancerUnavailable, match="google-genai"):
        E.build_enhancer("gemini")
    assert "WARNING" not in capsys.readouterr().err   # nothing will be sent: no warning


def test_bad_tier_value(monkeypatch):
    monkeypatch.setenv(E.GEMINI_TIER_ENV, "enterprise")
    with pytest.raises(E.EnhancerUnavailable, match="CODEX_GEMINI_TIER"):
        E.gemini_tier()
    with pytest.raises(E.EnhancerUnavailable, match="tier"):
        E.GeminiEnhancerClient(tier="gold")


def test_gemini_is_an_enhance_mode():
    assert "gemini" in E.ENHANCE_MODES


# --------------------------------------------------------------------------- privacy guardrails

def test_free_tier_warns_once_and_reports_zero_cost(monkeypatch, capsys):
    FakeGenAI(monkeypatch, [_response(MERGE)])
    enh = E.build_enhancer("gemini")              # CODEX_GEMINI_TIER unset -> free
    E.build_enhancer("gemini")
    err = capsys.readouterr().err
    assert err.count("FREE tier") == 1
    assert "improve its products" in err and "client or confidential books" in err
    assert KEY not in err
    enh(([P("first"), P("second")]), DOC)
    usage = enh.total_usage.as_dict()
    assert usage["cost_usd"] == 0.0 and "free tier" in usage["cost_note"]


def test_paid_tier_has_no_warning(monkeypatch, capsys):
    FakeGenAI(monkeypatch, [_response(MERGE)])
    monkeypatch.setenv(E.GEMINI_TIER_ENV, "paid")
    E.build_enhancer("gemini")
    assert "FREE tier" not in capsys.readouterr().err


def test_score_refuses_private_docs_on_free_tier(monkeypatch, capsys):
    built = []
    monkeypatch.setattr(E, "build_enhancer", lambda *a, **k: built.append(a))
    with pytest.raises(SystemExit) as exc:
        scoring.main(["--enhance", "gemini"])
    assert exc.value.code == 2 and not built
    assert "--no-private" in capsys.readouterr().err


def test_score_gemini_allowed_with_no_private_or_paid_tier(monkeypatch, capsys):
    FakeGenAI(monkeypatch, [_response(json.dumps({"ops": []}))])
    monkeypatch.setenv(E.GEMINI_MIN_INTERVAL_ENV, "0")
    calls = []
    monkeypatch.setattr(scoring, "run", lambda *a, **k: calls.append(k) or {
        "documents": [], "aggregate": {}})
    monkeypatch.setattr(scoring, "render_table", lambda report: "table")
    assert scoring.main(["--enhance", "gemini", "--no-private", "--json"]) == 0
    assert calls[-1]["include_private"] is False
    out = capsys.readouterr()
    assert json.loads(out.out)["enhance"]["mode"] == "gemini" and "FREE tier" in out.err
    monkeypatch.setenv(E.GEMINI_TIER_ENV, "paid")
    assert scoring.main(["--enhance", "gemini", "--json"]) == 0
    assert calls[-1]["include_private"] is True
    assert KEY not in "".join(capsys.readouterr())
