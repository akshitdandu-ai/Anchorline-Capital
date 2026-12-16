"""Acceptance-table scenarios against the SIMULATED broker (synthetic; not real Alpaca activity)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from sqlalchemy import select

from app.broker.fake import FakeBroker
from app.execution import Executor
from app.models import Fill, Order, RiskIncident, Trade
from app.policy import Policy
from tests.conftest import T0, cand

UTC = timezone.utc


def enter(s, ex, c, pol, now=T0):
    return ex.try_enter(s, c, pol, 1, now)


def test_happy_path_entry_fill_reconcile(session, broker, policy):
    ex = Executor(broker)
    t, why = enter(session, ex, cand(session), policy)
    assert t is not None and not why and t.state == "acknowledged"
    # budget: 8% target of 100k = 8000 scaled by score(0.85) -> within cap; qty floor(budget/limit)
    o = session.scalars(select(Order)).one()
    assert o.status == "accepted" and o.limit_price == D("100.35")  # ask*(1+30bps) rounded
    broker.auto_fill_marketable()
    rep = ex.reconcile(session, policy, T0)
    session.refresh(t)
    assert t.state == "open" and t.entry_qty == o.qty and t.stop_price and t.target_price
    assert t.entry_session == "2026-12-16" and t.exit_deadline_session == "2026-12-17"      # 2-session hold (reference build)
    assert t.entry_qty * t.entry_avg_price <= D("100000") * D("0.10")


def test_margin_buying_power_never_used(session, broker, policy):
    broker.cash = D("9000")            # only 9k real cash
    broker.positions["MSFT"] = [D("455"), D("200")]   # keeps equity ~100k
    ex = Executor(broker)
    acct = broker.get_account()
    assert acct.buying_power > D("300000")
    t, why = enter(session, ex, cand(session), policy)
    # cash 9k - 5% reserve(~5k) => <= ~4k notional even though buying power is 400k
    if t:
        assert t.planned_qty * t.entry_limit <= D("4100")


def test_simultaneous_candidates_cannot_overspend_cash(session, broker, policy):
    broker.cash = D("12000")
    broker.positions["MSFT"] = [D("440"), D("200")]
    ex = Executor(broker)
    results = [enter(session, ex, cand(session, tk, i, sector=f"sec{i}"), policy) for i, tk in enumerate(["AAPL", "NVDA"], 1)]
    reserved = sum((t.planned_qty * t.entry_limit for t, _ in results if t), D(0))
    assert reserved <= D("12000") - D("100000") * D("0.05") + D("1")
    assert any(why for t, why in results if t is None) or len([t for t, _ in results if t]) == 1


def test_timeout_after_accept_reconciles_without_duplicate_order(session, broker, policy):
    ex = Executor(broker)
    broker.fail_next_submit = "timeout_after_accept"
    t, _ = enter(session, ex, cand(session), policy)
    # _resolve_unknown ran: found by client id
    session.refresh(t)
    assert broker.submit_calls == 1 and len(broker.orders) == 1
    assert t.state == "acknowledged"
    ex.reconcile(session, policy, T0)
    assert broker.submit_calls == 1 and len(broker.orders) == 1


def test_timeout_before_accept_resolves_absent_and_does_not_hold_cash(session, broker, policy):
    ex = Executor(broker)
    broker.fail_next_submit = "timeout_before_accept"
    t, _ = enter(session, ex, cand(session), policy)
    session.refresh(t)
    assert t.state == "failed" and t.reserved_notional == 0 and len(broker.orders) == 0
    # the cash reservation is released: a fresh candidate can size normally
    t2, why = enter(session, ex, cand(session, "AAPL", 2), policy)
    assert t2 is not None and not why


def test_partial_fill_then_cancel_tracks_actual_exposure(session, broker, policy):
    ex = Executor(broker)
    t, _ = enter(session, ex, cand(session), policy)
    o = session.scalars(select(Order)).one()
    broker.fill_order(o.broker_order_id, qty=D(10))
    ex.reconcile(session, policy, T0)
    session.refresh(t)
    assert t.state == "partially_filled" and t.entry_qty == 10
    broker.cancel_order(o.broker_order_id)
    ex.reconcile(session, policy, T0)
    session.refresh(t)
    assert t.state == "open" and t.entry_qty == 10 and t.reserved_notional == 0
    assert ex.portfolio_state(session, policy, T0).reserved_buys == 0


def test_restart_with_pending_order_recovers_from_broker(session, broker, policy):
    ex = Executor(broker)
    t, _ = enter(session, ex, cand(session), policy)
    o = session.scalars(select(Order)).one()
    broker.fill_order(o.broker_order_id)
    ex2 = Executor(broker)   # "restart": brand-new process, only DB + broker survive
    ex2.reconcile(session, policy, T0)
    session.refresh(t)
    assert t.state == "open" and t.entry_qty == o.qty


def test_pending_never_persisted_order_is_submitted_after_crash(session, broker, policy):
    ex = Executor(broker)
    t, _ = enter(session, ex, cand(session), policy)
    # simulate crash window: order row exists as pending_submit but broker never got it
    o = session.scalars(select(Order)).one()
    broker.orders.clear()
    o.status, o.broker_order_id, t.state = "pending_submit", None, "reserved"
    o.created_at = T0 - timedelta(minutes=5)
    session.commit()
    ex.reconcile(session, policy, T0)
    assert len(broker.orders) == 1 and broker.submit_calls == 2  # one recovery submit, same client id


def test_unexpected_broker_position_is_quarantined_not_news_driven(session, broker, policy):
    broker.positions["NVDA"] = [D("20"), D("48")]
    ex = Executor(broker)
    rep = ex.reconcile(session, policy, T0)
    q = session.scalars(select(Trade).where(Trade.ticker == "NVDA")).one()
    assert q.quarantined and q.event_id is None and q.opportunity_id is None
    assert any("quarantined" in i for i in rep.issues)


def test_equity_falls_position_exceeds_cap_blocks_additions_and_logs_corrective_exit(session, broker):
    pol = Policy(target_position_pct=D("10"))          # size right at the 10% cap
    ex = Executor(broker)
    t, _ = enter(session, ex, cand(session, score="1.0"), pol)
    broker.auto_fill_marketable()
    ex.reconcile(session, pol, T0)
    session.refresh(t)
    assert t.state == "open"
    broker.cash -= D("7000")                            # unrelated losses shrink equity; AAPL price unchanged
    st = ex.portfolio_state(session, pol, T0)
    assert st.exposure_by_ticker["AAPL"] / st.equity > D("0.10")
    t2, why = enter(session, ex, cand(session, "AAPL", 2), pol)
    assert t2 is None                                   # no additions
    acts = ex.manage_exits(session, pol, T0)
    assert any(a.get("reason") == "risk_cap_breach_corrective" for a in acts)
    assert session.scalars(select(RiskIncident).where(RiskIncident.kind == "position_over_cap")).first() is not None


def test_price_spike_hits_take_profit_exit(session, broker, policy):
    ex = Executor(broker)
    t, _ = enter(session, ex, cand(session), policy)
    broker.auto_fill_marketable(); ex.reconcile(session, policy, T0)
    broker.set_price("AAPL", "135.00", "135.05")
    acts = ex.manage_exits(session, policy, T0)
    assert any(a.get("reason") == "take_profit" for a in acts)


def test_deadline_exit_inside_liquidation_window_then_closed_once(session, broker, policy):
    ex = Executor(broker)
    t, _ = enter(session, ex, cand(session), policy)
    broker.auto_fill_marketable(); ex.reconcile(session, policy, T0)
    last_day = datetime(2026, 12, 17, 20, 10, tzinfo=UTC)   # 15:10 ET, 50 min before close, deadline session (day 2)
    broker.now = last_day
    acts = ex.manage_exits(session, policy, last_day)
    assert any(a["action"] == "exit_submitted" and a["reason"] == "holding_deadline" for a in acts)
    broker.auto_fill_marketable()
    rep = ex.reconcile(session, policy, last_day)
    session.refresh(t)
    assert t.state == "closed" and t.net_pnl is not None and rep.closed_trade_ids == [t.id]
    rep2 = ex.reconcile(session, policy, last_day)     # replay: must not close/count twice
    assert rep2.closed_trade_ids == []


def test_weekend_overdue_exit_waits_then_forces_market_next_session(session, broker, policy):
    ex = Executor(broker)
    t, _ = enter(session, ex, cand(session), policy)
    broker.auto_fill_marketable(); ex.reconcile(session, policy, T0)
    sat = datetime(2026, 12, 19, 15, 0, tzinfo=UTC)
    broker.now, broker.is_open = sat, False
    acts = ex.manage_exits(session, policy, sat)
    assert acts and acts[0]["action"] == "wait_market_closed"
    assert session.scalars(select(RiskIncident).where(RiskIncident.kind == "exit_overdue")).first() is not None
    mon = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)
    broker.now, broker.is_open = mon, True
    acts = ex.manage_exits(session, policy, mon)
    assert acts[0]["type"] == "market"      # overdue => escalate, do not wait for a better price


def test_halt_blocks_exit_records_breach_and_retries(session, broker, policy):
    ex = Executor(broker)
    t, _ = enter(session, ex, cand(session), policy)
    broker.auto_fill_marketable(); ex.reconcile(session, policy, T0)
    last = datetime(2026, 12, 18, 20, 30, tzinfo=UTC)
    broker.now = last
    broker.halted.add("AAPL")
    ex.manage_exits(session, policy, last)
    assert session.scalars(select(RiskIncident).where(RiskIncident.kind == "exit_blocked", RiskIncident.resolved_at.is_(None))).first()
    broker.halted.clear()
    ex.reconcile(session, policy, last)
    ex.manage_exits(session, policy, last)
    broker.auto_fill_marketable(); ex.reconcile(session, policy, last)
    session.refresh(t)
    assert t.state == "closed"
    assert session.scalars(select(RiskIncident).where(RiskIncident.kind == "exit_blocked", RiskIncident.resolved_at.is_(None))).first() is None


def test_broker_outage_blocks_entries_but_reports_it(session, broker, policy):
    ex = Executor(broker)
    broker.outage = True
    rep = ex.reconcile(session, policy, T0)
    assert not rep.ok and "broker_state_unknown" in rep.entries_blocked
    t, why = enter(session, ex, cand(session), policy)
    assert t is None and any("unavailable" in w for w in why)


def test_pause_and_close_sells_everything_immediately(session, broker, policy):
    ex = Executor(broker)
    t, _ = enter(session, ex, cand(session), policy)
    broker.auto_fill_marketable(); ex.reconcile(session, policy, T0)
    acts = ex.manage_exits(session, policy, T0, close_all=True)
    assert any(a.get("action") == "exit_submitted" and a.get("reason") == "pause_and_close" for a in acts)
