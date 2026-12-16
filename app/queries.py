"""Read models for dashboards and reports. No fabricated numbers: missing/unknown stays None/'unknown'."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import clock
from .config import INITIAL_CAPITAL
from .models import (CostEvent, Email, EventAnalysis, FamilyAllocation, Family, Fill, Heartbeat, LearningHistory, NewsEvent, NewsSource,
                     Opportunity, PolicyVersion, RiskIncident, Snapshot, SourceStat, Trade, TradeRationale)

D = Decimal
ZERO = D(0)


def _s(x):
    return None if x is None else str(x)


def latest_snapshot(s: Session) -> Snapshot | None:
    return s.scalars(select(Snapshot).order_by(Snapshot.taken_at.desc())).first()


def portfolio(s: Session, now: datetime) -> dict:
    snap = latest_snapshot(s)
    if snap is None:
        return {"available": False, "reason": "no broker snapshot yet", "initial_capital": str(INITIAL_CAPITAL)}
    pnl = snap.equity - INITIAL_CAPITAL
    first_today = s.scalars(select(Snapshot).where(Snapshot.session_date == snap.session_date).order_by(Snapshot.taken_at)).first()
    prev = s.scalars(select(Snapshot).where(Snapshot.session_date < (snap.session_date or "")).order_by(Snapshot.taken_at.desc())).first()
    day_base = prev.equity if prev else INITIAL_CAPITAL
    return {"available": True, "as_of": snap.taken_at.isoformat(), "age_seconds": int((now - snap.taken_at).total_seconds()),
            "source": snap.source, "initial_capital": str(INITIAL_CAPITAL), "equity": str(snap.equity), "cash": str(snap.cash),
            "long_market_value": str(snap.long_market_value), "pnl": str(pnl), "pnl_pct": str((pnl / INITIAL_CAPITAL * 100).quantize(D("0.01"))),
            "day_pnl": str(snap.equity - day_base),
            "exposure_pct": str((snap.long_market_value / snap.equity * 100).quantize(D("0.01"))) if snap.equity else None,
            "positions": snap.positions, "_first_today": bool(first_today)}


def _rationale(s: Session, trade_id: str, kind="entry") -> TradeRationale | None:
    return s.scalars(select(TradeRationale).where(TradeRationale.trade_id == trade_id, TradeRationale.kind == kind).order_by(TradeRationale.created_at)).first()


def trade_row(s: Session, t: Trade, full: bool = True) -> dict:
    r = _rationale(s, t.id, "entry")
    x = _rationale(s, t.id, "exit")
    ev = s.get(NewsEvent, t.event_id) if t.event_id else None
    row = {"id": t.id, "ticker": t.ticker, "state": t.state, "quarantined": t.quarantined, "entry_session": t.entry_session,
           "exit_deadline_session": t.exit_deadline_session, "entry_qty": _s(t.entry_qty), "entry_avg_price": _s(t.entry_avg_price),
           "entry_at": t.entry_at.isoformat() if t.entry_at else None, "exit_qty": _s(t.exit_qty), "exit_avg_price": _s(t.exit_avg_price),
           "exit_at": t.exit_at.isoformat() if t.exit_at else None, "exit_reason": t.exit_reason, "net_pnl": _s(t.net_pnl),
           "return_pct": _s(t.return_pct), "fees": _s(t.fees), "policy_version": t.policy_version}
    if full:
        row.update({"entry_rationale": r.text if r else None, "entry_rationale_detail": r.content if r else None,
                    "exit_rationale": x.text if x else None, "source_url": (r.source_url if r else None) or (ev.canonical_url if ev else None),
                    "news_headline": ev.headline if ev else None, "source_reliability": r.source_reliability if r else None,
                    "outcome": t.outcome})
    return row


def trades(s: Session, limit: int = 200, full: bool = True) -> list[dict]:
    rows = s.scalars(select(Trade).where(Trade.state.notin_(("rejected",))).order_by(Trade.created_at.desc()).limit(limit)).all()
    return [trade_row(s, t, full) for t in rows]


def round_trips(s: Session) -> dict:
    closed = s.scalars(select(Trade).where(Trade.state == "closed", Trade.quarantined == False)).all()   # noqa: E712
    wins = sum(1 for t in closed if (t.return_pct or 0) > 0)
    losses = sum(1 for t in closed if (t.return_pct or 0) < 0)
    return {"completed": len(closed), "target": 20, "wins": wins, "losses": losses, "flat": len(closed) - wins - losses,
            "note": "20 is an aspiration; the system never forces trades to reach it."}


def decisions(s: Session, limit: int = 200) -> list[dict]:
    out = []
    for o in s.scalars(select(Opportunity).order_by(Opportunity.created_at.desc()).limit(limit)):
        ev = s.get(NewsEvent, o.event_id)
        out.append({"at": o.created_at.isoformat(), "session": o.session_date, "ticker": o.ticker, "decision": o.decision, "score": _s(o.score),
                    "reasons": o.reasons, "headline": ev.headline if ev else None, "source_url": ev.canonical_url if ev else None})
    return out


def rejected_news_summary(s: Session, since: datetime) -> list[dict]:
    rows = s.execute(select(NewsEvent.reject_reason, func.count()).where(NewsEvent.fetched_at >= since, NewsEvent.reject_reason.is_not(None))
                     .group_by(NewsEvent.reject_reason).order_by(func.count().desc()).limit(8)).all()
    return [{"reason": r, "count": c} for r, c in rows]


def sources(s: Session) -> list[dict]:
    out = []
    for src in s.scalars(select(NewsSource)):
        st = s.get(SourceStat, src.id)
        out.append({"id": src.id, "name": src.name, "category": src.category, "prior_reliability": _s(src.base_reliability), "status": src.status,
                    "last_success_at": src.last_success_at.isoformat() if src.last_success_at else None, "last_error": src.last_error,
                    "learned": {"multiplier": _s(st.multiplier), "observations": _s(st.observations), "trades": st.trades_attributed,
                                "wins": st.wins, "losses": st.losses, "inconclusive": st.inconclusive} if st else None})
    return out


def learning_history(s: Session, limit: int = 100) -> list[dict]:
    return [{"at": h.created_at.isoformat(), "source": h.source_id, "trade_id": h.trade_id, "attribution": _s(h.attribution),
             "before": h.before, "after": h.after, "reason": h.reason} for h in s.scalars(select(LearningHistory).order_by(LearningHistory.created_at.desc()).limit(limit))]


def costs(s: Session) -> dict:
    rows = s.scalars(select(CostEvent).order_by(CostEvent.day)).all()
    by: dict[tuple[str, str], dict] = {}
    for c in rows:
        d = by.setdefault((c.day, c.provider), {"day": c.day, "provider": c.provider, "amount_usd": ZERO, "unknown_items": 0, "bases": set(), "units": ZERO})
        if c.amount_usd is None:
            d["unknown_items"] += 1
        else:
            d["amount_usd"] += c.amount_usd
        d["units"] += c.units or ZERO
        d["bases"].add(c.basis)
    lines = [{"day": v["day"], "provider": v["provider"], "known_usd": str(v["amount_usd"]), "unknown_items": v["unknown_items"],
              "units": str(v["units"]), "basis": sorted(v["bases"])} for v in by.values()]
    known = sum((v["amount_usd"] for v in by.values()), ZERO)
    unknown_n = sum(v["unknown_items"] for v in by.values())
    return {"lines": lines, "known_total_usd": str(known), "unknown_items": unknown_n,
            "note": "Totals include only costs with a known or estimated USD amount. 'unknown' means no price was configured, NOT zero. Hosting/email are unknown unless configured."}


def health(s: Session, now: datetime) -> dict:
    hb = {h.component: {"at": h.at.isoformat(), "age_seconds": int((now - h.at).total_seconds()), "detail": h.detail} for h in s.scalars(select(Heartbeat))}
    inc = s.scalars(select(RiskIncident).where(RiskIncident.resolved_at.is_(None)).order_by(RiskIncident.started_at.desc())).all()
    snap = latest_snapshot(s)
    return {"heartbeats": hb, "open_incidents": [{"id": i.id, "kind": i.kind, "severity": i.severity, "detail": i.detail, "since": i.started_at.isoformat()} for i in inc],
            "last_snapshot_age_seconds": int((now - snap.taken_at).total_seconds()) if snap else None,
            "sources": [{"id": x["id"], "status": x["status"], "last_success_at": x["last_success_at"]} for x in sources(s)]}


def policy_history(s: Session) -> list[dict]:
    return [{"version": p.version, "source": p.source, "effective_at": p.effective_at.isoformat(), "sender": p.sender, "diff": p.diff, "status": p.status,
             "email_id": p.email_id} for p in s.scalars(select(PolicyVersion).order_by(PolicyVersion.version.desc()))]


def emails(s: Session, limit: int = 100) -> list[dict]:
    return [{"id": e.id, "direction": e.direction, "at": e.created_at.isoformat(), "kind": e.kind, "subject": e.subject, "to": e.to_addr, "from": e.from_addr,
             "status": e.status, "auth": e.auth_result, "outcome": e.outcome, "provider_receipt": e.provider_receipt, "attempts": e.attempts,
             "receipt_meaning": "accepted by the mail provider; delivery to the inbox is not confirmed" if e.direction == "out" and e.status == "accepted" else None}
            for e in s.scalars(select(Email).order_by(Email.created_at.desc()).limit(limit))]


# ------------------------------------------------------------------ families
def family_share(s: Session, family_id: str) -> dict | None:
    fam = s.get(Family, family_id)
    alloc = s.scalars(select(FamilyAllocation).where(FamilyAllocation.family_id == family_id).order_by(FamilyAllocation.effective_from.desc())).first()
    if fam is None or alloc is None:
        return None
    return {"family": fam.name, "share_pct": alloc.share_pct, "illustrative": alloc.illustrative, "note": alloc.note}


def family_view(s: Session, family_id: str, now: datetime) -> dict:
    """Server-side filtered: only this family's proportional share. Other families' data never enters the response."""
    share = family_share(s, family_id)
    p = portfolio(s, now)
    if share is None:
        return {"available": False, "reason": "no allocation configured for this family"}
    if not p["available"]:
        return {"available": False, "reason": p["reason"], "family": share["family"]}
    f = share["share_pct"] / D(100)
    cap = INITIAL_CAPITAL * f

    def scale(x):
        return str((D(x) * f).quantize(D("0.01")))
    return {"available": True, "family": share["family"], "share_pct": str(share["share_pct"]), "allocation_is_illustrative": share["illustrative"],
            "allocation_note": share["note"] or ("ILLUSTRATIVE split for display only; not an agreed allocation." if share["illustrative"] else None),
            "initial_capital": str(cap.quantize(D("0.01"))), "equity": scale(p["equity"]), "cash": scale(p["cash"]), "pnl": scale(p["pnl"]),
            "pnl_pct": p["pnl_pct"], "day_pnl": scale(p["day_pnl"]), "as_of": p["as_of"], "age_seconds": p["age_seconds"],
            "positions": [{"symbol": x["symbol"], "qty": str((D(x["qty"]) * f).quantize(D("0.0001"))), "market_value": scale(x["mv"])} for x in p["positions"]],
            "trades": [{k: tr[k] for k in ("ticker", "state", "entry_session", "exit_deadline_session", "entry_avg_price", "exit_avg_price", "return_pct", "exit_reason",
                                           "entry_rationale", "source_url", "news_headline")}
                       | {"net_pnl_share": scale(tr["net_pnl"]) if tr["net_pnl"] is not None else None} for tr in trades(s, 100)],
            "no_internal_costs_or_other_families": True}


def plain_summary(s: Session, now: datetime) -> dict:
    p = portfolio(s, now)
    rt = round_trips(s)
    open_n = s.scalar(select(func.count()).select_from(Trade).where(Trade.state.in_(("open", "exit_pending"))))
    last = s.scalars(select(Trade).where(Trade.state == "closed").order_by(Trade.exit_at.desc())).first()
    sentences = []
    if p["available"]:
        word = "up" if D(p["pnl"]) > 0 else "down" if D(p["pnl"]) < 0 else "flat"
        sentences.append(f"The pretend $100,000 account is worth ${D(p['equity']):,.2f} ({word} ${abs(D(p['pnl'])):,.2f}, {p['pnl_pct']}%). No real money is involved.")
    else:
        sentences.append("No account reading has been recorded yet, so there is no value to report.")
    sentences.append(f"{rt['completed']} trade(s) completed so far (wins {rt['wins']}, losses {rt['losses']}). The aim is 20, but the system never forces trades to hit a number.")
    sentences.append(f"{open_n} position(s) are open right now; each is sold within 2 trading days and never held over a weekend.")
    if last:
        sentences.append(f"Most recent completed trade: {last.ticker}, {last.return_pct:.2f}% ({last.exit_reason}).")
    inc = s.scalars(select(RiskIncident).where(RiskIncident.resolved_at.is_(None))).all()
    sentences.append("Safety checks: " + ("no open problems." if not inc else f"{len(inc)} open problem(s) need attention: " + "; ".join(i.kind for i in inc)))
    return {"sentences": sentences, "as_of": p.get("as_of"), "stale": p.get("age_seconds") is None or (p.get("age_seconds") or 0) > 3600}


# ------------------------------------------------------------------ /status and /verify
def status_report(s: Session, now: datetime, control: dict | None = None) -> dict:
    """Operational facts only, straight from the database: when each job last/next ran, failures, data age, source health, pause state,
    and orders whose broker state we have not confirmed recently. Nothing is inferred or invented."""
    from .models import Job, Order

    def iso(x):
        return x.isoformat() if x else None

    jobs = []
    for name in sorted({j for (j,) in s.execute(select(Job.name).distinct())}):
        last = s.scalars(select(Job).where(Job.name == name, Job.status.in_(("done", "failed"))).order_by(Job.finished_at.desc())).first()
        nxt = s.scalars(select(Job).where(Job.name == name, Job.status.in_(("pending", "running"))).order_by(Job.due_at)).first()
        fails = s.scalar(select(func.count()).select_from(Job).where(Job.name == name, Job.status == "failed")) or 0
        jobs.append({"name": name, "last_run": iso(last.finished_at) if last else None, "last_status": last.status if last else None,
                     "last_error": last.last_error if last else None, "next_due": iso(nxt.due_at) if nxt else None, "failed_total": fails})
    hb = {h.component: {"at": iso(h.at), "age_seconds": int((now - h.at).total_seconds())} for h in s.scalars(select(Heartbeat))}
    snap = latest_snapshot(s)
    srcs = [{"id": x["id"], "name": x["name"], "status": x["status"], "last_success_at": x["last_success_at"], "last_error": x["last_error"]} for x in sources(s)]
    unconfirmed = [{"client_order_id": o.client_order_id, "ticker": o.ticker, "side": o.side, "status": o.status,
                    "last_synced_at": iso(o.last_synced_at)} for o in s.scalars(select(Order).where(Order.status.in_(("pending_submit", "unknown"))))
                   if (now - (o.last_synced_at or o.created_at)).total_seconds() > 600]
    incidents = s.scalars(select(RiskIncident).where(RiskIncident.resolved_at.is_(None))).all()
    c = control or {}
    return {"now": now.isoformat(), "jobs": jobs, "heartbeats": hb, "account_data_age_seconds": int((now - snap.taken_at).total_seconds()) if snap else None,
            "sources": srcs, "open_incidents": [{"kind": i.kind, "severity": i.severity, "since": iso(i.started_at)} for i in incidents],
            "orders_not_confirmed_by_broker": unconfirmed,
            "control": {"paused": bool(c.get("paused")), "close_all": bool(c.get("close_all")), "since": c.get("since"), "command": c.get("command")}}


def verify_report(s: Session, commit: str | None, limit: int = 40) -> dict:
    """What a reviewer needs to compare this site with Alpaca by hand. `client_order_id` is the key to look up in the Alpaca paper dashboard."""
    from .models import Order
    rows = s.scalars(select(Order).order_by(Order.created_at.desc()).limit(limit)).all()
    return {"running_commit": commit or "unknown (not deployed through Vercel)",
            "orders": [{"client_order_id": o.client_order_id, "broker_order_id": o.broker_order_id, "ticker": o.ticker, "side": o.side, "qty": _s(o.qty),
                        "filled_qty": _s(o.filled_qty), "avg_fill_price": _s(o.filled_avg_price), "status": o.status, "submitted_at": o.submitted_at.isoformat() if o.submitted_at else None}
                       for o in rows],
            "steps": ["Open the Alpaca paper trading dashboard (the account whose keys were submitted to the faculty) and go to Orders.",
                      "Pick any order below and search for its broker order id; the client order id is shown on the Alpaca order detail page.",
                      "Compare ticker, side, quantity, average fill price and status. They should match. Differences mean this site is stale or wrong: report them.",
                      "Compare the Positions page in Alpaca with the open positions on the Trades page here (ticker and quantity).",
                      "Compare Alpaca's account equity and cash with the Overview figures; they can differ by up to one refresh interval.",
                      "Every trade's news link and written reason is on the Trades page; open the link yourself to confirm the event is real and public."]}


# ------------------------------------------------------------------ landing / trade detail / rules / inbox (readable by every view)
def benchmark_series(s: Session, snaps: list) -> dict | None:
    """SPY (S&P 500 fund) rebased to the portfolio's value at the first snapshot that has a SPY price, so both lines start together.
    Returns None unless there are at least two real SPY prices; nothing is interpolated or invented."""
    from .models import BenchmarkPoint
    pts = {b.taken_at: b for b in s.scalars(select(BenchmarkPoint).where(BenchmarkPoint.symbol == "SPY").order_by(BenchmarkPoint.taken_at))}
    rows = [(sn, pts[sn.taken_at]) for sn in snaps if sn.taken_at in pts][-600:]
    if len(rows) < 2:
        return None
    base_eq, base_px = rows[0][0].equity, rows[0][1].price
    if not base_eq or not base_px:
        return None
    series = [{"t": sn.taken_at.isoformat(), "value": str((base_eq * b.price / base_px).quantize(D("0.01")))} for sn, b in rows]
    last_sn, last_b = rows[-1]
    return {"symbol": "SPY", "label": "S&P 500 (SPY fund)", "from": rows[0][0].taken_at.isoformat(), "series": series,
            "spy_return_pct": str(((last_b.price / base_px - 1) * 100).quantize(D("0.01"))),
            "portfolio_return_pct": str(((last_sn.equity / base_eq - 1) * 100).quantize(D("0.01"))),
            "note": "SPY is the price of an S&P 500 index fund, read from Alpaca market data. The line is scaled to start at the same value as the portfolio."}


def landing(s: Session, now: datetime, pilot_start, pilot_end, policy_version: int | None, control: dict | None = None, policy=None) -> dict:
    """Everything the overview page shows. Missing data stays None; nothing is invented (the SPY comparison appears only where a real SPY price was recorded)."""
    from .models import Order
    p = portfolio(s, now)
    p.pop("_first_today", None)
    rt = round_trips(s)
    closed = s.scalars(select(Trade).where(Trade.state == "closed", Trade.quarantined == False)).all()    # noqa: E712
    holds = [(t.exit_at - t.entry_at).total_seconds() / 86400 for t in closed if t.entry_at and t.exit_at]
    open_n = s.scalar(select(func.count()).select_from(Trade).where(Trade.state.in_(("open", "exit_pending", "partially_filled")))) or 0
    largest = None
    if p.get("available") and p.get("positions"):
        eq = D(p["equity"])
        mvs = [D(str(x.get("mv", 0))) for x in p["positions"]]
        largest = str((max(mvs) / eq * 100).quantize(D("0.1"))) if mvs and eq else None
    incidents = s.scalars(select(RiskIncident).where(RiskIncident.resolved_at.is_(None))).all()
    snaps = s.scalars(select(Snapshot).order_by(Snapshot.taken_at)).all()
    bench = benchmark_series(s, snaps)
    sessions = clock.pilot_sessions(pilot_start, pilot_end)
    today = clock.current_session_date(now)
    c = control or {}
    return {"portfolio": p, "round_trips": rt, "open_positions": open_n,
            "win_rate_pct": str((D(rt["wins"]) / D(rt["completed"]) * 100).quantize(D("1"))) if rt["completed"] else None,
            "avg_hold_days": str(D(sum(holds) / len(holds)).quantize(D("0.1"))) if holds else None,
            "cash_pct": str((D(p["cash"]) / D(p["equity"]) * 100).quantize(D("0.1"))) if p.get("available") and D(p["equity"]) else None,
            "largest_position_pct": largest, "open_incidents": [{"kind": i.kind, "severity": i.severity} for i in incidents],
            "series": [{"t": x.taken_at.isoformat(), "equity": str(x.equity)} for x in snaps[-600:]], "series_source": snaps[-1].source if snaps else None, "benchmark": bench,
            "flow": flow_counts(s, now), "cash_floor_pct": str(getattr(policy, "cash_reserve_pct", "15")),
            "next": next_steps(now, pilot_start, pilot_end, getattr(policy, "entry_delay_minutes_after_open", 10), getattr(policy, "entry_cutoff_minutes_before_close", 45)),
            "pilot": {"start": str(pilot_start), "end": str(pilot_end), "sessions": [d.isoformat() for d in sessions], "today": today.isoformat() if today else None,
                      "day_no": (sessions.index(today) + 1) if today in sessions else None, "days_total": len(sessions), "market_open": clock.market_is_open(now),
                      "now": clock.fmt_both(now)},
            "policy_version": policy_version, "control": {"paused": bool(c.get("paused")), "close_all": bool(c.get("close_all"))}}


def trade_detail(s: Session, trade_id: str) -> dict | None:
    from .models import Order, Fill
    t = s.get(Trade, trade_id)
    if t is None or t.state == "rejected":
        return None
    row = trade_row(s, t, full=True)
    ev = s.get(NewsEvent, t.event_id) if t.event_id else None
    opp = s.get(Opportunity, t.opportunity_id) if t.opportunity_id else None
    src = s.get(NewsSource, ev.source_id) if ev else None
    orders = s.scalars(select(Order).where(Order.trade_id == t.id).order_by(Order.created_at)).all()
    row["news"] = ({"headline": ev.headline, "url": ev.canonical_url, "source": src.name if src else ev.source_id, "publisher": ev.publisher, "kind": ev.kind,
                    "published_at": ev.published_at.isoformat() if ev.published_at else None, "read_at": ev.first_seen_at.isoformat() if ev.first_seen_at else None,
                    "saved_text": ev.excerpt} if ev else None)
    row["opportunity"] = ({"score": _s(opp.score), "decision": opp.decision, "components": opp.components, "source_multiplier": _s(opp.source_multiplier),
                           "reasons": opp.reasons} if opp else None)
    row["orders"] = [{"client_order_id": o.client_order_id, "broker_order_id": o.broker_order_id, "side": o.side, "type": o.order_type, "qty": _s(o.qty),
                      "limit_price": _s(o.limit_price), "status": o.status, "filled_qty": _s(o.filled_qty), "avg_fill_price": _s(o.filled_avg_price),
                      "purpose": o.purpose, "submitted_at": o.submitted_at.isoformat() if o.submitted_at else None} for o in orders]
    return row


RULE_LABELS = [  # (field, label, suffix) shown on the Rules page; values come from the stored policy version, never typed here
    ("max_position_pct", "Largest single stock", "% of portfolio"), ("trim_above_pct", "A stock that grows past this is trimmed back", "% of portfolio"),
    ("target_position_pct", "Largest new position", "% of portfolio"), ("max_open_positions", "Most positions at once", ""),
    ("max_new_positions_per_day", "Most new positions in a day", ""),
    ("max_total_exposure_pct", "Most money invested at once", "%"), ("cash_reserve_pct", "Cash kept back", "% minimum"),
    ("max_holding_sessions", "Longest hold", "trading days (entry day counts as day 1)"), ("no_weekend_hold", "Never held over a weekend or holiday gap", ""),
    ("stop_loss_pct", "Sell to stop a loss at", "% below the buy"), ("take_profit_pct", "Sell for a gain at", "% above the buy"),
    ("daily_loss_halt_pct", "Stop new buys after a daily loss of", "%"), ("drawdown_halt_pct", "Stop new buys after a drawdown of", "%"),
    ("min_price", "Lowest share price", "USD"), ("exclude_takeover_targets", "Skip companies that are being taken over", ""),
    ("entry_delay_minutes_after_open", "No buying in the first", "minutes after the open"),
    ("min_score", "Smallest score that may be bought", ""), ("min_source_trust", "Smallest source trust that may be used", ""),
    ("news_max_age_premarket_hours", "Oldest news before the open", "hours"), ("news_max_age_intraday_hours", "Oldest news during the session", "hours"),
    ("max_spread_bps", "Widest bid-ask spread", "basis points"), ("min_avg_dollar_volume", "Smallest average daily trading value", "USD"),
]


def rules(s: Session) -> dict:
    from .policy_store import current_policy
    try:
        pol, ver = current_policy(s)
    except LookupError:
        return {"version": None, "current": [], "history": policy_history(s)}
    vals = pol.model_dump(mode="json")
    return {"version": ver, "current": [{"label": lab, "value": vals.get(f), "unit": unit} for f, lab, unit in RULE_LABELS], "history": policy_history(s),
            "hard_limits": ["No stock above 10% of the portfolio (cannot be changed by email).", "Everything sold within 3 trading days (cannot be changed by email).",
                            "Cash is never used up (at least 1% always kept; cannot be changed by email).", "Paper trading only: the system refuses any live-money endpoint."]}


def inbox_public(s: Session, limit: int = 60) -> list[dict]:
    """What the open dashboard may show about email: reports we sent, and what happened to authenticated policy emails.
    Never addresses of other people, message bodies, or anything from unknown senders."""
    out = []
    for e in s.scalars(select(Email).order_by(Email.created_at.desc()).limit(400)):
        if e.direction == "out" and e.kind in ("report", "ack"):
            out.append({"at": e.created_at.isoformat(), "direction": "sent", "kind": e.kind, "subject": e.subject, "status": e.status,
                        "note": "accepted by the mail provider; inbox delivery is not confirmed" if e.status == "accepted" else None})
        elif e.direction == "in" and e.kind == "policy":
            out.append({"at": e.created_at.isoformat(), "direction": "received", "kind": "policy", "subject": e.subject, "status": e.status,
                        "note": (e.outcome or {}).get("reason") if isinstance(e.outcome, dict) else None, "auth": e.auth_result})
        if len(out) >= limit:
            break
    return out



# ------------------------------------------------------------------ news board, today's flow, countdown, stored rule checks
def news_board(s: Session, limit: int = 120) -> dict:
    """What the system has read, how it rated each story and what it did about it. Newest first; every item keeps its original link."""
    evs = s.scalars(select(NewsEvent).order_by(NewsEvent.first_seen_at.desc()).limit(limit)).all()
    ids = [e.id for e in evs]
    opps = {o.event_id: o for o in s.scalars(select(Opportunity).where(Opportunity.event_id.in_(ids)).order_by(Opportunity.created_at))} if ids else {}
    trades = {t.event_id: t for t in s.scalars(select(Trade).where(Trade.event_id.in_(ids), Trade.state != "rejected"))} if ids else {}
    names = {x.id: x.name for x in s.scalars(select(NewsSource))}
    cards = []
    for e in evs:
        o, t = opps.get(e.id), trades.get(e.id)
        if t is not None:
            outcome, why = "traded", [f"Position {t.ticker}: {t.state}"]
        elif o is not None:
            outcome, why = ("stopped" if o.decision == "BUY" else "skipped"), list(o.reasons or [])[:3]
        elif e.status == "rejected":
            outcome, why = "refused", [e.reject_reason or "refused by a source check"]
        elif e.status == "prefiltered_out":
            outcome, why = "skipped", ["Not material enough to send to the analyst."]
        elif e.status == "duplicate":
            outcome, why = "duplicate", ["Same story as another item."]
        else:
            outcome, why = "waiting", []
        cards.append({"id": e.id, "headline": e.headline, "url": e.canonical_url, "source": names.get(e.source_id, e.source_id), "kind": e.kind, "ticker": e.ticker,
                      "published_at": e.published_at.isoformat() if e.published_at else None, "read_at": e.first_seen_at.isoformat() if e.first_seen_at else None,
                      "outcome": outcome, "why": why, "score": _s(o.score) if o else None, "trade_id": t.id if t else None})
    counts: dict[str, int] = {}
    for c in cards:
        counts[c["outcome"]] = counts.get(c["outcome"], 0) + 1
    return {"cards": cards, "counts": counts}


def flow_counts(s: Session, now: datetime) -> dict:
    """Counts since midnight New York time, from the database; nothing estimated."""
    from .models import EventAnalysis, Order, AuditEvent
    ny = clock.to_ny(now)
    since = ny.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(clock.UTC)
    one = lambda q: s.scalar(q) or 0      # noqa: E731
    read = one(select(func.count()).select_from(NewsEvent).where(NewsEvent.first_seen_at >= since))
    analysed = one(select(func.count()).select_from(EventAnalysis).where(EventAnalysis.created_at >= since))
    scored = one(select(func.count()).select_from(Opportunity).where(Opportunity.created_at >= since))
    gates = [a.detail for a in s.scalars(select(AuditEvent).where(AuditEvent.kind == "gate_checked", AuditEvent.at >= since))]
    orders = one(select(func.count()).select_from(Order).where(Order.created_at >= since, Order.side == "buy", Order.status != "rejected"))
    return {"since": since.isoformat(), "read": read, "analysed": analysed, "scored": scored, "checked": len(gates),
            "passed": sum(1 for g in gates if g.get("passed")), "orders": orders}


def next_steps(now: datetime, pilot_start, pilot_end, entry_delay_min: int = 10, entry_cutoff_min: int = 45) -> dict | None:
    """The coming steps of the current or next pilot trading day, so the page can count down to them."""
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    for d in clock.pilot_sessions(pilot_start, pilot_end):
        o, c = clock.session_open_close(d)
        report = datetime(d.year, d.month, d.day, 8, 45, tzinfo=ZoneInfo("America/New_York")).astimezone(clock.UTC)
        eod = c + timedelta(minutes=5)
        if now <= eod:
            steps = [("Morning report to Karthik", report), ("Market opens", o), ("New buys allowed", o + timedelta(minutes=entry_delay_min)),
                     ("Last new buys", c - timedelta(minutes=entry_cutoff_min)), ("Market closes", c), ("End-of-day report", eod)]
            return {"session": d.isoformat(), "now": now.isoformat(), "steps": [{"label": l, "at": a.isoformat()} for l, a in steps]}
    return None


def gate_log(s: Session, limit: int = 12) -> list[dict]:
    """Recent rule-check results exactly as stored at decision time (passed or not)."""
    from .models import AuditEvent
    out = []
    for a in s.scalars(select(AuditEvent).where(AuditEvent.kind == "gate_checked").order_by(AuditEvent.at.desc()).limit(limit)):
        d = a.detail or {}
        out.append({"at": a.at.isoformat(), "ticker": d.get("ticker"), "passed": bool(d.get("passed")), "reasons": d.get("reasons", []),
                    "checks": d.get("checks", []), "policy_version": d.get("policy_version")})
    return out
