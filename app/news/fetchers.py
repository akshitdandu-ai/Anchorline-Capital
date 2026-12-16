"""Network fetchers. All HTTP goes through an injectable `Getter` so tests use fixtures; production uses safe_get
(allowlisted https hosts, redirect re-validation, size cap). Live behaviour UNVERIFIED until run from a networked host."""
from __future__ import annotations

import json
import logging
from typing import Callable

import httpx

from .sources import (ALLOWED_HOSTS, RawItem, edgar_primary_doc_url, html_to_text, parse_alpaca_news, parse_edgar_atom, parse_rss,
                      safe_get, REGISTRY)

log = logging.getLogger("anchorline.news")
Getter = Callable[[str, str, dict | None], tuple[int, str]]    # (source_id, url, headers) -> (status, text)


def make_getter(timeout: float = 15.0) -> Getter:
    client = httpx.Client(timeout=timeout)

    def get(source_id: str, url: str, headers: dict | None = None) -> tuple[int, str]:
        allowed = None if source_id == "link_check" else ALLOWED_HOSTS[source_id]    # link_check: any PUBLIC https host (SSRF-guarded)
        r = safe_get(client, url, allowed, headers=headers)
        return r.status_code, r.text
    return get


def _endpoint(source_id: str) -> str:
    return next(r[3] for r in REGISTRY if r[0] == source_id)


def fetch_edgar(get: Getter, user_agent: str, max_enrich: int = 15) -> list[RawItem]:
    if not user_agent:
        raise RuntimeError("SEC_USER_AGENT is required by SEC fair-access policy")
    h = {"User-Agent": user_agent, "Accept": "application/atom+xml"}
    code, text = get("sec_edgar_8k", _endpoint("sec_edgar_8k"), h)
    if code != 200:
        raise RuntimeError(f"edgar http {code}")
    items = parse_edgar_atom(text)
    enriched = 0
    for it in items:                       # filing text is the evidence the analyst must quote
        if enriched >= max_enrich:
            break
        try:
            c, idx = get("sec_edgar_8k", it.url, h)
            if c != 200:
                continue
            doc = edgar_primary_doc_url(idx, it.url)
            if not doc:
                continue
            c2, body = get("sec_edgar_8k", doc, h)
            if c2 == 200:
                it.body = html_to_text(body, 12000)
                enriched += 1
        except Exception as ex:
            log.info("edgar enrich skipped: %s", type(ex).__name__)
    return items


def fetch_fed(get: Getter) -> list[RawItem]:
    code, text = get("fed_press", _endpoint("fed_press"), {"Accept": "application/rss+xml"})
    if code != 200:
        raise RuntimeError(f"fed http {code}")
    return parse_rss(text, "fed_press", "Federal Reserve")


def fetch_alpaca_news(get: Getter, key_id: str, secret: str, limit: int = 50) -> list[RawItem]:
    if not (key_id and secret):
        raise RuntimeError("alpaca credentials missing")
    code, text = get("alpaca_news", f"{_endpoint('alpaca_news')}?limit={limit}&sort=desc&include_content=true",
                     {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret})
    if code != 200:
        raise RuntimeError(f"alpaca news http {code}")
    items = parse_alpaca_news(json.loads(text))
    return [i for i in items if len(i.symbols) == 1]      # multi-symbol headlines are ambiguous: not tradable evidence
