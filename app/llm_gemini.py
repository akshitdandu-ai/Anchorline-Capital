"""Google Gemini (free-tier capable) backend for the analyst. Same contract as AnthropicLLM: it only PROPOSES JSON;
validation, risk and execution remain deterministic. LIVE CALLS UNVERIFIED until a GEMINI_API_KEY is supplied."""
from __future__ import annotations

import json
import re

import httpx

from .analyst import EventAnalysisModel, LLMTransient

HOST = "generativelanguage.googleapis.com"
BASE = f"https://{HOST}/v1beta/models"
# Chosen by LIVE test with the pilot key (synthetic text, schema-valid output). 2.5-* returned 404 for this key; bigger models timed out/503.
DEFAULT_MODEL = "gemini-3.1-flash-lite"
DEFAULT_FALLBACKS = ("gemini-3.5-flash-lite", "gemini-3-flash-preview")


def _schema_hint() -> str:
    props = EventAnalysisModel.model_json_schema().get("properties", {})
    return json.dumps({k: {t: v for t, v in p.items() if t in ("type", "enum", "anyOf", "items", "maxLength")} for k, p in props.items()}, separators=(",", ":"))


def parse_json_text(text: str) -> dict:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.I)
    d = json.loads(t)
    if not isinstance(d, dict):
        raise ValueError("model returned non-object JSON")
    return d


class ModelUnavailable(RuntimeError):
    pass


class GeminiLLM:
    def __init__(self, model: str, api_key: str, client: httpx.Client | None = None, timeout: float = 25.0,
                 fallbacks: tuple[str, ...] = DEFAULT_FALLBACKS):
        if not api_key:
            raise ValueError("GEMINI_API_KEY missing")
        self.model, self._key = model, api_key
        self._chain = [model] + [m for m in fallbacks if m != model]     # each model has its OWN free-tier quota
        self._http = client or httpx.Client(timeout=timeout)

    def analyze(self, system: str, user: str) -> tuple[dict, dict]:
        """Try the primary model, then fallbacks, on quota/availability errors only. Permanent errors (bad key) stop at once."""
        last: Exception | None = None
        for m in self._chain:
            try:
                out = self._call(m, system, user)
                self.model = m                                   # records the model that actually answered (audit/cost)
                return out
            except LLMTransient as ex:
                last = ex
            except ModelUnavailable as ex:                       # 404 for this model name on this key: try the next one
                last = ex
        raise LLMTransient(f"all gemini models exhausted: {last}")

    def _call(self, model: str, system: str, user: str) -> tuple[dict, dict]:
        body = {
            "systemInstruction": {"parts": [{"text": system + "\n\nOutput: ONE JSON object (no prose, no markdown) with exactly these fields "
                                                              "and types (JSON-schema property list): " + _schema_hint()}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0, "maxOutputTokens": 4096},
        }
        try:
            r = self._http.post(f"{BASE}/{model}:generateContent", headers={"x-goog-api-key": self._key, "content-type": "application/json"}, json=body)
        except (httpx.TimeoutException, httpx.TransportError) as ex:
            raise LLMTransient(f"gemini network error: {type(ex).__name__}") from None
        if r.status_code in (429, 500, 502, 503, 504):
            raise LLMTransient(f"gemini http {r.status_code}")
        if r.status_code == 404:
            raise ModelUnavailable(f"gemini model {model} not available to this key")
        if r.status_code != 200:
            raise RuntimeError(f"gemini http {r.status_code}")          # permanent (bad key/model): never logged with the key
        j = r.json()
        cands = j.get("candidates") or []
        if not cands or cands[0].get("finishReason") in ("SAFETY", "RECITATION", "MAX_TOKENS", "BLOCKLIST", "PROHIBITED_CONTENT"):
            raise RuntimeError(f"gemini no usable candidate ({(cands[0].get('finishReason') if cands else 'empty')})")
        text = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))
        u = j.get("usageMetadata", {})
        usage = {"input_tokens": int(u.get("promptTokenCount", 0) or 0),
                 "output_tokens": int((u.get("candidatesTokenCount", 0) or 0) + (u.get("thoughtsTokenCount", 0) or 0))}
        return parse_json_text(text), usage
