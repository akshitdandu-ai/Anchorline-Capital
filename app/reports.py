"""Daily pre-open report + final report. Built ONLY from persisted records. Plans are labelled as plans."""
from __future__ import annotations

import html as _html
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import clock, queries
from .config import Settings
from .mail.base import OutboundMail
from .mail.outbound import send_once
from .models import Email, Fill, NewsEvent, Opportunity, PolicyVersion, Trade
from .policy_store import current_policy

D = Decimal


def window_start(s: Session, pilot_start: date) -> datetime:
    last = s.scalars(select(Email).where(Email.direction == "out", Email.kind == "report", Email.status == "accepted").order_by(Email.created_at.desc())).first()
    if last:
        return last.created_at
    return datetime.combine(pilot_start, datetime.min.time(), tzinfo=clock.UTC)


def gather(s: Session, session_date: date, now: datetime, kind: str = "preopen", scheduled_for: datetime | None = None) -> dict:
    pol, ver = current_policy(s)
    since = window_start(s, pol.pilot_start)
    fills = s.scalars(select(Fill).where(Fill.filled_at >= since).order_by(Fill.filled_at)).all()
    tmap = {t.id: t for t in s.scalars(select(Trade).where(Trade.id.in_({f.trade_id for f in fills})))} if fills else {}
    buys = [{"ticker": tmap[f.trade_id].ticker, "qty": str(f.qty), "price": str(f.price), "at": clock.fmt_both(f.filled_at), "trade_id": f.trade_id,
             "rationale": queries._rationale(s, f.trade_id).text if queries._rationale(s, f.trade_id) else None,
             "source_url": queries.trade_row(s, tmap[f.trade_id])["source_url"]} for f in fills if f.side == "buy"]
    sells = [{"ticker": tmap[f.trade_id].ticker, "qty": str(f.qty), "price": str(f.price), "at": clock.fmt_both(f.filled_at), "trade_id": f.trade_id,
              "reason": tmap[f.trade_id].exit_reason} for f in fills if f.side == "sell"]
    closed = [queries.trade_row(s, t, full=False) for t in s.scalars(select(Trade).where(Trade.state == "closed", Trade.exit_at >= since).order_by(Trade.exit_at))]
    open_trades = [queries.trade_row(s, t, full=False) for t in s.scalars(select(Trade).where(Trade.state.in_(("open", "exit_pending", "partially_filled", "submitted", "acknowledged"))))]
    opps = s.scalars(select(Opportunity).where(Opportunity.created_at >= since).order_by(Opportunity.score.desc())).all()
    no_trade = [{"ticker": o.ticker, "score": str(o.score), "reasons": o.reasons} for o in opps if o.decision != "BUY"][:15]
    due_today = [t for t in open_trades if t["exit_deadline_session"] == session_date.isoformat()]
    policy_changes = [{"version": p.version, "at": p.effective_at.isoformat(), "diff": p.diff, "source": p.source} for p in
                      s.scalars(select(PolicyVersion).where(PolicyVersion.effective_at >= since, PolicyVersion.version > 1).order_by(PolicyVersion.version))]
    # honest gaps: pilot sessions that already ended with no broker snapshot => system not running then; never backfilled
    gaps = []
    for d in clock.pilot_sessions(pol.pilot_start, pol.pilot_end):
        if d < session_date and not s.scalars(select(queries.Snapshot.id).where(queries.Snapshot.session_date == d.isoformat())).first():
            gaps.append(d.isoformat())
    day_no = (clock.pilot_sessions(pol.pilot_start, pol.pilot_end).index(session_date) + 1) if session_date in clock.pilot_sessions(pol.pilot_start, pol.pilot_end) else None
    late = None
    if scheduled_for is not None and (now - scheduled_for) > timedelta(minutes=10):
        late = f"LATE: scheduled for {clock.fmt_both(scheduled_for)}, actually generated {clock.fmt_both(now)}"
    return {"late_note": late, "kind": kind, "session_date": session_date.isoformat(), "pilot_day": day_no, "pilot_days_total": len(clock.pilot_sessions(pol.pilot_start, pol.pilot_end)), "generated_at": clock.fmt_both(now), "policy_version": ver,
            "window_since": clock.fmt_both(since), "portfolio": queries.portfolio(s, now), "round_trips": queries.round_trips(s), "buys": buys, "sells": sells,
            "closed": closed, "open": open_trades, "due_today": due_today, "no_trade": no_trade, "rejected_news": queries.rejected_news_summary(s, since),
            "policy_changes": policy_changes, "sources": queries.sources(s), "costs": queries.costs(s), "health": queries.health(s, now),
            "gap_sessions_without_system_activity": gaps, "policy": {"max_position_pct": str(pol.max_position_pct), "target_position_pct": str(pol.target_position_pct),
                                                                    "stop_loss_pct": str(pol.stop_loss_pct), "take_profit_pct": str(pol.take_profit_pct),
                                                                    "max_holding_sessions": pol.max_holding_sessions, "min_score": str(pol.min_score)}}


