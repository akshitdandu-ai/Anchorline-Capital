"""Sender authentication. A From header alone proves nothing.

We trust ONLY the topmost Authentication-Results header, and only if its authserv-id is in TRUSTED_AUTHSERV_IDS
(that header was prepended by our own receiving server; anything lower or from another id may be attacker-supplied).
Verified requires: dmarc=pass aligned with the From domain, OR dkim=pass whose d= is aligned with the From domain.
SPF alone is NOT sufficient. Missing/unknown/failed => not verified => the message is never a command.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from email.message import Message
from email.utils import getaddresses

AR_RE = re.compile(r"(?P<method>dkim|dmarc|spf)\s*=\s*(?P<res>[a-z]+)(?P<rest>[^;]*)", re.I)


@dataclass
class AuthResult:
    status: str            # verified | unverified | failed
    evidence: str
    from_addr: str | None = None


def from_address(msg: Message) -> tuple[str | None, str]:
    vals = msg.get_all("From") or []
    if len(vals) != 1:
        return None, f"expected exactly one From header, found {len(vals)}"
    addrs = getaddresses(vals)
    if len(addrs) != 1 or "@" not in addrs[0][1]:
        return None, "From must contain exactly one address"
    return addrs[0][1].strip().lower(), "ok"


def _aligned(d: str, from_domain: str) -> bool:
    d, from_domain = d.lower().strip("."), from_domain.lower().strip(".")
    if d.count(".") < 1:
        return False
    return from_domain == d or from_domain.endswith("." + d)   # relaxed alignment, signer must be the domain or its parent


def verify_sender(msg: Message, expected_from: str, trusted_ids: list[str]) -> AuthResult:
    addr, why = from_address(msg)
    if addr is None:
        return AuthResult("failed", why)
    if addr != expected_from.lower():
        return AuthResult("failed", f"From {addr} is not the control sender", addr)
    if not trusted_ids:
        return AuthResult("unverified", "TRUSTED_AUTHSERV_IDS not configured; cannot authenticate", addr)
    ars = msg.get_all("Authentication-Results") or []
    if not ars:
        return AuthResult("unverified", "no Authentication-Results header", addr)
    top = " ".join(str(ars[0]).split())
    authserv = top.split(";", 1)[0].strip().split(" ")[0].lower()
    if authserv not in [t.lower() for t in trusted_ids]:
        return AuthResult("unverified", f"topmost Authentication-Results from untrusted authserv-id {authserv!r}", addr)
    domain = addr.split("@", 1)[1]
    results: dict[str, list[tuple[str, str]]] = {"dkim": [], "dmarc": [], "spf": []}
    for m in AR_RE.finditer(top):
        results[m.group("method").lower()].append((m.group("res").lower(), m.group("rest")))
    for res, rest in results["dmarc"]:
        if res == "pass":
            hf = re.search(r"header\.from\s*=\s*([^\s;]+)", rest, re.I)
            if hf and (hf.group(1).lower().strip(".") == domain or _aligned(hf.group(1), domain)):
                return AuthResult("verified", f"dmarc=pass header.from={hf.group(1)} via {authserv}", addr)
    for res, rest in results["dkim"]:
        if res == "pass":
            d = re.search(r"header\.(?:d|i)\s*=\s*@?([^\s;]+)", rest, re.I)
            if d:
                dom = d.group(1).split("@")[-1]
                if _aligned(dom, domain):
                    return AuthResult("verified", f"dkim=pass d={dom} aligned with {domain} via {authserv}", addr)
    summary = ", ".join(f"{k}={'/'.join(r for r, _ in v) or 'none'}" for k, v in results.items())
    return AuthResult("failed", f"no aligned dmarc/dkim pass ({summary}) via {authserv}", addr)
