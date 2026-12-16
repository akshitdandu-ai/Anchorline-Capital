"""SPY (S&P 500 fund) comparison: real prices only, never invented, never able to block a snapshot (SIMULATED broker)."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal as D

from sqlalchemy import select

from app import queries
from app.execution import Executor
from app.models import BenchmarkPoint, Snapshot
from tests.conftest import T0


def test_snapshot_records_spy_price_next_to_equity(session, broker):
    broker.add_asset("SPY", "600.00", "600.10")
    ex = Executor(broker)
    sn = ex.snapshot(session, T0)
    session.flush()
    b = session.scalars(select(BenchmarkPoint)).one()
    assert b.taken_at == sn.taken_at and b.symbol == "SPY" and b.price == D("600.05") and b.source == "quote"


def test_missing_spy_quote_never_blocks_or_invents(session, broker):          # broker has no SPY at all
    ex = Executor(broker)
    ex.snapshot(session, T0)
    session.flush()
    assert session.scalars(select(Snapshot)).one() is not None
    assert session.scalars(select(BenchmarkPoint)).all() == []
    assert queries.benchmark_series(session, session.scalars(select(Snapshot)).all()) is None


def test_first_run_backfills_earlier_snapshots_from_bars_only_where_a_bar_exists(session, broker):
    ex = Executor(broker)
    old1, old2, old3 = T0 - timedelta(minutes=50), T0 - timedelta(minutes=30), T0 - timedelta(hours=5)
    for t in (old3, old1, old2):
        ex.snapshot(session, t)                          # no SPY yet: no points
    session.flush()
    assert session.scalars(select(BenchmarkPoint)).all() == []
    broker.bars["SPY"] = [(T0 - timedelta(minutes=55), D("598.00")), (T0 - timedelta(minutes=35), D("599.00"))]
    broker.add_asset("SPY", "600.00", "600.10")
    ex.snapshot(session, T0)
    session.flush()
    pts = {p.taken_at: p for p in session.scalars(select(BenchmarkPoint))}
    assert pts[old1].price == D("598.00") and pts[old1].source == "bars"        # last bar at or before, within 10 minutes
    assert pts[old2].price == D("599.00")
    assert old3 not in pts                                                       # no bar near it: left empty, not guessed
    assert pts[T0].source == "quote"


def test_series_is_scaled_to_start_with_the_portfolio_and_reports_both_returns(session, broker):
    broker.add_asset("SPY", "100.00", "100.00")
    ex = Executor(broker)
    ex.snapshot(session, T0)
    broker.cash = D("101000")                            # portfolio +1%
    broker.set_price("SPY", "102.00", "102.00")          # SPY +2%
    ex.snapshot(session, T0 + timedelta(minutes=5))
    session.flush()
    snaps = session.scalars(select(Snapshot).order_by(Snapshot.taken_at)).all()
    b = queries.benchmark_series(session, snaps)
    assert [x["value"] for x in b["series"]] == ["100000.00", "102000.00"]
    assert b["spy_return_pct"] == "2.00" and b["portfolio_return_pct"] == "1.00" and b["symbol"] == "SPY"


def test_one_point_is_not_a_line(session, broker):
    broker.add_asset("SPY", "100.00", "100.00")
    Executor(broker).snapshot(session, T0)
    session.flush()
    assert queries.benchmark_series(session, session.scalars(select(Snapshot)).all()) is None


def test_alpaca_get_bars_requests_the_data_api_and_parses_closes():
    import httpx
    from datetime import datetime, timezone
    from app.broker.alpaca import AlpacaPaperBroker
    from app.config import Settings
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["host"], seen["path"], seen["q"] = req.url.host, req.url.path, dict(req.url.params)
        return httpx.Response(200, json={"bars": {"SPY": [{"t": "2026-12-16T14:30:00Z", "c": 601.25}, {"t": "2026-12-16T14:35:00Z", "c": 601.5}]}})

    st = Settings(app_env="test", broker="alpaca", alpaca_key_id="PKTEST", alpaca_secret_key="x" * 20, database_url="sqlite://",
                  session_secret="x" * 32, tick_secret="t" * 32)
    b = AlpacaPaperBroker(st, client=httpx.Client(transport=httpx.MockTransport(handler)))
    out = b.get_bars("SPY", datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc), datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc))
    assert seen["host"].startswith("data.") and seen["path"] == "/v2/stocks/bars"
    assert seen["q"]["symbols"] == "SPY" and seen["q"]["timeframe"] == "5Min" and seen["q"]["start"] == "2026-12-16T14:00:00Z"
    assert out == [(datetime(2026, 12, 16, 14, 30, tzinfo=timezone.utc), D("601.25")), (datetime(2026, 12, 16, 14, 35, tzinfo=timezone.utc), D("601.5"))]
