"""Rules aligned with the reference build: price floor, daily/open limits, takeover targets, 9.5% trim, and the twelve stored checks."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal as D

from sqlalchemy import select

from app import queries
from app.execution import Candidate, Executor
from app.models import AuditEvent, PolicyVersion, Trade, TradeRationale
from app.policy import Policy
from app.policy_store import apply_policy_change, current_policy, ensure_baseline, sync_operator_defaults
from app.risk import CHECK_NAMES, PortfolioState, corrective_sell_qty, entry_gate, looks_like_takeover_target
from tests.conftest import T0, cand, make_event


def _st(**kw):
    base = dict(equity=D(100000), cash=D(100000))
    base.update(kw)
    return PortfolioState(**base)


def _gate(**over):
    kw = dict(has_active_lifecycle=False, event_already_traded=False, minutes_since_open=60, minutes_to_close=200, session_in_pilot=True, quote_age_s=2,
              spread_bps=D(5), gap_pct=D(1), avg_dollar_volume=D(5_000_000), tradable=True)
    kw.update(over)
    return entry_gate(_st(), Policy(), "AAPL", "technology", **kw)


def test_defaults_match_the_reference_table():
    p = Policy()
    assert (p.max_position_pct, p.target_position_pct, p.cash_reserve_pct, p.max_open_positions, p.max_new_positions_per_day) == (D(10), D(8), D(15), 10, 8)
    assert (p.trim_above_pct, p.min_price, p.min_score, p.min_source_trust, p.entry_delay_minutes_after_open) == (D("9.5"), D(5), D("0.60"), D("0.35"), 10)
    assert p.exclude_takeover_targets is True and p.max_holding_sessions == 2


def test_price_floor_new_per_day_and_takeover_are_gate_conditions():
    assert _gate(price=D(20), new_today=0) == []
    assert any("below the" in r for r in _gate(price=D("4.99")))
    assert any("new positions for today" in r for r in _gate(new_today=8)) and _gate(new_today=7) == []
    assert any("takeover target" in r for r in _gate(takeover_target=True))
    r = entry_gate(_st(), Policy(exclude_takeover_targets=False), "AAPL", "technology", has_active_lifecycle=False, event_already_traded=False, minutes_since_open=60,
                   minutes_to_close=200, session_in_pilot=True, quote_age_s=2, spread_bps=D(5), gap_pct=D(1), avg_dollar_volume=D(5_000_000), tradable=True, takeover_target=True)
    assert r == []                                       # the owner can switch the takeover rule off; the others stay


def test_first_ten_minutes_are_closed():
    assert any("settling" in r for r in _gate(minutes_since_open=9)) and _gate(minutes_since_open=10) == []


def test_position_over_9_5_percent_is_trimmed_but_not_below():
    st = _st()
    assert corrective_sell_qty(D(96), D(100), st, Policy()) > 0       # 9.6% of 100k
    assert corrective_sell_qty(D(94), D(100), st, Policy()) == 0      # 9.4%
    sold = corrective_sell_qty(D(96), D(100), st, Policy())
    assert D(96 - int(sold)) * 100 <= D(8000) + 100                   # back to about the 8% target


def test_takeover_detection_is_about_the_target_not_the_buyer():
    assert looks_like_takeover_target("m_and_a", "Beta Corp agrees to be acquired by Acme for $50 per share in cash")
    assert looks_like_takeover_target("m_and_a", "Acme to acquire Beta Corp for $1B", "Beta Corp")
    assert not looks_like_takeover_target("m_and_a", "Acme to acquire Beta Corp for $1B", "Acme Inc")
    assert not looks_like_takeover_target("earnings_guidance", "Beta agrees to be acquired")
    assert not looks_like_takeover_target("m_and_a", "Acme completes a share buyback", "Acme Inc")


def test_twelve_checks_stored_for_a_trade_that_passes(session, broker, policy):
    ex = Executor(broker)
    t, why = ex.try_enter(session, cand(session), policy, 3, T0)
    assert t is not None and not why
    rat = session.scalars(select(TradeRationale).where(TradeRationale.trade_id == t.id)).one()
    checks = rat.content["gate_checks"]
    assert [c["n"] for c in checks] == list(range(1, 13)) and all(c["name"] == CHECK_NAMES[c["n"]] for c in checks)
    assert all(c["passed"] is True for c in checks), [c for c in checks if c["passed"] is not True]
    assert all(c["found"] and c["needed"] for c in checks)
    assert checks[11]["found"] == "rules version 3"
    ev = [a for a in session.scalars(select(AuditEvent).where(AuditEvent.kind == "gate_checked"))]
    assert len(ev) == 1 and ev[0].detail["passed"] is True


def test_twelve_checks_stored_for_a_rejection_with_the_failing_one_marked(session, broker, policy):
    broker.add_asset("PENNY", "3.00", "3.01")
    ex = Executor(broker)
    t, why = ex.try_enter(session, cand(session, "PENNY"), policy, 1, T0)
    assert t is None and any("below the" in w for w in why)
    d = session.scalars(select(AuditEvent).where(AuditEvent.kind == "gate_checked")).one().detail
    assert d["passed"] is False and len(d["checks"]) == 12
    by = {c["n"]: c for c in d["checks"]}
    assert by[4]["passed"] is False and "price 3.01" in by[4]["found"]
    assert by[5]["passed"] is None and by[11]["passed"] is None                  # not reached: said so, not pretended
    assert by[1]["passed"] is True and by[12]["passed"] is True


def test_ninth_new_position_in_a_day_is_refused(session, broker, policy):
    ex = Executor(broker)
    for i in range(8):
        sym = f"S{i}"
        broker.add_asset(sym, "20.00", "20.02")
        t, why = ex.try_enter(session, cand(session, sym, n=i + 1, sector=f"sec{i}"), policy, 1, T0)
        assert t is not None, why
    broker.add_asset("S9", "20.00", "20.02")
    t, why = ex.try_enter(session, cand(session, "S9", n=99, sector="sec9"), Policy(max_open_positions=20), 1, T0)
    assert t is None and any("new positions for today" in w for w in why)


def test_operator_sync_moves_the_live_policy_to_the_matched_values_once_and_never_over_an_email(session):
    ensure_baseline(session, T0)
    # simulate the live state: version 2 from operator config with the older values
    apply_policy_change(session, {"max_open_positions": 14, "max_holding_sessions": 2}, source="operator_config", now=T0)
    pv = sync_operator_defaults(session, T0 + timedelta(minutes=1))
    pol, ver = current_policy(session)
    assert pv is not None and pol.max_open_positions == 10 and pol.entry_delay_minutes_after_open == 10 and pol.min_price == D(5) and ver == pv.version
    assert sync_operator_defaults(session, T0 + timedelta(minutes=2)) is None            # nothing left to do: no new version
    apply_policy_change(session, {"max_open_positions": 12}, source="email", now=T0 + timedelta(minutes=3))
    assert sync_operator_defaults(session, T0 + timedelta(minutes=4)) is None            # an email-made change is never overridden
    assert current_policy(session)[0].max_open_positions == 12
    rows = session.scalars(select(PolicyVersion).order_by(PolicyVersion.version)).all()
    assert [r.source for r in rows][-2:] == ["operator_config", "email"]


def test_news_board_and_flow_and_countdown(session):
    from app import clock
    e1, e2 = make_event(session, 1, "AAPL"), make_event(session, 2, "MSFT")
    e2.status, e2.reject_reason = "rejected", "headline not found at the link"
    session.flush()
    b = queries.news_board(session, 50)
    outs = {c["id"]: c["outcome"] for c in b["cards"]}
    assert outs[e2.id] == "refused" and outs[e1.id] == "waiting" and b["counts"]["refused"] == 1
    f = queries.flow_counts(session, T0)
    assert {"read", "analysed", "scored", "checked", "passed", "orders"} <= set(f) and all(isinstance(f[k], int) for k in ("read", "analysed", "scored", "checked", "passed", "orders"))
    n = queries.next_steps(T0, Policy().pilot_start, Policy().pilot_end)
    assert n["session"] == "2026-12-16" and [x["label"] for x in n["steps"]][0].startswith("Morning report") and len(n["steps"]) == 6
    assert queries.next_steps(T0 + timedelta(days=30), Policy().pilot_start, Policy().pilot_end) is None
