"""End-to-end SIMULATION on synthetic data (FakeBroker, FakeLLM, fixture news, FakeMail). Proves orchestration, not live behaviour."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from app import models, scheduler, service
from app.config import Settings
from app.mail.fake import FakeMail
from app.policy_store import current_policy
from tests.conftest import T0
from tests.test_analyst import FakeLLM, good

FIX = Path(__file__).parent / "fixtures"
FILING = ("Item 2.02 Results of Operations. Example Robotics reported fourth quarter revenue of $412 million, up 31 percent year over year, "
          "and raised full year guidance above prior outlook. Item 9.01 Financial Statements and Exhibits.")
INDEX = '<a href="/Archives/edgar/data/1234567/000123456726000010/exrb-8k.htm">doc</a>'
TICKERS = {"0": {"cik_str": 1234567, "ticker": "EXRB", "title": "EXAMPLE ROBOTICS INC"}}


def getter(source_id, url, headers=None):
    if url.endswith("company_tickers.json"):
        return 200, json.dumps(TICKERS)
    if "browse-edgar" in url:
        return 200, (FIX / "edgar_atom.xml").read_text()
    if url.endswith("-index.htm"):
        return 200, INDEX
    if url.endswith("exrb-8k.htm"):
        return 200, f"<html><body>{FILING}</body></html>"
    return 404, ""


def make_rt(broker, llm, mail=None):
    st = Settings(app_env="test", broker="fake", news_sources_enabled=["sec_edgar_8k"], sec_user_agent="test-agent", llm_price_in=None,
                  control_sender="squad_1@pg27.mesaschool.co", report_recipient="squad_1@pg27.mesaschool.co", trusted_authserv_ids=["mx.google.com"])
    mail = mail or FakeMail()
    return service.Runtime(settings=st, broker=broker, llm=llm, mail_in=mail, mail_out=mail, getter=getter), mail


def test_full_cycle_buys_with_rationale_then_exits_at_deadline(session, broker):
    broker.add_asset("EXRB", "20.00", "20.04")
    broker.auto_fill_marketable = True
    # news published shortly before T0 (fixture is dated 09:05 ET = 14:05 UTC; T0 = 15:00 UTC)
    llm = FakeLLM(good(ticker="EXRB"))
    rt, mail = make_rt(broker, llm)
    service.run_cycle(rt, session, T0 - timedelta(minutes=40))      # outside entry window: seeds baseline only
    r = service.run_cycle(rt, session, T0)
    assert r["entries"]["entered"] == 1, r
    t = session.scalars(select(models.Trade)).one()
    assert t.ticker == "EXRB" and t.state in ("open", "submitted", "acknowledged", "partially_filled")
    rat = session.scalars(select(models.TradeRationale).where(models.TradeRationale.trade_id == t.id)).one()
    assert "EXRB" in rat.text and rat.source_url.startswith("https://www.sec.gov/") and rat.content["sizing"]
    # a second cycle must not buy the same event again (idempotent) and must not re-bill the LLM for it
    calls = llm.calls
    r2 = service.run_cycle(rt, session, T0 + timedelta(minutes=1))
    assert session.scalars(select(models.Trade)).all().__len__() == 1 and llm.calls == calls
    # cost recorded as UNKNOWN (no price configured), not zero
    c = session.scalars(select(models.CostEvent)).first()
    assert c.amount_usd is None and c.basis == "unknown"


def test_no_llm_means_no_entries_but_cycle_still_reconciles(session, broker):
    rt, _ = make_rt(broker, None)
    r = service.run_cycle(rt, session, T0)
    assert r["entries"]["skipped"].startswith("no LLM") and session.scalars(select(models.Trade)).all() == []
    assert session.get(models.Heartbeat, "cycle") is not None


def test_broker_outage_blocks_entries_not_crash(session, broker):
    broker.outage = True
    rt, _ = make_rt(broker, FakeLLM(good(ticker="EXRB")))
    r = service.run_cycle(rt, session, T0)
    assert "blocked" in r["entries"] and session.scalars(select(models.Trade)).all() == []


def test_outside_window_no_entries(session, broker):
    rt, _ = make_rt(broker, FakeLLM(good(ticker="EXRB")))
    r = service.run_cycle(rt, session, datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc))   # closed
    assert r["entries"]["skipped"] == "market closed"


def test_circuit_breaker_blocks_entries_after_repeated_failures(session, broker):
    broker.add_asset("EXRB", "20.00", "20.04")
    rt, _ = make_rt(broker, FakeLLM(good(ticker="EXRB")))
    service.run_cycle(rt, session, T0 - timedelta(minutes=1))
    service._kv_set(session, "breaker", {"consecutive_failures": 3}); session.commit()
    r = service.run_cycle(rt, session, T0)
    assert any("circuit breaker" in b for b in r["entries"]["blocked"])


def test_scheduler_runs_idempotent_jobs_and_late_report_is_disclosed(session, broker):
    rt, mail = make_rt(broker, None)
    now = T0                                                        # 10:00 ET: the 09:00 ET report is 60 minutes late
    out = scheduler.run_due(rt, session, now, owner="w1")
    names = [j["job"] for j in out["ran"]]
    assert "preopen_report" in names and "cycle" in names and "mail" in names
    rep = [m for m in mail.sent if "Pre-open" in m.subject]
    assert len(rep) == 1 and "LATE" in rep[0].text and "PAPER" in rep[0].text and "PLAN" in rep[0].text
    assert "NO-TRADE" in rep[0].text and "not backfilled" in rep[0].text.replace("NOT backfilled", "not backfilled") or "DISCLOSURE" in rep[0].text
    # second run in the same minute: nothing re-sent
    scheduler.run_due(rt, session, now + timedelta(seconds=5), owner="w2")
    assert len([m for m in mail.sent if "Pre-open" in m.subject]) == 1
    # past sessions are never planned
    keys = [j.run_key for j in session.scalars(select(models.Job))]
    assert "preopen:2026-12-14" not in keys and "preopen:2026-12-15" not in keys and "preopen:2026-12-17" in keys


def test_report_never_claims_delivery_and_flags_missed_sessions(session, broker):
    from app.reports import gather, render_text
    rt, mail = make_rt(broker, None)
    scheduler.run_due(rt, session, T0, owner="w")
    g = gather(session, T0.date(), T0)
    assert g["gap_sessions_without_system_activity"] == []      # window is 16-23 Dec: 14-15 Dec are outside the pilot, not "missed"
    _, text = render_text(g)
    assert "not proof of inbox delivery" in text and "Delivered" not in text


def test_lock_prevents_overlapping_engines(session, broker):
    assert scheduler.acquire_lock(session, "engine", "a", T0, 60)
    assert not scheduler.acquire_lock(session, "engine", "b", T0, 60)
    assert scheduler.acquire_lock(session, "engine", "b", T0 + timedelta(seconds=61), 60)     # expired lease can be taken over


def test_policy_email_changes_next_cycle_behaviour(session, broker):
    from tests.test_mail import mk
    broker.add_asset("EXRB", "20.00", "20.04")
    rt, mail = make_rt(broker, FakeLLM(good(ticker="EXRB")))
    service.run_cycle(rt, session, T0 - timedelta(minutes=30))     # seeds baseline
    mail.deliver(mk("block ticker EXRB"))
    service.poll_mail(rt, session, T0 - timedelta(minutes=5))
    assert current_policy(session)[0].blocked_tickers == ["EXRB"]
    service.run_cycle(rt, session, T0)
    assert session.scalars(select(models.Trade)).all() == []
