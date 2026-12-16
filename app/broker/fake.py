"""In-memory SIMULATED broker for tests/dev. Never used when APP_ENV=production (see service wiring).
Everything it produces is synthetic and must never be presented as real Alpaca activity."""
from __future__ import annotations

import itertools
from datetime import datetime, timezone
from decimal import Decimal

from ..money import ZERO
from .base import (Account, Asset, BrokerError, BrokerFill, BrokerOrder, BrokerPosition, BrokerTimeout,
                   BrokerUnavailable, MarketClock, Quote, ACTIVE_STATUSES)

D = Decimal


class FakeBroker:
    SIMULATED = True

    def __init__(self, cash: Decimal = D("100000"), now: datetime | None = None):
        self.cash = cash
        self.now = now or datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)
        self.prices: dict[str, tuple[Decimal, Decimal]] = {}   # symbol -> (bid, ask)
        self.prev_close: dict[str, Decimal] = {}
        self.adv: dict[str, Decimal] = {}
        self.assets: dict[str, Asset] = {}
        self.positions: dict[str, list] = {}     # symbol -> [qty, avg]
        self.orders: dict[str, BrokerOrder] = {}
        self.fills: list[BrokerFill] = []
        self.quote_age_s = 0
        self.bars: dict[str, list[tuple[datetime, Decimal]]] = {}   # symbol -> [(bar start, close)]
        self.is_open = True
        self.margin_multiplier = D("4")
        self.last_equity: Decimal | None = None
        self.halted: set[str] = set()
        self.outage = False
        self.fail_next_submit: str | None = None   # "timeout_before_accept" | "timeout_after_accept" | "reject"
        self.submit_calls = 0
        self._seq = itertools.count(1)

    # ---- test helpers
    def add_asset(self, symbol: str, bid, ask, tradable=True, prev_close=None, adv="50000000"):
        self.prices[symbol] = (D(str(bid)), D(str(ask)))
        self.prev_close[symbol] = D(str(prev_close if prev_close is not None else bid))
        self.adv[symbol] = D(str(adv))
        self.assets[symbol] = Asset(symbol=symbol, tradable=tradable, status="active", name=symbol, exchange="NASDAQ")

    def set_price(self, symbol: str, bid, ask):
        self.prices[symbol] = (D(str(bid)), D(str(ask)))

    def _mark(self, symbol):
        b, a = self.prices.get(symbol, (ZERO, ZERO))
        return (b + a) / 2

    def seed_position(self, symbol, qty, avg):
        self.positions[symbol] = [D(str(qty)), D(str(avg))]
        self.cash -= D(str(qty)) * D(str(avg))

    def fill_order(self, order_id: str, qty: Decimal | None = None, price: Decimal | None = None):
        o = self.orders[order_id]
        if o.status not in ACTIVE_STATUSES:
            return
        remaining = o.qty - o.filled_qty
        q = min(remaining, D(str(qty))) if qty is not None else remaining
        if q <= 0:
            return
        b, a = self.prices[o.symbol]
        px = D(str(price)) if price is not None else (a if o.side == "buy" else b)
        if o.limit_price is not None:
            px = min(px, o.limit_price) if o.side == "buy" else max(px, o.limit_price)
        prev_val = (o.filled_avg_price or ZERO) * o.filled_qty
        o.filled_qty += q
        o.filled_avg_price = (prev_val + px * q) / o.filled_qty
        o.status = "filled" if o.filled_qty >= o.qty else "partially_filled"
        o.raw_status = o.status
        if o.status == "filled":
            o.filled_at = self.now
        pos = self.positions.setdefault(o.symbol, [ZERO, ZERO])
        if o.side == "buy":
            pos[1] = (pos[0] * pos[1] + q * px) / (pos[0] + q)
            pos[0] += q
            self.cash -= q * px
        else:
            pos[0] -= q
            self.cash += q * px
            if pos[0] <= 0:
                del self.positions[o.symbol]
        self.fills.append(BrokerFill(execution_id=f"exec-{next(self._seq)}", order_id=o.id, symbol=o.symbol, side=o.side,
                                     qty=q, price=px, at=self.now))

    def auto_fill_marketable(self):
        for o in list(self.orders.values()):
            if o.status in ACTIVE_STATUSES and o.symbol not in self.halted:
                b, a = self.prices[o.symbol]
                if o.order_type == "market" or (o.side == "buy" and o.limit_price >= a) or (o.side == "sell" and o.limit_price <= b):
                    self.fill_order(o.id)

    # ---- Broker interface
    def _check_up(self):
        if self.outage:
            raise BrokerUnavailable("simulated outage")

    def get_account(self) -> Account:
        self._check_up()
        lmv = sum((p[0] * self._mark(s) for s, p in self.positions.items()), ZERO)
        eq = self.cash + lmv
        return Account(cash=self.cash, equity=eq, buying_power=eq * self.margin_multiplier, long_market_value=lmv,
                       last_equity=self.last_equity, account_ref="…SIM1")

    def identity(self) -> dict:
        return {"base_url": "SIMULATED", "paper": True, "status": "SIMULATED", "account_ref": "…SIM1"}

    def get_clock(self) -> MarketClock:
        self._check_up()
        return MarketClock(is_open=self.is_open, timestamp=self.now)

    def list_positions(self):
        self._check_up()
        return [BrokerPosition(symbol=s, qty=p[0], avg_entry_price=p[1], market_value=p[0] * self._mark(s),
                               current_price=self._mark(s), unrealized_pl=(self._mark(s) - p[1]) * p[0])
                for s, p in self.positions.items()]

    def list_orders(self, status="all", after=None, limit=500):
        self._check_up()
        out = list(self.orders.values())
        if status == "open":
            out = [o for o in out if o.status in ACTIVE_STATUSES]
        return out

    def get_order_by_client_id(self, client_order_id):
        self._check_up()
        return next((o for o in self.orders.values() if o.client_order_id == client_order_id), None)

    def get_order(self, order_id):
        self._check_up()
        return self.orders.get(order_id)

    def submit_order(self, *, symbol, side, qty, order_type, limit_price, time_in_force, client_order_id):
        self._check_up()
        self.submit_calls += 1
        mode, self.fail_next_submit = self.fail_next_submit, None
        if mode == "timeout_before_accept":
            raise BrokerTimeout("simulated timeout before broker accepted")
        if mode == "reject":
            raise BrokerError("simulated rejection (insufficient buying power)")
        if any(o.client_order_id == client_order_id for o in self.orders.values()):
            raise BrokerError("client_order_id must be unique")  # Alpaca returns 422
        if symbol in self.halted:
            raise BrokerError("asset halted")
        o = BrokerOrder(id=f"ord-{next(self._seq)}", client_order_id=client_order_id, symbol=symbol, side=side, qty=D(str(qty)),
                        order_type=order_type, limit_price=D(str(limit_price)) if limit_price is not None else None,
                        status="accepted", raw_status="new", submitted_at=self.now, time_in_force=time_in_force)
        self.orders[o.id] = o
        if mode == "timeout_after_accept":
            raise BrokerTimeout("simulated timeout AFTER broker accepted the order")
        return o

    def cancel_order(self, order_id):
        self._check_up()
        o = self.orders.get(order_id)
        if o and o.status in ACTIVE_STATUSES:
            o.status, o.raw_status = "canceled", "canceled"

    def list_fills(self, after=None):
        self._check_up()
        return list(self.fills)

    def get_bars(self, symbol, start, end, timeframe="5Min"):
        self._check_up()
        return [(t, c) for t, c in self.bars.get(symbol, []) if start <= t <= end]

    def get_quote(self, symbol):
        self._check_up()
        if symbol not in self.prices:
            raise BrokerError("no quote")
        b, a = self.prices[symbol]
        from datetime import timedelta
        return Quote(symbol=symbol, bid=b, ask=a, at=self.now - timedelta(seconds=self.quote_age_s),
                     prev_close=self.prev_close.get(symbol), last=(a + b) / 2)

    def get_avg_dollar_volume(self, symbol, days=20):
        return self.adv.get(symbol)

    def get_asset(self, symbol):
        return self.assets.get(symbol)

    def list_assets(self):
        return list(self.assets.values())
