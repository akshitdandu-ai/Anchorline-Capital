"""Typed, versioned pilot policy. HARD_* constants are immutable: no email/config can relax them."""
from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

# ---- Immutable safety boundary (brief + safety constitution). Not policy fields. ----
HARD_MAX_POSITION_PCT = Decimal("10")      # brief: no stock > 10% of portfolio
HARD_MAX_HOLDING_SESSIONS = 3              # brief: sell within three trading days
HARD_MIN_CASH_RESERVE_PCT = Decimal("1")   # cash must never be exhausted
HARD_MAX_CASH_RESERVE_PCT = Decimal("60")
BRIEF_WINDOW = (date(2026, 12, 14), date(2026, 12, 18))          # the original brief's nominal window (reference only)
# Owner decision 16 Dec 2026 (follows the reference build): submission deadline moved, pilot runs 16-23 Dec (six US trading days:
# 16,17,18,21,22,23; 19-20 Dec is a weekend). ALLOWED_WINDOW is the immutable envelope no email may widen.
PILOT_WINDOW = (date(2026, 12, 16), date(2026, 12, 23))
ALLOWED_WINDOW = (date(2026, 12, 14), date(2026, 12, 23))


class Policy(BaseModel):
    """Everything here is amendable only through validated, authenticated changes."""
    model_config = {"extra": "forbid"}

    # sizing / exposure
    max_position_pct: Decimal = Decimal("10")
    target_position_pct: Decimal = Decimal("8")
    cash_reserve_pct: Decimal = Decimal("15")      # reference build: 15% cash floor (stricter than the brief; hard minimum stays 1%)
    max_open_positions: int = 10                    # reference build: 10 at once (spreads the risk)
    max_new_positions_per_day: int = 8              # reference build: leaves cash for later days
    trim_above_pct: Decimal = Decimal("9.5")        # reference build: a position that grows past 9.5% is trimmed back to target (hard cap stays 10%)
    max_total_exposure_pct: Decimal = Decimal("85")
    base_position_pct: Decimal = Decimal("5.5")     # size = base x (0.5 + conviction) x (0.5 + source trust), capped by target/max
    min_source_trust: Decimal = Decimal("0.35")     # a source that keeps being wrong (after >=3 observations) cannot cause a trade
    sector_cap_pct: Decimal = Decimal("25")
    slippage_buffer_bps: Decimal = Decimal("30")
    risk_per_trade_pct: Decimal = Decimal("0.5")    # equity at risk if stop is hit
    # halts
    daily_loss_halt_pct: Decimal = Decimal("2")
    drawdown_halt_pct: Decimal = Decimal("5")
    # holding / exits
    max_holding_sessions: int = 2          # reference build: 2 trading days (brief allows 3, the immutable HARD limit)
    no_weekend_hold: bool = True            # a position is never held across a weekend/holiday gap: it is sold in the session before it
    stop_loss_pct: Decimal = Decimal("4")
    take_profit_pct: Decimal = Decimal("6")
    liquidation_start_minutes_before_close: int = 60
    market_exit_minutes_before_close: int = 15
    entry_cutoff_minutes_before_close: int = 45
    entry_delay_minutes_after_open: int = 10        # reference build: no entries in the first 10 minutes
    entry_order_ttl_minutes: int = 10               # cancel unfilled entry orders after this long
    exit_order_ttl_minutes: int = 3                 # re-price unfilled exit orders after this long
    # signal quality
    min_score: Decimal = Decimal("0.60")   # UNCALIBRATED judgement: score = weighted components x source multiplier x freshness; tune only with outcome data
    min_source_multiplier: Decimal = Decimal("0")   # "minimum source reliability" threshold
    event_max_age_hours: int = 24
    news_max_age_premarket_hours: int = 18   # a story older than this before/after the session is not used
    news_max_age_intraday_hours: int = 2     # ...or this during market hours
    max_gap_pct: Decimal = Decimal("6")
    max_spread_bps: Decimal = Decimal("40")
    min_price: Decimal = Decimal("5")              # reference build: no stocks under $5 (hard to sell quickly)
    exclude_takeover_targets: bool = True           # reference build: a target's price jumps at once, so little is left to gain
    min_avg_dollar_volume: Decimal = Decimal("1000000")   # measured on the configured data feed; IEX covers only a few % of consolidated volume (raise to ~20M on SIP)
    stale_quote_seconds: int = 30
    # scope
    blocked_tickers: list[str] = Field(default_factory=list)
    excluded_sectors: list[str] = Field(default_factory=list)
    allowed_sources: list[str] | None = None        # None = all registered sources
    pilot_start: date = PILOT_WINDOW[0]
    pilot_end: date = PILOT_WINDOW[1]
    # ranking weights (sum normalised at use)
    weights: dict[str, Decimal] = Field(default_factory=lambda: {
        "evidence": Decimal("0.25"), "materiality": Decimal("0.25"), "surprise": Decimal("0.20"),
        "confirmation": Decimal("0.15"), "liquidity": Decimal("0.15")})

    @field_validator("blocked_tickers")
    @classmethod
    def _up(cls, v):
        return sorted({t.strip().upper() for t in v if t.strip()})

    @field_validator("excluded_sectors")
    @classmethod
    def _sec(cls, v):
        return sorted({t.strip().lower() for t in v if t.strip()})

    @model_validator(mode="after")
    def _bounds(self):
        errs = validate_bounds(self)
        if errs:
            raise ValueError("; ".join(errs))
        return self


