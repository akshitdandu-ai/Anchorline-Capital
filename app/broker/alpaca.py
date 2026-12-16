"""Alpaca PAPER adapter. Contract per Alpaca Trading API v2 / Market Data v2 docs
(https://docs.alpaca.markets). NOT yet verified live from this build environment: the sandbox had no
paper keys. Live verification is tracked in docs/TESTING_PLAN.md.
"""
from __future__ import annotations

import re

import random
import time
from datetime import datetime, timezone
from decimal import Decimal

import httpx

from ..config import Settings, assert_paper_only
from ..money import ZERO
from .base import (Account, Asset, BrokerError, BrokerFill, BrokerOrder, BrokerPosition, BrokerTimeout,
                   BrokerUnavailable, MarketClock, Quote)

_STATUS_MAP = {
    "new": "accepted", "accepted": "accepted", "pending_new": "accepted", "accepted_for_bidding": "accepted",
    "pending_cancel": "accepted", "pending_replace": "accepted", "held": "accepted", "calculated": "accepted",
    "partially_filled": "partially_filled", "filled": "filled",
    "canceled": "canceled", "replaced": "canceled", "stopped": "canceled",
    "expired": "expired", "done_for_day": "expired",
    "rejected": "rejected", "suspended": "rejected",
}


def _d(v) -> Decimal:
    return ZERO if v in (None, "") else Decimal(str(v))


def _ts(v) -> datetime | None:
    """Parse Alpaca timestamps: RFC3339 with up to nanosecond fractions and a Z or +/-hh:mm offset (the clock endpoint returns New York time, e.g. -05:00)."""
    if not v:
        return None
    s = str(v).strip()
    m = re.match(r"^(?P<base>\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)(?:\.(?P<frac>\d+))?(?P<tz>Z|[+-]\d\d:?\d\d)?$", s)
    if m is None:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    else:
        tz = m.group("tz") or "+00:00"
        tz = "+00:00" if tz == "Z" else (tz if ":" in tz else tz[:3] + ":" + tz[3:])
        frac = (m.group("frac") or "")[:6]
        dt = datetime.fromisoformat(m.group("base") + ("." + frac.ljust(6, "0") if frac else "") + tz)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def normalize_order(o: dict) -> BrokerOrder:
    raw = o.get("status", "")
    return BrokerOrder(
        id=o["id"], client_order_id=o.get("client_order_id", ""), symbol=o["symbol"], side=o["side"],
        qty=_d(o.get("qty")), order_type=o.get("type") or o.get("order_type", "limit"),
        limit_price=_d(o["limit_price"]) if o.get("limit_price") else None,
        status=_STATUS_MAP.get(raw, "accepted"), raw_status=raw,
        filled_qty=_d(o.get("filled_qty")), filled_avg_price=_d(o["filled_avg_price"]) if o.get("filled_avg_price") else None,
        submitted_at=_ts(o.get("submitted_at")), filled_at=_ts(o.get("filled_at")),
        time_in_force=o.get("time_in_force", "day"))


