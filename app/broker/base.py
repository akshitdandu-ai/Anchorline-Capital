"""Broker interface + normalized types. The rest of the system talks ONLY to this interface."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Protocol

ACTIVE_STATUSES = {"accepted", "partially_filled"}
TERMINAL_STATUSES = {"filled", "canceled", "expired", "rejected"}


class BrokerError(RuntimeError):
    """Definite failure (request rejected / bad response)."""


class BrokerTimeout(BrokerError):
    """Outcome UNKNOWN (timeout / connection dropped). Callers must reconcile by client_order_id, never blindly retry."""


class BrokerUnavailable(BrokerError):
    """Broker outage (5xx/connection). Entries halt; exits keep trying."""


@dataclass
class Account:
    cash: Decimal
    equity: Decimal
    buying_power: Decimal
    long_market_value: Decimal
    last_equity: Decimal | None = None        # prior session close equity per broker
    status: str = "ACTIVE"
    trading_blocked: bool = False
    account_ref: str = ""                      # masked identifier, never the key


@dataclass
class BrokerPosition:
    symbol: str
    qty: Decimal
    avg_entry_price: Decimal
    market_value: Decimal
    current_price: Decimal
    unrealized_pl: Decimal = Decimal("0")


@dataclass
class BrokerOrder:
    id: str
    client_order_id: str
    symbol: str
    side: str
    qty: Decimal
    order_type: str
    limit_price: Decimal | None
    status: str                      # normalized
    raw_status: str
    filled_qty: Decimal = Decimal("0")
    filled_avg_price: Decimal | None = None
    submitted_at: datetime | None = None
    filled_at: datetime | None = None
    time_in_force: str = "day"


@dataclass
class BrokerFill:
    execution_id: str
    order_id: str
    symbol: str
    side: str
    qty: Decimal
    price: Decimal
    at: datetime


@dataclass
class Quote:
    symbol: str
    bid: Decimal
    ask: Decimal
    at: datetime
    prev_close: Decimal | None = None
    last: Decimal | None = None
    day_volume: Decimal | None = None

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / 2

    @property
    def spread_bps(self) -> Decimal | None:
        if self.bid <= 0 or self.ask <= 0 or self.ask < self.bid:
            return None
        return (self.ask - self.bid) / self.mid * Decimal(10000)


@dataclass
class Asset:
    symbol: str
    tradable: bool
    status: str
    name: str = ""
    exchange: str = ""
    fractionable: bool = False


@dataclass
class MarketClock:
    is_open: bool
    timestamp: datetime
    next_open: datetime | None = None
    next_close: datetime | None = None


class Broker(Protocol):
    def get_account(self) -> Account: ...
    def get_clock(self) -> MarketClock: ...
    def list_positions(self) -> list[BrokerPosition]: ...
    def list_orders(self, status: str = "all", after: datetime | None = None, limit: int = 500) -> list[BrokerOrder]: ...
    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrder | None: ...
    def get_order(self, order_id: str) -> BrokerOrder | None: ...
    def submit_order(self, *, symbol: str, side: str, qty: Decimal, order_type: str, limit_price: Decimal | None,
                     time_in_force: str, client_order_id: str) -> BrokerOrder: ...
    def cancel_order(self, order_id: str) -> None: ...
    def list_fills(self, after: datetime | None = None) -> list[BrokerFill]: ...
    def get_quote(self, symbol: str) -> Quote: ...
    def get_avg_dollar_volume(self, symbol: str, days: int = 20) -> Decimal | None: ...
    def get_bars(self, symbol: str, start: datetime, end: datetime, timeframe: str = "5Min") -> list[tuple[datetime, Decimal]]: ...
    def get_asset(self, symbol: str) -> Asset | None: ...
    def list_assets(self) -> list[Asset]: ...
    def identity(self) -> dict: ...