def validate_bounds(p: Policy) -> list[str]:
    e: list[str] = []
    if not (Decimal("0") < p.max_position_pct <= HARD_MAX_POSITION_PCT):
        e.append(f"max_position_pct must be in (0, {HARD_MAX_POSITION_PCT}]")
    if not (Decimal("0") < p.target_position_pct <= p.max_position_pct):
        e.append("target_position_pct must be in (0, max_position_pct]")
    if not (HARD_MIN_CASH_RESERVE_PCT <= p.cash_reserve_pct <= HARD_MAX_CASH_RESERVE_PCT):
        e.append(f"cash_reserve_pct must be in [{HARD_MIN_CASH_RESERVE_PCT}, {HARD_MAX_CASH_RESERVE_PCT}]")
    if not (1 <= p.max_open_positions <= 20):
        e.append("max_open_positions must be 1..20")
    if not (1 <= p.max_new_positions_per_day <= 20):
        e.append("max_new_positions_per_day must be 1..20")
    if not (Decimal("0") < p.trim_above_pct <= HARD_MAX_POSITION_PCT):
        e.append(f"trim_above_pct must be in (0, {HARD_MAX_POSITION_PCT}]")
    if p.min_price < 0:
        e.append("min_price must be >= 0")
    if not (1 <= p.max_holding_sessions <= HARD_MAX_HOLDING_SESSIONS):
        e.append(f"max_holding_sessions must be 1..{HARD_MAX_HOLDING_SESSIONS}")
    if not (Decimal("0") < p.max_total_exposure_pct <= Decimal("100") - p.cash_reserve_pct):
        e.append("max_total_exposure_pct must be in (0, 100 - cash_reserve_pct]")
    if not (Decimal("0") < p.sector_cap_pct <= Decimal("100")):
        e.append("sector_cap_pct must be in (0,100]")
    if not (Decimal("0") < p.daily_loss_halt_pct <= Decimal("20")):
        e.append("daily_loss_halt_pct must be in (0,20]")
    if not (Decimal("0") < p.drawdown_halt_pct <= Decimal("50")):
        e.append("drawdown_halt_pct must be in (0,50]")
    if not (Decimal("0") <= p.min_score <= Decimal("1")):
        e.append("min_score must be in [0,1]")
    if not (Decimal("0") <= p.min_source_multiplier <= Decimal("1.2")):
        e.append("min_source_multiplier must be in [0,1.2]")
    if p.pilot_end < p.pilot_start:
        e.append("pilot_end before pilot_start")
    if p.pilot_start < ALLOWED_WINDOW[0] or p.pilot_end > ALLOWED_WINDOW[1]:
        e.append(f"pilot dates must stay inside the allowed window {ALLOWED_WINDOW[0]}..{ALLOWED_WINDOW[1]} (needs clarification to extend)")
    if p.liquidation_start_minutes_before_close < p.market_exit_minutes_before_close:
        e.append("liquidation window must start before market-exit escalation")
    if sum(p.weights.values()) <= 0:
        e.append("weights must sum > 0")
    return e


def policy_to_json(p: Policy) -> dict[str, Any]:
    return json.loads(p.model_dump_json())


def policy_hash(values: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()


def diff_policies(old: dict[str, Any], new: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {k: {"old": old.get(k), "new": new.get(k)} for k in sorted(set(old) | set(new)) if old.get(k) != new.get(k)}


# Fields an authenticated email may touch (allowlist). Everything else is refused.
AMENDABLE_FIELDS = {
    "max_position_pct", "target_position_pct", "cash_reserve_pct", "max_open_positions",
    "max_total_exposure_pct", "sector_cap_pct", "daily_loss_halt_pct", "drawdown_halt_pct",
    "stop_loss_pct", "take_profit_pct", "max_holding_sessions", "min_score", "min_source_multiplier",
    "blocked_tickers", "excluded_sectors", "allowed_sources", "pilot_start", "pilot_end",
    "entry_cutoff_minutes_before_close", "max_new_positions_per_day", "trim_above_pct", "min_price", "exclude_takeover_targets",
}


def apply_changes(current: Policy, changes: dict[str, Any], *, operator: bool = False) -> tuple[Policy | None, list[str]]:
    """Return (new_policy, errors). Never raises; refuses non-allowlisted fields and invalid values.
    operator=True (operator configuration, never an email) may also set the few non-email fields, but is validated exactly the same."""
    bad = [k for k in changes if k not in AMENDABLE_FIELDS and not (operator and k in Policy.model_fields)]
    if bad:
        return None, [f"field not amendable: {k}" for k in bad]
    data = current.model_dump()
    data.update(changes)
    # lowering max_position_pct pulls the target down with it
    if "max_position_pct" in changes and "target_position_pct" not in changes:
        data["target_position_pct"] = min(Decimal(str(data["target_position_pct"])), Decimal(str(changes["max_position_pct"])))
    try:
        return Policy(**data), []
    except Exception as ex:  # pydantic ValidationError
        msgs = []
        for er in getattr(ex, "errors", lambda: [])():
            msgs.append(str(er.get("msg", er)).replace("Value error, ", ""))
        return None, msgs or [str(ex)]
