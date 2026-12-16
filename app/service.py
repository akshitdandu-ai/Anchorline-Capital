"""One decision cycle + housekeeping. Order is fixed: reconcile -> policy -> health -> exits -> (ingest -> analyse -> rank -> enter).
Exits and reconciliation ALWAYS run; every entry-side failure fails closed (no trade) and is recorded."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import clock, learning
from .analyst import LLM, analyze_event
from .broker.base import Broker, BrokerError
from .config import Settings
from .execution import Candidate, Executor
from .mail.base import InboundMail, OutboundMail
from .mail.inbound import process_inbound
from .models import KV, EventAnalysis, Heartbeat, NewsEvent, NewsSource, Opportunity, RiskIncident, Snapshot, Trade, audit
from .news import fetchers
from .news.ingest import ingest_items
from .news.sources import REGISTRY
from .news.tickers import TickerResolver
from .policy import Policy
from .news import extra, linkcheck
from .risk import looks_like_takeover_target
from .policy_store import current_policy, ensure_baseline, sync_operator_defaults
from .ranking import score_candidate
from .rationale import build_entry_rationale
from .analyst import EventAnalysisModel

log = logging.getLogger("anchorline.service")
MAX_ANALYSES_PER_CYCLE = 6
BREAKER_THRESHOLD = 3


@dataclass
class Runtime:
    settings: Settings
    broker: Broker
    llm: LLM | None = None
    mail_in: InboundMail | None = None
    mail_out: OutboundMail | None = None
    getter: Any = None                    # news Getter (injectable)
    resolver: TickerResolver | None = None
    deadline: float | None = None         # time.monotonic() budget for serverless ticks
    executor: Executor = field(init=False)

    def __post_init__(self):
        self.executor = Executor(self.broker)


def seed_sources(s: Session) -> None:
    for sid, name, cat, ep, rel, iv in REGISTRY:
        if s.get(NewsSource, sid) is None:
            s.add(NewsSource(id=sid, name=name, category=cat, endpoint=ep, base_reliability=Decimal(rel), fetch_interval_s=iv))
    s.flush()


def heartbeat(s: Session, component: str, now: datetime, detail: dict | None = None):
    h = s.get(Heartbeat, component)
    if h is None:
        s.add(Heartbeat(component=component, at=now, detail=detail or {}))
    else:
        h.at, h.detail = now, detail or {}


def _kv(s: Session, key: str, default: dict) -> dict:
    r = s.get(KV, key)
    return dict(r.value) if r else dict(default)


def control_state(s: Session) -> dict:
    """{'paused': bool, 'close_all': bool, ...} set only by authenticated PAUSE / RESUME / PAUSE AND CLOSE emails."""
    return _kv(s, "control_state", {"paused": False, "close_all": False})


def _kv_set(s: Session, key: str, value: dict):
    r = s.get(KV, key)
    if r is None:
        s.add(KV(key=key, value=value))
    else:
        r.value = value


def breaker_state(s: Session) -> dict:
    return _kv(s, "breaker", {"consecutive_failures": 0})


def entry_window(policy: Policy, now: datetime) -> tuple[bool, str]:
    sess = clock.current_session_date(now)
    if sess is None or not clock.market_is_open(now):
        return False, "market closed"
    if not (policy.pilot_start <= sess <= policy.pilot_end):
        return False, "outside pilot window"
    since, to_close = clock.minutes_since_open(now), clock.minutes_to_close(now)
    if since is not None and since < policy.entry_delay_minutes_after_open:
        return False, "opening-auction settling period"
    if to_close is not None and to_close < policy.entry_cutoff_minutes_before_close:
        return False, "inside pre-close no-entry window"
    return True, "ok"


def _load_resolver(rt: Runtime, s: Session, now: datetime) -> TickerResolver | None:
    if rt.resolver is not None:
        return rt.resolver
    cached = _kv(s, "ticker_map", {})
    fresh = cached.get("at") and (now - datetime.fromisoformat(cached["at"])) < timedelta(hours=24)
    payload = cached.get("payload") if fresh else None
    if payload is None and rt.getter is not None:
        try:
            code, text = rt.getter("sec_edgar_8k", "https://www.sec.gov/files/company_tickers.json", {"User-Agent": rt.settings.sec_user_agent})
            if code == 200:
                payload = json.loads(text)
                _kv_set(s, "ticker_map", {"at": now.isoformat(), "payload": payload})
        except Exception as ex:
            log.warning("ticker map refresh failed: %s", type(ex).__name__)
    if payload is None:
        payload = cached.get("payload")        # stale map is better than none for mapping facts that rarely change
    if payload is None:
        return None
    tradable = {a.symbol for a in rt.broker.list_assets() if a.tradable}
    rt.resolver = TickerResolver.from_sec_company_tickers(payload, tradable)
    return rt.resolver


def _record_source(s: Session, sid: str, ok: bool, now: datetime, err: str | None = None):
    src = s.get(NewsSource, sid)
    if src is None:
        return
    if ok:
        src.status, src.last_success_at, src.error_count, src.last_error = "ok", now, 0, None
    else:
        src.error_count += 1
        src.status = "down" if src.error_count >= 3 else "degraded"
        src.last_error_at, src.last_error = now, (err or "")[:300]


def fetch_news(rt: Runtime, s: Session, policy: Policy, now: datetime) -> dict:
    stats: dict[str, Any] = {}
    if rt.getter is None:
        return {"skipped": "no news getter configured"}
    resolver = _load_resolver(rt, s, now)
    if resolver is None:
        return {"skipped": "ticker mapping unavailable; no news can be mapped to tickers"}
    jobs = {"sec_edgar_8k": lambda: fetchers.fetch_edgar(rt.getter, rt.settings.sec_user_agent),
            "fed_press": lambda: fetchers.fetch_fed(rt.getter),
            "alpaca_news": lambda: fetchers.fetch_alpaca_news(rt.getter, rt.settings.alpaca_key_id, rt.settings.alpaca_secret_key),
            "sec_form4": lambda: extra.fetch_form4(rt.getter, rt.settings.sec_user_agent),
            "prnewswire": lambda: extra.fetch_prnewswire(rt.getter),
            "fda_press": lambda: extra.fetch_fda(rt.getter, resolver),
            "finnhub_news": lambda: extra.fetch_finnhub(rt.getter, rt.settings.finnhub_api_key)}
    for sid, fn in jobs.items():
        if sid not in rt.settings.news_sources_enabled or (policy.allowed_sources is not None and sid not in policy.allowed_sources):
            continue
        if sid == "finnhub_news" and not rt.settings.finnhub_api_key:
            continue                                     # optional source: silently off until a (free) key is set
        if rt.deadline is not None and time.monotonic() > rt.deadline - 12:
            stats[sid] = {"skipped": "time budget used up this tick"}
            continue
        try:
            items = fn()
            stats[sid] = ingest_items(s, items, resolver, policy, now)
            _record_source(s, sid, True, now)
        except Exception as ex:
            stats[sid] = {"error": type(ex).__name__}
            _record_source(s, sid, False, now, f"{type(ex).__name__}: {str(ex)[:200]}")
        s.commit()
    return stats


def _story_supports_ticker(rt: Runtime, s: Session, ev: NewsEvent, now: datetime) -> tuple[bool, str]:
    """Company-name match + link check. Fails closed: no registered name or an unreachable link means the story is not used."""
    resolver = _load_resolver(rt, s, now)
    name = resolver.names.get((ev.ticker or "").upper()) if resolver is not None else None
    ok, why = linkcheck.company_named(ev.ticker or "", name, f"{ev.headline or ''} {ev.excerpt or ''}")
    if not ok:
        return False, why
    if rt.getter is None or not ev.canonical_url:
        return False, "no way to verify that the link opens"
    try:
        code, page = rt.getter("link_check", ev.canonical_url, {"User-Agent": "Mozilla/5.0 (compatible; AnchorlinePilot/1.0)", "Accept-Language": "en"})
    except Exception as ex:
        if linkcheck.is_bot_block(None, type(ex).__name__):
            return _accept_blocked_link(ev, f"fetch {type(ex).__name__}")
        return False, f"link could not be fetched ({type(ex).__name__})"
    if linkcheck.is_bot_block(code, ""):
        return _accept_blocked_link(ev, f"HTTP {code}")
    return linkcheck.link_ok(code, page, ev.headline or "")


def _accept_blocked_link(ev: NewsEvent, what: str) -> tuple[bool, str]:
    """The publisher refuses automated requests (a person can normally still open the page). The licensed feed's own text already named the
    company (checked above), so the story stays usable, but the caveat travels with it into the audit log and the written reason."""
    ev.link_note = f"the publisher's site blocks automated access ({what}), so the page could not be machine-checked; open the link in a browser to read it"
    return True, "link blocks automated access; accepted on the feed's own text"


def evaluate_and_enter(rt: Runtime, s: Session, policy: Policy, version: int, now: datetime) -> dict:
    out = {"analysed": 0, "candidates": 0, "entered": 0, "rejected": 0}
    if rt.llm is None:
        out["skipped"] = "no LLM configured: no analysis, no entries"
        return out
    sess = clock.current_session_date(now).isoformat()
    events = s.scalars(select(NewsEvent).where(NewsEvent.status == "new", NewsEvent.is_cluster_primary == True)   # noqa: E712
                       .order_by(NewsEvent.published_at.desc()).limit(MAX_ANALYSES_PER_CYCLE * 3)).all()
    cands: list[tuple[Candidate, Opportunity]] = []
    for ev in events:
        if out["analysed"] >= MAX_ANALYSES_PER_CYCLE or (rt.deadline is not None and time.monotonic() > rt.deadline):
            break
        max_age = policy.news_max_age_intraday_hours if clock.market_is_open(now) else policy.news_max_age_premarket_hours
        if ev.published_at is not None and (now - ev.published_at) > timedelta(hours=max_age):
            ev.status, ev.reject_reason = "rejected", f"story older than {max_age}h (reference-build freshness rule)"
            s.commit()
            continue
        if ev.kind == "original":                    # third-party story: it must really support this ticker (official filings are CIK-mapped)
            ok, why = _story_supports_ticker(rt, s, ev, now)
            if not ok:
                ev.status, ev.reject_reason = "rejected", why
                audit(s, "story_rejected", {"event_id": ev.id, "ticker": ev.ticker, "reason": why})
                s.commit()
                out["rejected"] += 1
                continue
            if getattr(ev, "link_note", None):
                audit(s, "link_unverified_accepted", {"event_id": ev.id, "ticker": ev.ticker, "note": ev.link_note})
        res = analyze_event(s, ev, rt.llm, now, rt.settings.llm_price_in, rt.settings.llm_price_out)
        if res.transient:
            out["llm_transient"] = res.reason
            break                                    # rate-limited/unavailable: stop spending calls this cycle
        if ev.status == "prefiltered_out" or res.reason == "already analyzed":
            continue
        out["analysed"] += 1
        if not res.ok or res.analysis is None:
            continue
        a: EventAnalysisModel = res.analysis
        try:
            quote = rt.broker.get_quote(ev.ticker)
            adv = rt.broker.get_avg_dollar_volume(ev.ticker)
        except BrokerError:
            quote, adv = None, None
        mult = learning.source_multiplier(s, ev.source_id)
        sc = score_candidate(ev, a, quote, adv, mult, policy, now)
        analysis_row = s.scalars(select(EventAnalysis).where(EventAnalysis.event_id == ev.id)).first()
        opp = Opportunity(event_id=ev.id, analysis_id=analysis_row.id if analysis_row else None, session_date=sess, ticker=ev.ticker, components=sc.components,
                          score=sc.score, source_multiplier=mult, decision=sc.decision, reasons=list(sc.reasons))
        trust, obs = learning.source_trust(s, ev.source_id)
        if obs >= learning.MIN_OBS and trust < policy.min_source_trust:
            opp.decision = "NO_TRADE"
            opp.reasons = list(opp.reasons) + [f"source trust {trust:.2f} below the {policy.min_source_trust} floor after {obs} observations"]
            sc.decision = "NO_TRADE"
        s.add(opp)
        s.flush()
        if sc.decision != "BUY":
            out["rejected"] += 1
            continue
        content, text = build_entry_rationale(ev, a, sc.score, sc.components, policy, mult)
        cands.append((Candidate(ticker=ev.ticker, sector=ev.sector, event_id=ev.id, opportunity_id=opp.id, score=sc.score, rationale=content,
                                rationale_text=text, source_url=ev.canonical_url, source_reliability={ev.source_id: str(mult)},
                               conviction=Decimal(str(a.confidence)), trust=trust,
                               takeover_target=looks_like_takeover_target(a.event_category, f"{ev.headline}. {a.summary}", a.company_name)), opp))
    s.commit()
    out["candidates"] = len(cands)
    for c, opp in sorted(cands, key=lambda x: x[0].score, reverse=True):
        trade, why = rt.executor.try_enter(s, c, policy, version, now)
        if trade is None:
            opp.decision, opp.reasons = "NO_TRADE", list(opp.reasons) + why
            out["rejected"] += 1
        else:
            out["entered"] += 1
        s.commit()
    return out


def run_cycle(rt: Runtime, s: Session, now: datetime) -> dict:
    """Single idempotent decision cycle. Safe to call from a worker loop or a serverless tick."""
    res: dict[str, Any] = {"at": now.isoformat()}
    ensure_baseline(s, now, rt.settings.pilot_start, rt.settings.pilot_end)
    sync_operator_defaults(s, now)
    seed_sources(s)
    s.commit()
    try:
        policy, version = current_policy(s)
        policy_ok = True
    except Exception:
        policy, version, policy_ok = Policy(), 0, False       # exits still need the immutable limits; entries blocked
    block: list[str] = [] if policy_ok else ["policy unavailable"]
    try:
        rep = rt.executor.reconcile(s, policy, now)
        res["reconcile"] = {"ok": rep.ok, "issues": rep.issues[:5]}
        block += rep.entries_blocked
        for tid in rep.closed_trade_ids:
            t = s.get(Trade, tid)
            if t is not None:
                learning.update_on_close(s, t)
        s.commit()
    except BrokerError as ex:
        block.append(f"broker unavailable ({type(ex).__name__})")
        res["reconcile"] = {"ok": False, "error": type(ex).__name__}
    clk_ok = True
    try:
        bc = rt.broker.get_clock()
        skew = abs((bc.timestamp - now).total_seconds())
        if skew > 120:
            clk_ok = False
            block.append(f"clock skew {int(skew)}s vs broker")
    except BrokerError:
        clk_ok = False
        block.append("broker clock unavailable")
    # exits always run when the broker is reachable
    try:
        res["exits"] = rt.executor.manage_exits(s, policy, now, close_all=bool(control_state(s).get("close_all")))
        rt.executor.cancel_stale_entries(s, policy, now)
        s.commit()
    except BrokerError as ex:
        res["exits"] = {"error": type(ex).__name__}
    br = breaker_state(s)
    if br["consecutive_failures"] >= BREAKER_THRESHOLD:
        block.append(f"circuit breaker open ({br['consecutive_failures']} consecutive cycle failures)")
    if control_state(s).get("paused"):
        block.append("paused by an authenticated control email (send RESUME to continue)")
    ok_window, why = entry_window(policy, now)
    if not ok_window:
        res["entries"] = {"skipped": why}
    elif block:
        res["entries"] = {"blocked": block}
        audit(s, "entries_blocked", {"reasons": block})
    else:
        try:
            res["news"] = fetch_news(rt, s, policy, now)
            res["entries"] = evaluate_and_enter(rt, s, policy, version, now)
            _kv_set(s, "breaker", {"consecutive_failures": 0})
        except Exception as ex:
            s.rollback()
            br["consecutive_failures"] = br.get("consecutive_failures", 0) + 1
            br["last_error"] = type(ex).__name__
            _kv_set(s, "breaker", br)
            res["entries"] = {"error": type(ex).__name__}
            log.exception("entry cycle failed")
    last = s.scalars(select(Snapshot).order_by(Snapshot.taken_at.desc())).first()
    if clock.market_is_open(now) and (last is None or (now - last.taken_at) >= timedelta(minutes=5)):
        try:
            rt.executor.snapshot(s, now)
        except BrokerError:
            pass
    heartbeat(s, "cycle", now, {"policy_version": version, "blocked": block})
    s.commit()
    return res


def poll_mail(rt: Runtime, s: Session, now: datetime) -> dict:
    if rt.mail_in is None:
        heartbeat(s, "mail_in", now, {"configured": False})
        s.commit()
        return {"configured": False}
    n = {"processed": 0, "applied": 0}
    try:
        for m in rt.mail_in.fetch_new():
            row = process_inbound(s, m.raw, rt.settings, rt.mail_out, now)
            s.commit()
            rt.mail_in.mark_processed(m.uid)
            n["processed"] += 1
            n["applied"] += row.status == "applied"
        heartbeat(s, "mail_in", now, {"configured": True, **n})
    except Exception as ex:
        s.rollback()
        heartbeat(s, "mail_in", now, {"configured": True, "error": type(ex).__name__})
        n["error"] = type(ex).__name__
    s.commit()
    return n


def end_of_day(rt: Runtime, s: Session, now: datetime) -> dict:
    policy, _ = current_policy(s)
    rep = rt.executor.reconcile(s, policy, now)
    for tid in rep.closed_trade_ids:
        t = s.get(Trade, tid)
        if t:
            learning.update_on_close(s, t)
    rt.executor.snapshot(s, now)
    heartbeat(s, "eod", now, {"reconcile_ok": rep.ok})
    s.commit()
    return {"reconcile_ok": rep.ok}