class AlpacaPaperBroker:
    def __init__(self, settings: Settings, client: httpx.Client | None = None, max_retries: int = 3):
        assert_paper_only(settings)  # defence in depth: refuse again at construction
        if not (settings.alpaca_key_id and settings.alpaca_secret_key):
            raise BrokerError("Alpaca paper credentials not configured")
        self.s = settings
        self.max_retries = max_retries
        self._http = client or httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0))
        self._headers = {"APCA-API-KEY-ID": settings.alpaca_key_id, "APCA-API-SECRET-KEY": settings.alpaca_secret_key}

    # ---------------------------------------------------------------- transport
    def _req(self, method: str, base: str, path: str, *, params=None, json=None, retry_safe: bool = True):
        url = f"{base}{path}"
        attempts = self.max_retries if retry_safe else 1
        last: Exception | None = None
        for i in range(attempts):
            try:
                r = self._http.request(method, url, headers=self._headers, params=params, json=json)
            except (httpx.TimeoutException, httpx.NetworkError) as ex:
                last = ex
                if not retry_safe:
                    raise BrokerTimeout(f"{method} {path}: outcome unknown ({type(ex).__name__})") from ex
                time.sleep(min(8, 0.5 * 2 ** i) + random.random() * 0.25)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                last = BrokerUnavailable(f"{method} {path}: HTTP {r.status_code}")
                if not retry_safe:
                    # a 5xx on a write may or may not have been applied
                    raise BrokerTimeout(f"{method} {path}: HTTP {r.status_code}; outcome unknown")
                ra = r.headers.get("retry-after")
                time.sleep(float(ra) if ra and ra.replace('.', '', 1).isdigit() else min(8, 0.5 * 2 ** i) + random.random() * 0.25)
                continue
            if r.status_code == 404:
                return None
            if r.status_code >= 400:
                raise BrokerError(f"{method} {path}: HTTP {r.status_code} {r.text[:300]}")
            return r.json() if r.content else None
        if isinstance(last, BrokerUnavailable):
            raise last
        raise BrokerUnavailable(f"{method} {path}: unreachable after {attempts} attempts ({type(last).__name__})")

    def _t(self, method, path, **kw):
        return self._req(method, self.s.alpaca_base_url, "/v2" + path, **kw)

    def _data(self, path, **kw):
        return self._req("GET", self.s.alpaca_data_url, path, **kw)

    # ---------------------------------------------------------------- account
    def get_account(self) -> Account:
        a = self._t("GET", "/account")
        if a is None:
            raise BrokerError("account not found")
        return Account(cash=_d(a["cash"]), equity=_d(a["equity"]), buying_power=_d(a.get("buying_power")),
                       long_market_value=_d(a.get("long_market_value")), last_equity=_d(a.get("last_equity")) or None,
                       status=a.get("status", ""), trading_blocked=bool(a.get("trading_blocked") or a.get("account_blocked")),
                       account_ref=("…" + str(a.get("account_number", ""))[-4:]))

    def identity(self) -> dict:
        a = self.get_account()
        return {"base_url": self.s.alpaca_base_url, "paper": True, "status": a.status, "account_ref": a.account_ref,
                "equity": str(a.equity), "cash": str(a.cash)}

    def get_clock(self) -> MarketClock:
        c = self._t("GET", "/clock")
        return MarketClock(is_open=bool(c["is_open"]), timestamp=_ts(c["timestamp"]), next_open=_ts(c.get("next_open")),
                           next_close=_ts(c.get("next_close")))

    def list_positions(self) -> list[BrokerPosition]:
        return [BrokerPosition(symbol=p["symbol"], qty=_d(p["qty"]), avg_entry_price=_d(p["avg_entry_price"]),
                               market_value=_d(p["market_value"]), current_price=_d(p.get("current_price")),
                               unrealized_pl=_d(p.get("unrealized_pl"))) for p in (self._t("GET", "/positions") or [])]

    # ---------------------------------------------------------------- orders
    def list_orders(self, status: str = "all", after: datetime | None = None, limit: int = 500) -> list[BrokerOrder]:
        params = {"status": status, "limit": min(limit, 500), "direction": "desc"}
        if after:
            params["after"] = after.astimezone(timezone.utc).isoformat()
        return [normalize_order(o) for o in (self._t("GET", "/orders", params=params) or [])]

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrder | None:
        o = self._t("GET", "/orders:by_client_order_id", params={"client_order_id": client_order_id})
        return normalize_order(o) if o else None

    def get_order(self, order_id: str) -> BrokerOrder | None:
        o = self._t("GET", f"/orders/{order_id}")
        return normalize_order(o) if o else None

    def submit_order(self, *, symbol, side, qty, order_type, limit_price, time_in_force, client_order_id) -> BrokerOrder:
        body = {"symbol": symbol, "side": side, "type": order_type, "time_in_force": time_in_force,
                "qty": format(Decimal(qty), "f"), "client_order_id": client_order_id}
        if order_type == "limit":
            if limit_price is None:
                raise BrokerError("limit order needs limit_price")
            body["limit_price"] = format(Decimal(limit_price).quantize(Decimal("0.01")), "f")
        # retry_safe=False: a write must never be blindly retried; ambiguity surfaces as BrokerTimeout.
        o = self._t("POST", "/orders", json=body, retry_safe=False)
        return normalize_order(o)

    def cancel_order(self, order_id: str) -> None:
        self._t("DELETE", f"/orders/{order_id}", retry_safe=False)

    def list_fills(self, after: datetime | None = None) -> list[BrokerFill]:
        params = {"direction": "desc", "page_size": 100}
        if after:
            params["after"] = after.astimezone(timezone.utc).isoformat()
        out = []
        for a in (self._t("GET", "/account/activities/FILL", params=params) or []):
            out.append(BrokerFill(execution_id=a["id"], order_id=a.get("order_id", ""), symbol=a["symbol"], side=a["side"],
                                  qty=_d(a["qty"]), price=_d(a["price"]), at=_ts(a["transaction_time"])))
        return out

    # ---------------------------------------------------------------- assets & data
    def get_asset(self, symbol: str) -> Asset | None:
        a = self._t("GET", f"/assets/{symbol}")
        return None if not a else Asset(symbol=a["symbol"], tradable=bool(a.get("tradable")), status=a.get("status", ""),
                                        name=a.get("name", ""), exchange=a.get("exchange", ""), fractionable=bool(a.get("fractionable")))

    def list_assets(self) -> list[Asset]:
        rows = self._t("GET", "/assets", params={"status": "active", "asset_class": "us_equity"}) or []
        return [Asset(symbol=a["symbol"], tradable=bool(a.get("tradable")), status=a.get("status", ""), name=a.get("name", ""),
                      exchange=a.get("exchange", ""), fractionable=bool(a.get("fractionable"))) for a in rows]

    def get_quote(self, symbol: str) -> Quote:
        feed = getattr(self.s, "market_data_feed", "iex")
        snap = self._data(f"/v2/stocks/{symbol}/snapshot", params={"feed": feed})
        if not snap or "latestQuote" not in snap:
            raise BrokerError(f"no quote for {symbol}")
        q = snap["latestQuote"]
        prev = snap.get("prevDailyBar") or {}
        daily = snap.get("dailyBar") or {}
        return Quote(symbol=symbol, bid=_d(q.get("bp")), ask=_d(q.get("ap")), at=_ts(q.get("t")),
                     prev_close=_d(prev.get("c")) or None, last=_d((snap.get("latestTrade") or {}).get("p")) or None,
                     day_volume=_d(daily.get("v")) or None)

    def get_bars(self, symbol: str, start: datetime, end: datetime, timeframe: str = "5Min") -> list[tuple[datetime, Decimal]]:
        """(bar start time, close) pairs, oldest first, from Alpaca's own market data. One page (up to 1000 bars) is enough for the pilot."""
        feed = getattr(self.s, "market_data_feed", "iex")
        r = self._data("/v2/stocks/bars", params={"symbols": symbol, "timeframe": timeframe, "feed": feed, "limit": 1000, "adjustment": "raw", "sort": "asc",
                                                  "start": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                                  "end": end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
        out = []
        for b in ((r or {}).get("bars") or {}).get(symbol) or []:
            ts = _ts(b.get("t"))
            if ts is not None and b.get("c") is not None:
                out.append((ts, _d(b["c"])))
        return out

    def get_avg_dollar_volume(self, symbol: str, days: int = 20) -> Decimal | None:
        feed = getattr(self.s, "market_data_feed", "iex")
        r = self._data("/v2/stocks/bars", params={"symbols": symbol, "timeframe": "1Day", "limit": days, "feed": feed})
        bars = ((r or {}).get("bars") or {}).get(symbol) or []
        if not bars:
            return None
        return sum((_d(b["v"]) * _d(b["c"]) for b in bars), ZERO) / len(bars)
