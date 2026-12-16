"""Additional news sources (reference-build parity): SEC Form 4 insider purchases, PR Newswire releases, FDA announcements, Finnhub.

LIVE BEHAVIOUR IS UNVERIFIED: written against documented formats and tested on fixtures only (the build sandbox cannot reach these hosts).
Every item still passes ingest validation, the ticker/company/link checks and the risk gate before it can matter."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urljoin

from defusedxml import ElementTree as ET

from .linkcheck import company_tokens
from .sources import _NS, RawItem, _dt, html_to_text, parse_rss

log = logging.getLogger("anchorline.news.extra")
_EXCH = re.compile(r"\((?:NYSE(?:\s+American|\s+MKT)?|NASDAQ|Nasdaq|AMEX|NYSE\s*Arca)\s*:\s*([A-Z]{1,5}(?:\.[A-Z])?)\)")
_F4_TITLE = re.compile(r"^4(?:/A)?\s+-\s+(?P<name>.+?)\s+\((?P<cik>\d{10})\)\s+\((?P<role>[^)]+)\)")


# ------------------------------------------------------------------ Form 4 (insider open-market purchases)
def parse_form4_atom(xml_text: str) -> list[RawItem]:
    """One RawItem per filing, from the ISSUER entry (the pair also has a reporting-person entry)."""
    root = ET.fromstring(xml_text)
    out: list[RawItem] = []
    seen: set[str] = set()
    for e in root.findall("a:entry", _NS):
        m = _F4_TITLE.match((e.findtext("a:title", default="", namespaces=_NS) or "").strip())
        link_el = e.find("a:link", _NS)
        acc_m = re.search(r"accession-number=([\d-]+)", e.findtext("a:id", default="", namespaces=_NS) or "")
        if not (m and link_el is not None and acc_m) or m.group("role").lower() != "issuer":
            continue
        acc = acc_m.group(1)
        if acc in seen:
            continue
        seen.add(acc)
        out.append(RawItem(source_id="sec_form4", url=link_el.get("href"), headline=f"Form 4 - {m.group('name').title()}",
                           published_at=_dt(e.findtext("a:updated", default=None, namespaces=_NS)), provider_id=acc, publisher="SEC EDGAR",
                           cik=int(m.group("cik")), form_type="4", accession=acc))
    return out


def parse_form4_xml(xml_text: str, min_usd: Decimal = Decimal("250000")) -> dict | None:
    """Return a summary dict if the filing holds an open-market PURCHASE (code P, acquired) worth >= min_usd, else None."""
    root = ET.fromstring(xml_text)
    sym = (root.findtext("issuer/issuerTradingSymbol") or "").strip().upper()
    issuer = (root.findtext("issuer/issuerName") or "").strip()
    owner = (root.findtext("reportingOwner/reportingOwnerId/rptOwnerName") or "an insider").strip()
    rel = root.find("reportingOwner/reportingOwnerRelationship")
    role = "director" if rel is not None and (rel.findtext("isDirector") or "").strip() in ("1", "true") else ""
    if rel is not None and (rel.findtext("officerTitle") or "").strip():
        role = rel.findtext("officerTitle").strip()
    total, shares_sum, prices = Decimal(0), Decimal(0), []
    for t in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        if (t.findtext("transactionCoding/transactionCode") or "").strip() != "P":
            continue
        if (t.findtext("transactionAmounts/transactionAcquiredDisposedCode/value") or "").strip() != "A":
            continue
        try:
            sh = Decimal((t.findtext("transactionAmounts/transactionShares/value") or "0").strip())
            px = Decimal((t.findtext("transactionAmounts/transactionPricePerShare/value") or "0").strip())
        except InvalidOperation:
            continue
        if sh > 0 and px > 0:
            total += sh * px
            shares_sum += sh
            prices.append(px)
    if not sym or total < min_usd:
        return None
    return {"symbol": sym, "issuer": issuer, "owner": owner, "role": role or "insider", "usd": total, "shares": shares_sum,
            "avg_price": (total / shares_sum).quantize(Decimal("0.01"))}


def _f4_xml_href(index_html: str, base: str) -> str | None:
    for href in re.findall(r'href="(/Archives/edgar/data/\d+/\d+/[^"#?]+\.xml)"', index_html, re.I):
        if "xsl" not in href.lower():
            return urljoin(base, href)
    return None


def fetch_form4(get, user_agent: str, max_enrich: int = 12, min_usd: Decimal = Decimal("250000")) -> list[RawItem]:
    if not user_agent:
        raise RuntimeError("SEC_USER_AGENT is required by SEC fair-access policy")
    from .sources import REGISTRY
    ep = next(r[3] for r in REGISTRY if r[0] == "sec_form4")
    h = {"User-Agent": user_agent, "Accept": "application/atom+xml"}
    code, text = get("sec_form4", ep, h)
    if code != 200:
        raise RuntimeError(f"form4 http {code}")
    kept: list[RawItem] = []
    for it in parse_form4_atom(text)[:max_enrich]:
        try:
            c, idx = get("sec_form4", it.url, h)
            href = _f4_xml_href(idx, it.url) if c == 200 else None
            if not href:
                continue
            c2, xml = get("sec_form4", href, h)
            info = parse_form4_xml(xml, min_usd) if c2 == 200 else None
        except Exception as ex:
            log.info("form4 enrich skipped: %s", type(ex).__name__)
            continue
        if not info:
            continue
        it.symbols = [info["symbol"]]
        it.headline = f"Form 4: {info['owner']} ({info['role']}) bought ${info['usd']:,.0f} of {info['issuer']} stock"
        it.body = (f"SEC Form 4 insider filing. {info['owner']}, {info['role']} of {info['issuer']} ({info['symbol']}), reported an open-market "
                   f"purchase of {info['shares']:,.0f} shares at an average ${info['avg_price']} per share, about ${info['usd']:,.0f} in total "
                   f"(transaction code P). Source: the filing at {it.url}.")
        kept.append(it)
    return kept


# ------------------------------------------------------------------ PR Newswire (company-issued releases)
def parse_prnewswire(xml_text: str) -> list[RawItem]:
    out = []
    for it in parse_rss(xml_text, "prnewswire", "PR Newswire"):
        syms = sorted(set(_EXCH.findall(f"{it.headline} {it.body or ''}")))
        if len(syms) == 1:                                  # a release naming several companies is ambiguous evidence
            it.symbols = syms
            out.append(it)
    return out


def fetch_prnewswire(get, max_enrich: int = 10) -> list[RawItem]:
    from .sources import REGISTRY
    ep = next(r[3] for r in REGISTRY if r[0] == "prnewswire")
    code, text = get("prnewswire", ep, {"Accept": "application/rss+xml"})
    if code != 200:
        raise RuntimeError(f"prnewswire http {code}")
    items = parse_prnewswire(text)
    for it in items[:max_enrich]:                           # the release text is the evidence the analyst must quote
        try:
            c, page = get("prnewswire", it.url, {"Accept": "text/html"})
            if c == 200:
                it.body = html_to_text(page, 6000)
        except Exception as ex:
            log.info("prnewswire enrich skipped: %s", type(ex).__name__)
    return items


# ------------------------------------------------------------------ FDA announcements (ticker found by company name)
def fetch_fda(get, resolver) -> list[RawItem]:
    from .sources import REGISTRY
    ep = next(r[3] for r in REGISTRY if r[0] == "fda_press")
    code, text = get("fda_press", ep, {"Accept": "application/rss+xml"})
    if code != 200:
        raise RuntimeError(f"fda http {code}")
    out = []
    for it in parse_rss(text, "fda_press", "U.S. Food and Drug Administration"):
        sym = symbol_from_company_text(resolver, f"{it.headline} {it.body or ''}")
        if sym:
            it.symbols = [sym]
            out.append(it)
    return out


_NAME_INDEX: dict[int, dict[str, set[str]]] = {}


def symbol_from_company_text(resolver, text: str) -> str | None:
    """Exactly one registered company whose full distinctive name appears in the text; else None (fail closed)."""
    if resolver is None or not resolver.names:
        return None
    idx = _NAME_INDEX.get(id(resolver))
    if idx is None:
        idx = {}
        for tk, title in resolver.names.items():
            toks = company_tokens(title)
            name = " ".join(toks)
            if len(name) >= 5:
                idx.setdefault(name, set()).add(tk)
        _NAME_INDEX.clear()
        _NAME_INDEX[id(resolver)] = idx
    low = " " + " ".join(re.findall(r"[a-z0-9]+", text.lower())) + " "
    hits: set[str] = set()
    for name, tks in idx.items():
        if f" {name} " in low:
            hits |= tks
    return next(iter(hits)) if len(hits) == 1 else None


# ------------------------------------------------------------------ Finnhub general market news (needs FINNHUB_API_KEY)
def parse_finnhub(payload: list) -> list[RawItem]:
    out = []
    for n in payload or []:
        rel = [x.strip().upper() for x in str(n.get("related") or "").split(",") if x.strip()]
        if len(set(rel)) != 1 or not (n.get("url") and n.get("headline")):
            continue
        ts = n.get("datetime")
        out.append(RawItem(source_id="finnhub_news", url=n["url"], headline=n["headline"],
                           published_at=datetime.fromtimestamp(int(ts), tz=timezone.utc) if ts else None,
                           provider_id=str(n.get("id")), publisher=n.get("source") or "Finnhub", body=html_to_text(n.get("summary") or "", 3000),
                           symbols=rel[:1]))
    return out


def fetch_finnhub(get, key: str) -> list[RawItem]:
    if not key:
        raise RuntimeError("FINNHUB_API_KEY missing")
    from .sources import REGISTRY
    ep = next(r[3] for r in REGISTRY if r[0] == "finnhub_news")
    code, text = get("finnhub_news", ep, {"X-Finnhub-Token": key})
    if code != 200:
        raise RuntimeError(f"finnhub http {code}")
    return parse_finnhub(json.loads(text))
