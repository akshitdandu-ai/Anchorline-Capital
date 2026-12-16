"""Gemini backend against a FAKE HTTP transport (no key exists in CI). Proves parsing, fallback and failure handling only."""
from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import select

from app.analyst import LLMTransient, analyze_event
from app.config import Settings
from app.llm_gemini import GeminiLLM, parse_json_text
from app.models import EventAnalysis
from tests.conftest import T0
from tests.test_analyst import FakeLLM, good, mk_event


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def ok_body(d):
    return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "```json\n" + json.dumps(d) + "\n```"}]}}],
            "usageMetadata": {"promptTokenCount": 900, "candidatesTokenCount": 250}}


def test_parse_and_usage_and_key_in_header_not_url():
    seen = {}

    def h(req):
        seen["url"], seen["key"] = str(req.url), req.headers.get("x-goog-api-key")
        return httpx.Response(200, json=ok_body(good()))
    out, usage = GeminiLLM("gemini-2.5-flash", "KEY123", client(h)).analyze("sys", "usr")
    assert out["ticker"] == "EXRB" and usage == {"input_tokens": 900, "output_tokens": 250}
    assert seen["key"] == "KEY123" and "KEY123" not in seen["url"]


def test_fallback_to_next_model_on_429_and_404_records_answering_model():
    calls = []

    def h(req):
        m = req.url.path.split("/")[-1].split(":")[0]
        calls.append(m)
        if m == "a":
            return httpx.Response(429, json={})
        if m == "b":
            return httpx.Response(404, json={})
        return httpx.Response(200, json=ok_body(good()))
    llm = GeminiLLM("a", "k", client(h), fallbacks=("b", "c"))
    llm.analyze("s", "u")
    assert calls == ["a", "b", "c"] and llm.model == "c"


def test_all_models_exhausted_is_transient_and_bad_key_is_permanent():
    llm = GeminiLLM("a", "k", client(lambda r: httpx.Response(503, json={})), fallbacks=("b",))
    with pytest.raises(LLMTransient):
        llm.analyze("s", "u")
    with pytest.raises(RuntimeError) as ei:
        GeminiLLM("a", "k", client(lambda r: httpx.Response(400, json={}))).analyze("s", "u")
    assert not isinstance(ei.value, LLMTransient) and "k" not in str(ei.value).replace("http", "")


def test_timeout_is_transient():
    def h(req):
        raise httpx.ReadTimeout("slow")
    with pytest.raises(LLMTransient):
        GeminiLLM("a", "k", client(h), fallbacks=()).analyze("s", "u")


def test_safety_block_is_not_usable():
    body = {"candidates": [{"finishReason": "SAFETY"}]}
    with pytest.raises(RuntimeError):
        GeminiLLM("a", "k", client(lambda r: httpx.Response(200, json=body)), fallbacks=()).analyze("s", "u")


def test_non_object_json_rejected():
    with pytest.raises(ValueError):
        parse_json_text("[1,2]")


def test_transient_llm_error_leaves_event_for_retry_and_persists_nothing(session):
    ev = mk_event(session)
    res = analyze_event(session, ev, FakeLLM(exc=LLMTransient("429")), T0, None, None)
    assert res.transient and not res.ok
    assert ev.status == "new"
    assert session.scalars(select(EventAnalysis)).first() is None


def test_provider_resolution(monkeypatch):
    base = dict(database_url="sqlite://")
    assert Settings(**base, gemini_api_key="g").resolved_provider() == "gemini"
    assert Settings(**base, gemini_api_key="g", anthropic_api_key="a").resolved_provider() == "anthropic"
    assert Settings(**base, gemini_api_key="g", anthropic_api_key="a", llm_provider="gemini").resolved_provider() == "gemini"
    assert Settings(**base).resolved_provider() == ""
