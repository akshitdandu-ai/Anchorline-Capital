from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app import db, models
from app.broker.fake import FakeBroker
from app.execution import Candidate, Executor
from app.policy import Policy

UTC = timezone.utc
# Wed 2026-12-16 10:00 ET = 15:00 UTC (regular session; 30 min after open)
T0 = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)


@pytest.fixture()
def session(tmp_path):
    db.init_engine(f"sqlite:///{tmp_path}/test.db")
    models.Base.metadata.create_all(db.get_engine())
    with db.session_scope() as s:
        s.add(models.NewsSource(id="sec_edgar_8k", name="SEC EDGAR 8-K", category="primary_regulatory", endpoint="fixture"))
        s.add(models.NewsSource(id="alpaca_news", name="Alpaca news", category="licensed_news", endpoint="fixture"))
        s.commit()
        yield s


@pytest.fixture()
def broker():
    b = FakeBroker(now=T0)
    b.add_asset("AAPL", "100.00", "100.05")
    b.add_asset("MSFT", "200.00", "200.10")
    b.add_asset("NVDA", "50.00", "50.03")
    return b


@pytest.fixture()
def policy():
    return Policy()


def make_event(s, n=1, ticker="AAPL"):
    e = models.NewsEvent(source_id="sec_edgar_8k", canonical_url=f"https://example.test/{ticker}/{n}", headline=f"fixture event {n}",
                         content_hash=f"h{n}{ticker}", ticker=ticker, published_at=T0, kind="official_disclosure")
    s.add(e)
    s.flush()
    return e


def cand(s, ticker="AAPL", n=1, score="0.85", sector="technology"):
    e = make_event(s, n, ticker)
    return Candidate(ticker=ticker, sector=sector, event_id=e.id, opportunity_id=None, score=Decimal(score),
                     rationale={"fixture": True}, rationale_text=f"fixture rationale for {ticker}", source_url=e.canonical_url,
                     source_reliability={"sec_edgar_8k": "1.0"})
