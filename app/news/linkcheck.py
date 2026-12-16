"""Deterministic checks that a news story is usable evidence (reference-build rules). No LLM involved.

* company_named: the story must name the US company behind the ticker (e.g. TSCO is Tesco in London, Tractor Supply in New York).
* link_ok: the link must open (HTTP 200), not be paywalled, be English, and carry the headline.
All checks FAIL CLOSED: if we cannot show the story supports the ticker, it is not traded."""
from __future__ import annotations

import re

_SUFFIX = {"inc", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "holdings", "holding", "group", "the", "class", "common",
           "stock", "de", "sa", "nv", "lp", "llc", "trust", "technologies", "international", "intl", "and", "of"}
_PAYWALL = ("subscribe to read", "subscribe to continue", "subscription required", "sign in to continue", "log in to continue",
            "to continue reading", "unlock this article", "paywall")
_STOP = {"that", "with", "from", "this", "will", "have", "after", "over", "into", "their", "about", "than", "said", "says", "also"}


def _words(t: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (t or "").lower())


def company_tokens(title: str) -> list[str]:
    return [w for w in _words(title) if w not in _SUFFIX and len(w) >= 3]


def company_named(ticker: str, company_title: str | None, text: str) -> tuple[bool, str]:
    """True if the text mentions the registered company name (any distinctive token) or the ticker in an exchange-style tag."""
    if not company_title:
        return False, "no registered company name to check the story against"
    low = " " + " ".join(_words(text)) + " "
    toks = company_tokens(company_title)
    if toks and any(f" {t} " in low for t in toks[:3]):
        return True, "ok"
    if re.search(rf"\b(?:nyse|nasdaq|amex|nysemkt|otc)\s*[:\-]\s*{re.escape(ticker.upper())}\b", text or "", re.I):
        return True, "ok"
    return False, f"story does not name the company behind {ticker} ({company_title})"


BOT_BLOCK_CODES = (401, 403, 429)


def is_bot_block(code: int | None, exc_name: str) -> bool:
    """Publisher refused our automated request (not a missing page): 401/403/429, or a slow/closed connection. 404/410/5xx and paywalls still fail."""
    return code in BOT_BLOCK_CODES or (code is None and any(k in (exc_name or "") for k in ("Timeout", "ConnectError", "RemoteProtocol")))


def link_ok(code: int | None, page: str | None, headline: str) -> tuple[bool, str]:
    if code != 200 or not page:
        return False, f"link did not open (HTTP {code})"
    low = page.lower()
    if len(page) < 600:
        return False, "page too short to be a story"
    if any(p in low for p in _PAYWALL):
        return False, "page is behind a paywall"
    sample = _words(page[:20000])
    english = sum(1 for w in sample if w in ("the", "and", "of", "to", "in", "for", "is", "on"))
    if not sample or english / max(1, len(sample)) < 0.03:
        return False, "page does not look like English text"
    hw = [w for w in _words(headline) if len(w) >= 4 and w not in _STOP]
    if hw:
        hit = sum(1 for w in set(hw) if w in set(sample))
        if hit / len(set(hw)) < 0.6:
            return False, "page does not carry the headline (list page or different story)"
    return True, "ok"