def render_text(g: dict) -> tuple[str, str]:
    title = "FINAL" if g["kind"] == "final" else "Pre-open"
    subject = f"Anchorline Capital {title} report — {g['session_date']} (paper trading, not real money)"
    L: list[str] = []
    a = L.append
    a(f"Anchorline Capital — {title} report for session {g['session_date']}" + (f" (pilot day {g['pilot_day']} of {g['pilot_days_total']})" if g["pilot_day"] else ""))
    a(f"Generated {g['generated_at']}. PAPER trading with pretend USD 100,000; no real funds. Policy version in force: {g['policy_version']}. Covers activity since {g['window_since']}.")
    if g["gap_sessions_without_system_activity"]:
        a("")
        a("DISCLOSURE: no system activity/broker snapshot was recorded for session(s) " + ", ".join(g["gap_sessions_without_system_activity"]) +
          ". Those sessions were missed; they are NOT backfilled and nothing in this report implies trades happened then.")
    if g.get("late_note"):
        a(""); a("DISCLOSURE — " + g["late_note"] + ". Contents reflect state at generation time, not at the scheduled time.")
    p = g["portfolio"]
    a(""); a("== ACTUAL: portfolio ==")
    if p["available"]:
        a(f"Equity ${D(p['equity']):,.2f} | cash ${D(p['cash']):,.2f} | P&L ${D(p['pnl']):,.2f} ({p['pnl_pct']}%) | as of {p['as_of']}")
    else:
        a(f"No broker snapshot available: {p['reason']}.")
    a(""); a("== ACTUAL: buys since last report ==")
    for b in g["buys"] or []:
        a(f"- BOUGHT {b['qty']} {b['ticker']} @ {b['price']} ({b['at']}). Why: {b['rationale'] or 'rationale missing'} Source: {b['source_url']}")
    if not g["buys"]:
        a("- none")
    a(""); a("== ACTUAL: sells since last report ==")
    for x in g["sells"] or []:
        a(f"- SOLD {x['qty']} {x['ticker']} @ {x['price']} ({x['at']}), reason: {x['reason']}")
    if not g["sells"]:
        a("- none")
    a(""); a("== ACTUAL: completed round trips / earlier outcomes ==")
    rt = g["round_trips"]
    a(f"Completed {rt['completed']} of 20 targeted (wins {rt['wins']}, losses {rt['losses']}). 20 is an aspiration; trades are never forced.")
    for c in g["closed"]:
        a(f"- {c['ticker']}: net {c['net_pnl']} ({c['return_pct']}%), exit {c['exit_reason']}")
    a(""); a("== ACTUAL: open positions ==")
    for o in g["open"] or []:
        a(f"- {o['ticker']} qty {o['entry_qty']} @ {o['entry_avg_price']}, must be sold by close of {o['exit_deadline_session']} (state {o['state']})")
    if not g["open"]:
        a("- none")
    a(""); a("== NO-TRADE explanation (why nothing was bought, where applicable) ==")
    if not g["buys"]:
        a("No purchase was made in this window. Reasons recorded by the system:")
        for n in g["no_trade"][:8]:
            a(f"- {n['ticker']} (score {n['score']}): " + "; ".join(n["reasons"]))
        for r in g["rejected_news"]:
            a(f"- {r['count']} news item(s) rejected: {r['reason']}")
        if not g["no_trade"] and not g["rejected_news"]:
            a("- no news item reached evaluation (system recorded none), so there was nothing to trade on. This is a valid outcome.")
    else:
        a("- trades were made; see the rationale above. Rejected candidates (score/risk) are listed on the dashboard.")
    if g["policy_changes"]:
        a(""); a("== Policy changes (applied prospectively) ==")
        for c in g["policy_changes"]:
            a(f"- v{c['version']} ({c['source']}): " + ", ".join(f"{k} {v['old']}->{v['new']}" for k, v in c["diff"].items()))
    a(""); a("== PLAN for today (a plan, NOT an executed action; may change or not happen) ==")
    pl = g["policy"]
    a(f"- Entries only on specific public news events passing the validators; max {pl['max_position_pct']}% per stock (target {pl['target_position_pct']}%), min score {pl['min_score']}, stop {pl['stop_loss_pct']}% / target {pl['take_profit_pct']}%.")
    for d in g["due_today"] or []:
        a(f"- Planned exit: {d['ticker']} is due to be sold by today's close (deadline {d['exit_deadline_session']}).")
    a("- No ticker is pre-selected; purchases depend on news arriving after the open.")
    a(""); a("== Learning (source weights) ==")
    for sr in g["sources"]:
        l = sr["learned"]
        a(f"- {sr['id']}: status {sr['status']}, prior {sr['prior_reliability']}, learned multiplier {l['multiplier'] if l else 'n/a'} (n={l['observations'] if l else 0}; neutral until 3 observations)")
    a(""); a("== Costs ==")
    c = g["costs"]
    a(f"Known/estimated total USD {c['known_total_usd']}; {c['unknown_items']} cost item(s) UNKNOWN (not zero). Hosting/email are unknown unless configured.")
    if g["health"]["open_incidents"]:
        a(""); a("== Open incidents ==")
        for i in g["health"]["open_incidents"]:
            a(f"- [{i['severity']}] {i['kind']} since {i['since']}")
    a(""); a("Automated report. Email acceptance by the mail provider is recorded on the dashboard; it is not proof of inbox delivery.")
    return subject, "\n".join(L)


def render_html(text: str) -> str:
    body = _html.escape(text).replace("\n", "<br>")
    return f"<html><body style='font-family:system-ui,sans-serif;font-size:14px;line-height:1.5'>{body}</body></html>"


def send_report(s: Session, mailer: OutboundMail, settings: Settings, session_date: date, now: datetime, kind: str = "preopen", scheduled_for: datetime | None = None) -> Email:
    g = gather(s, session_date, now, kind, scheduled_for)
    subject, text = render_text(g)
    return send_once(s, mailer, to=settings.report_recipient, subject=subject, text=text, html=render_html(text),
                     idempotency_key=f"report:{kind}:{session_date.isoformat()}:{settings.report_recipient}", kind="report", now=now)
