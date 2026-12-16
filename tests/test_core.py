"""Pure-module tests: risk table rows, calendar/holding rules, policy bounds, learning."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal as D

import pytest
from sqlalchemy import select

from app import clock
from app.config import ConfigError, Settings, assert_paper_only
from app.learning import MULT_MAX, MULT_MIN, multiplier_from, update_on_close
from app.models import LearningHistory, NewsEvent, SourceStat, Trade
from app.policy import HARD_MAX_HOLDING_SESSIONS, Policy, apply_changes
from app.risk import PortfolioState, corrective_sell_qty, entry_gate, halt_reasons, size_buy


# ------------------------------------------------------------- config guard
@pytest.mark.parametrize("kw", [
    {"trading_mode": "live"},
    {"alpaca_base_url": "https://api.alpaca.markets"},
    {"alpaca_base_url": "https://paper-api.alpaca.markets.evil.com"},
    {"alpaca_base_url": "http://paper-api.alpaca.markets"},
    {"alpaca_key_id": "AKLIVEKEY123"},
])
def test_live_configuration_fails_closed(kw):
    with pytest.raises(ConfigError):
        assert_paper_only(Settings(**kw))


def test_paper_configuration_passes():
    assert_paper_only(Settings(alpaca_key_id="PKTEST123"))


def test_fake_broker_refused_in_production():
    with pytest.raises(ConfigError):
        Settings(broker="fake", app_env="production", session_secret="x" * 30).validate()


# ------------------------------------------------------------- risk table
def state(**kw):
    base = dict(equity=D(100000), cash=D(100000))
    base.update(kw)
    return PortfolioState(**base)


def test_9k_existing_plus_2k_proposed_is_rejected_or_resized_below_cap():
    st = state(exposure_by_ticker={"AAPL": D(9000)})
    d = size_buy(st, Policy(), "AAPL", None, D(100), D("0.9"))
    assert not d.approved                                  # 8% target already exceeded by the existing 9k
    d = size_buy(st, Policy(target_position_pct=D(10)), "AAPL", None, D(100), D("0.9"))
    assert d.approved and (D(9000) + d.notional) <= D(10000)  # resized below the 10% hard cap


def test_buying_power_exceeding_cash_does_not_change_size():
    a = size_buy(state(buying_power=D(100000)), Policy(), "MSFT", None, D(100), D("0.8"))
    b = size_buy(state(buying_power=D(1000000)), Policy(), "MSFT", None, D(100), D("0.8"))
    assert a.qty == b.qty


def test_cash_not_margin_limits_size():
    d = size_buy(state(cash=D(6000)), Policy(), "MSFT", None, D(100), D("0.9"))   # reserve 5% = 5k -> <1k usable
    assert (not d.approved) or d.notional <= D(1000)


def test_negative_or_reserve_breaching_cash_halts_entries():
    assert "negative cash" in halt_reasons(state(cash=D(-1)), Policy())
    assert any("reserve" in r for r in halt_reasons(state(cash=D(4000)), Policy()))


def test_daily_loss_and_drawdown_halts():
    assert any("daily loss" in r for r in halt_reasons(state(prev_close_equity=D(105000)), Policy()))
    assert any("drawdown" in r for r in halt_reasons(state(high_water_equity=D(110000)), Policy()))


def _gate(**over):
    kw = dict(has_active_lifecycle=False, event_already_traded=False, minutes_since_open=60, minutes_to_close=200,
              session_in_pilot=True, quote_age_s=2, spread_bps=D(5), gap_pct=D(1), avg_dollar_volume=D(5_000_000), tradable=True)
    kw.update(over)
    return entry_gate(state(), Policy(), "AAPL", "technology", **kw)


def test_gate_rejects_each_hard_condition():
    assert _gate() == []
    assert _gate(quote_age_s=999) and _gate(spread_bps=D(500)) and _gate(gap_pct=D(20)) and _gate(tradable=False)
    assert _gate(minutes_to_close=10) and _gate(minutes_since_open=1) and _gate(session_in_pilot=False)
    assert _gate(has_active_lifecycle=True) and _gate(event_already_traded=True) and _gate(avg_dollar_volume=D(10))
    assert _gate(minutes_since_open=None)   # market closed


def test_policy_blocklist_and_excluded_sector():
    p = Policy(blocked_tickers=["aapl"], excluded_sectors=["Technology"])
    r = entry_gate(state(), p, "AAPL", "technology", has_active_lifecycle=False, event_already_traded=False, minutes_since_open=60,
                   minutes_to_close=200, session_in_pilot=True, quote_age_s=1, spread_bps=D(5), gap_pct=D(0),
                   avg_dollar_volume=D(5_000_000), tradable=True)
    assert "ticker blocked by policy" in r and "sector excluded by policy" in r


def test_corrective_sell_when_over_cap():
    st = state(equity=D(90000))
    assert corrective_sell_qty(D(100), D(100), st, Policy()) > 0      # 10k of 90k = 11.1% > 10%
    assert corrective_sell_qty(D(80), D(100), st, Policy()) == 0


# ------------------------------------------------------------- calendar & holding rule
def test_pilot_sessions_and_ist_mapping():
    assert [d.day for d in clock.pilot_sessions(date(2026, 12, 14), date(2026, 12, 18))] == [14, 15, 16, 17, 18]
    o, c = clock.session_open_close(date(2026, 12, 16))
    assert clock.to_ist(o).strftime("%H:%M") == "20:00" and clock.to_ist(c).strftime("%H:%M") == "02:30"


def test_holidays_and_early_close():
    assert not clock.is_session(date(2026, 12, 25)) and not clock.is_session(date(2026, 12, 19))
    assert clock.is_early_close(date(2026, 12, 24)) and not clock.is_early_close(date(2026, 12, 23))


def test_three_session_deadline_entry_day_is_day_one_and_capped_at_pilot_end():
    assert clock.exit_deadline_session(date(2026, 12, 16), 3, date(2026, 12, 18)) == date(2026, 12, 18)
    assert clock.exit_deadline_session(date(2026, 12, 17), 3, date(2026, 12, 18)) == date(2026, 12, 18)   # capped
    # spans weekend + Christmas holiday when not capped
    assert clock.exit_deadline_session(date(2026, 12, 23), 3, date(2027, 1, 29)) == date(2026, 12, 28)
    assert clock.exit_deadline_session(date(2026, 12, 18), 3, date(2027, 1, 29)) == date(2026, 12, 22)   # Fri->Mon->Tue


def test_naive_datetime_refused():
    with pytest.raises(ValueError):
        clock.to_ny(datetime(2026, 12, 16, 15, 0))


# ------------------------------------------------------------- policy
def test_hard_limits_cannot_be_relaxed():
    base = Policy()
    for bad in ({"max_position_pct": D("15")}, {"max_holding_sessions": 5}, {"cash_reserve_pct": D("0")},
                {"pilot_end": date(2026, 12, 31)}):
        new, errs = apply_changes(base, bad)
        assert new is None and errs
    new, errs = apply_changes(base, {"max_position_pct": D("5")})
    assert new and new.max_position_pct == 5 and new.target_position_pct == 5      # target pulled down with the cap
    assert HARD_MAX_HOLDING_SESSIONS == 3


def test_non_allowlisted_field_refused():
    new, errs = apply_changes(Policy(), {"alpaca_base_url": "https://evil"})
    assert new is None and "not amendable" in errs[0]


# ------------------------------------------------------------- learning
def test_multiplier_neutral_until_enough_observations_and_bounded():
    assert multiplier_from(D(5), D(3), D(2)) == D(1)
    hi, lo = multiplier_from(D(100), D(3), D(50)), multiplier_from(D(3), D(100), D(50))
    assert D('1.18') < hi <= MULT_MAX and MULT_MIN <= lo < D('0.72')     # bounded, asymptotic
    assert multiplier_from(D(10**9), D(1), D(10**9)) <= MULT_MAX


def _closed_trade(session, ret, n, source="sec_edgar_8k"):
    ev = NewsEvent(source_id=source, canonical_url=f"https://x.test/{n}", headline="h", content_hash=f"c{n}", ticker="AAPL")
    session.add(ev); session.flush()
    t = Trade(ticker="AAPL", state="closed", event_id=ev.id, return_pct=D(str(ret)), net_pnl=D(str(ret)), entry_qty=D(1))
    session.add(t); session.flush()
    return t


def test_trade_closing_twice_in_replay_is_one_learning_update(session):
    t = _closed_trade(session, "2.0", 1)
    assert len(update_on_close(session, t)) == 1
    assert update_on_close(session, t) == []
    assert session.scalars(select(LearningHistory)).all().__len__() == 1
    assert session.get(SourceStat, "sec_edgar_8k").observations == 1


def test_repeated_losses_lower_reliability_but_stay_bounded_with_sample_count(session):
    for i in range(12):
        update_on_close(session, _closed_trade(session, "-3.0", i))
    st = session.get(SourceStat, "sec_edgar_8k")
    assert D("0.7") <= st.multiplier < D("1") and st.observations == 12 and st.losses == 12


def test_quarantined_trades_never_teach(session):
    t = _closed_trade(session, "5.0", 99)
    t.quarantined = True
    assert update_on_close(session, t) == []
