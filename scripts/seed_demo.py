"""LOCAL DEMO ONLY. Seeds clearly-labelled SIMULATED records (source=fixture) so the dashboard can be reviewed offline.
Refuses to run unless APP_ENV is dev/test, and never against a non-sqlite database."""
import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

if os.environ.get("APP_ENV") not in ("dev", "test") or not os.environ.get("DATABASE_URL", "sqlite").startswith("sqlite"):
    sys.exit("refusing: demo seeding is for APP_ENV=dev|test with a sqlite DATABASE_URL only")
from app import db, models, service
from app.bootstrap import seed_families, seed_users
from app.policy_store import ensure_baseline

db.init_engine(os.environ["DATABASE_URL"])
models.Base.metadata.create_all(db.get_engine())
now = datetime.now(timezone.utc)
with db.session_scope() as s:
    seed_families(s); seed_users(s); service.seed_sources(s); ensure_baseline(s, now)
    for i in range(12):
        eq = D("100000") + D(i * 130) - (D(300) if i in (4, 5) else 0)
        s.add(models.Snapshot(taken_at=now - timedelta(minutes=(12 - i) * 20), session_date=now.date().isoformat(), cash=D("91000"), equity=eq,
                              buying_power=D("364000"), long_market_value=D("9000"), source="fixture",
                              positions=[{"symbol": "EXRB", "qty": "450", "avg": "20.00", "mv": "9100", "upl": "100"}]))
    ev = models.NewsEvent(source_id="sec_edgar_8k", canonical_url="https://www.sec.gov/Archives/edgar/data/0/FIXTURE-index.htm", headline="SYNTHETIC FIXTURE: 8-K - Example Robotics Inc",
                          content_hash="demo", ticker="EXRB", published_at=now - timedelta(hours=3), kind="official_disclosure", status="analyzed")
    s.add(ev); s.flush()
    t = models.Trade(ticker="EXRB", state="open", entry_session=now.date().isoformat(), exit_deadline_session=(now.date() + timedelta(days=2)).isoformat(),
                     entry_qty=D("450"), entry_avg_price=D("20.00"), event_id=ev.id, exit_qty=D("0"))
    s.add(t); s.flush()
    s.add(models.TradeRationale(trade_id=t.id, kind="entry", content={"score": "0.71", "source_reliability_multiplier": "1", "ways_trade_could_fail": ["SYNTHETIC: expectations may have been higher"]},
                                text="SYNTHETIC FIXTURE — BUY EXRB because the fixture filing raised guidance. Not a real event.", source_url=ev.canonical_url))
    s.add(models.Opportunity(event_id=ev.id, session_date=now.date().isoformat(), ticker="EXRB", score=D("0.71"), decision="BUY", reasons=[]))
    s.add(models.CostEvent(day=now.date().isoformat(), provider="llm", units=D("1300"), unit_name="tokens", amount_usd=None, basis="unknown", note="fixture"))
print("seeded SIMULATED demo data")
