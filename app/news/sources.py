"""Source adapters + SSRF-safe fetch. Parsers are tested against SYNTHETIC fixtures that follow the documented
formats; live behaviour is UNVERIFIED from the build sandbox (sec.gov / data.alpaca.markets were blocked)."""
from __future__ import annotations

import html
import ipaddress
import re
import socket
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import httpx
from defusedxml import ElementTree as ET

MAX_BYTES = 2_000_000
ALLOWED_HOSTS = {
    "sec_edgar_8k": {"www.sec.gov", "data.sec.gov"},
    "fed_press": {"www.federalreserve.gov"},
    "alpaca_news": {"data.alpaca.markets"},
    "sec_form4": {"www.sec.gov", "data.sec.gov"},
    "prnewswire": {"www.prnewswire.com"},
    "fda_press": {"www.fda.gov"},
    "finnhub_news": {"finnhub.io"},
}
REGISTRY = [
    # id, name, category, endpoint, documented prior-tier reliability (NOT learned), fetch interval
    ("sec_edgar_8k", "SEC EDGAR current 8-K filings", "primary_regulatory",
     "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&company=&dateb=&owner=include&start=0&count=100&output=atom", "0.90", 60),
    ("fed_press", "Federal Reserve press releases", "official_macro", "https://www.federalreserve.gov/feeds/press_all.xml", "0.95", 300),
    ("alpaca_news", "Alpaca news API (licensed feed)", "licensed_news", "https://data.alpaca.markets/v1beta1/news", "0.60", 60),
    ("sec_form4", "SEC EDGAR Form 4 insider purchases", "primary_regulatory",
     "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&company=&dateb=&owner=include&start=0&count=100&output=atom", "0.70", 300),
    ("prnewswire", "PR Newswire company press releases", "company_release", "https://www.prnewswire.com/rss/news-releases-list.rss", "0.65", 120),
    ("fda_press", "FDA press announcements", "regulator_news", "https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/press-releases/rss.xml", "0.80", 600),
    ("finnhub_news", "Finnhub market news", "licensed_news", "https://finnhub.io/api/v1/news?category=general", "0.50", 300),
]
INTERESTING_8K_ITEMS = {"1.01", "1.02", "1.03", "2.01", "2.02", "2.05", "3.01", "4.02", "5.02", "8.01"}


class FetchBlocked(RuntimeError):
    pass


@dataclass
class RawItem:
    source_id: str
    url: str
    headline: str
    published_at: datetime | None
    provider_id: str | None = None
    publisher: str | None = None
    body: str | None = None
    symbols: list[str] = field(default_factory=list)
    cik: int | None = None
    form_type: str | None = None
    accession: str | None = None


def _is_public_ip(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return True


def check_url(url: str, allowed_hosts: set[str] | None, resolve: bool = True) -> None:
    """allowed_hosts=None means "any public https host" (used only for link verification); private/loopback addresses are always refused."""
    u = urlparse(url)
    if u.scheme != "https":
        raise FetchBlocked(f"non-https URL refused: {url[:80]}")
    if allowed_hosts is not None and (u.hostname or "").lower() not in allowed_hosts:
        raise FetchBlocked(f"host not in allowlist: {u.hostname}")
    if u.port not in (None, 443):
        raise FetchBlocked("non-standard port refused")
    if resolve and not _is_public_ip(u.hostname):
        raise FetchBlocked("host resolves to a non-public address")


def safe_get(client: httpx.Client, url: str, allowed_hosts: set[str] | None, headers: dict | None = None, resolve: bool = True) -> httpx.Response:
    """Allowlisted https GET; redirects followed manually (<=3) with every hop re-validated; body size capped."""
    for _ in range(4):
        check_url(url, allowed_hosts, resolve)
        r = client.get(url, headers=headers, follow_redirects=False)
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
            url = urljoin(url, r.headers["location"])
            continue
        if len(r.content) > MAX_BYTES:
            raise FetchBlocked("response too large")
        return r
    raise FetchBlocked("too many redirects")


def _dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        try:
            from email.utils import parsedate_to_datetime
            d = parsedate_to_datetime(s)
        except Exception:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------------ EDGAR
_TITLE = re.compile(r"^(?P<form>[\w\-/]+)\s+-\s+(?P<name>.+?)\s+\((?P<cik>\d{10})\)\s+\((?P<role>[^)]+)\)")
_NS = {"a": "http://www.w3.org/2005/Atom"}


def parse_edgar_atom(xml_text: str) -> list[RawItem]:
    root = ET.fromstring(xml_text)
    seen: set[str] = set()
    out: list[RawItem] = []
    for e in root.findall("a:entry", _NS):
        title = (e.findtext("a:title", default="", namespaces=_NS) or "").strip()
        m = _TITLE.match(title)
        link_el = e.find("a:link", _NS)
        link = link_el.get("href") if link_el is not None else None
        acc_m = re.search(r"accession-number=([\d-]+)", e.findtext("a:id", default="", namespaces=_NS) or "")
        if not (m and link and acc_m):
            continue
        acc = acc_m.group(1)
        if acc in seen or m.group("role").lower() not in ("filer", "subject"):
            continue  # each filing is listed once per role; keep the first
        seen.add(acc)
        out.append(RawItem(source_id="sec_edgar_8k", url=link, headline=f"{m.group('form')} - {m.group('name').title()}",
                           published_at=_dt(e.findtext("a:updated", default=None, namespaces=_NS)), provider_id=acc,
                           publisher="SEC EDGAR", cik=int(m.group("cik")), form_type=m.group("form"), accession=acc))
    return out


def edgar_primary_doc_url(index_html: str, base: str) -> str | None:
    for href in re.findall(r'href="(/Archives/edgar/data/\d+/\d+/[^"#?]+\.htm)"', index_html, re.I):
        if "-index" not in href:
            return urljoin(base, href)
    return None


def html_to_text(raw: str, limit: int = 30000) -> str:
    raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(raw)).strip()[:limit]


def extract_8k_items(text: str) -> list[str]:
    return sorted(set(re.findall(r"\bItem\s+(\d\.\d{2})\b", text, re.I)))


# ------------------------------------------------------------------ RSS (Fed etc.)
def parse_rss(xml_text: str, source_id: str, publisher: str) -> list[RawItem]:
    root = ET.fromstring(xml_text)
    out = []
    for it in root.iter("item"):
        link = (it.findtext("link") or "").strip()
        title = (it.findtext("title") or "").strip()
        if not (link and title):
            continue
        out.append(RawItem(source_id=source_id, url=link, headline=title, published_at=_dt(it.findtext("pubDate")),
                           provider_id=(it.findtext("guid") or link).strip(), publisher=publisher,
                           body=html_to_text(it.findtext("description") or "", 2000)))
    return out


# ------------------------------------------------------------------ Alpaca news (JSON)
def parse_alpaca_news(payload: dict) -> list[RawItem]:
    out = []
    for n in (payload or {}).get("news", []):
        if not (n.get("url") and n.get("headline")):
            continue
        out.append(RawItem(source_id="alpaca_news", url=n["url"], headline=n["headline"], published_at=_dt(n.get("created_at")),
                           provider_id=str(n.get("id")), publisher=n.get("source") or "unknown",
                           body=html_to_text(n.get("content") or n.get("summary") or "", 6000), symbols=list(n.get("symbols") or [])))
    return out
