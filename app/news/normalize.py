from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

_TRACKING = re.compile(r"^(utm_|fbclid|gclid|mc_|ref$|src$|cmpid)", re.I)
_STOP = set("a an the of to in for on at by with and or as is are was were be been this that its it from after before over under inc corp co ltd plc llc announces announced reports reported said says".split())
RUMOUR_PAT = re.compile(r"\b(rumou?rs?|reportedly|according to (?:people|sources)|sources? (?:say|said|familiar)|speculat\w+|unconfirmed|could be (?:acquired|bought)|said to be|talks? (?:may|could))\b", re.I)
COMMENTARY_PAT = re.compile(r"\b(why\b.*\b(?:stock|shares)|should you (?:buy|sell)|opinion|analysis:|what to (?:know|watch)|here'?s (?:why|what)|top \d+|stocks? to (?:buy|watch))\b", re.I)


def canonical_url(url: str) -> str:
    u = urlparse(url.strip())
    q = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=False) if not _TRACKING.match(k)]
    host = (u.hostname or "").lower()
    path = re.sub(r"/+$", "", u.path) or "/"
    return urlunparse((u.scheme.lower() or "https", host, path, "", urlencode(sorted(q)), ""))


def content_hash(*parts: str) -> str:
    norm = " ".join(re.sub(r"\s+", " ", (p or "").strip().lower()) for p in parts)
    return hashlib.sha256(norm.encode()).hexdigest()


def tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in _STOP and len(w) > 2}


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def classify_kind(source_category: str, headline: str) -> str:
    """official_disclosure | original | rumour | commentary. Rumour/commentary can inform but never trigger entries alone."""
    if source_category in ("primary_regulatory",):
        return "official_disclosure"
    if source_category == "official_macro":
        return "macro"
    if RUMOUR_PAT.search(headline):
        return "rumour"
    if COMMENTARY_PAT.search(headline):
        return "commentary"
    return "original"
