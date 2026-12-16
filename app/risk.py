"""Deterministic risk engine. Pure functions: no I/O, no LLM. The LLM can never override anything here.

Sizing: budget = min(target%*E - exposure, cap%*E - exposure, C - reserved - cash_buffer - slippage,
                     total-exposure headroom, sector headroom, risk-budget size). Cash C is ACTUAL cash,
never margin buying power.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from .money import D, ZERO, floor_qty
from .policy import HARD_MAX_POSITION_PCT, HARD_MIN_CASH_RESERVE_PCT, Policy

PCT = Decimal("100")


@dataclass
class PortfolioState:
    equity: Decimal
    cash: Decimal                      # actual cash (NOT buying power)
    buying_power: Decimal = ZERO       # informational only; never used for sizing
    exposure_by_ticker: dict[str, Decimal] = field(default_factory=dict)  # positions + pending buys (worst-case)
    reserved_buys: Decimal = ZERO      # outstanding/pending buy notional not yet reflected in cash
    sector_exposure: dict[str, Decimal] = field(default_factory=dict)
    active_lifecycles: int = 0         # open + pending entries
    prev_close_equity: Decimal | None = None
    high_water_equity: Decimal | None = None

    @property
    def total_exposure(self) -> Decimal:
        return sum(self.exposure_by_ticker.values(), ZERO)


@dataclass
class SizeDecision:
    approved: bool
    qty: Decimal = ZERO
    notional: Decimal = ZERO
    reasons: list[str] = field(default_factory=list)
    budget: dict[str, str] = field(default_factory=dict)


def effective_cap_pct(policy: Policy) -> Decimal:
    return min(policy.max_position_pct, HARD_MAX_POSITION_PCT)


def halt_reasons(state: PortfolioState, policy: Policy) -> list[str]:
    """Entry-halt conditions. These never block exits."""
    r: list[str] = []
    if state.equity <= 0:
        r.append("non-positive equity")
        return r
    if state.cash < 0:
        r.append("negative cash")
    if state.prev_close_equity and state.prev_close_equity > 0:
        loss = (state.prev_close_equity - state.equity) / state.prev_close_equity * PCT
        if loss >= policy.daily_loss_halt_pct:
            r.append(f"daily loss {loss:.2f}% >= halt {policy.daily_loss_halt_pct}%")
    if state.high_water_equity and state.high_water_equity > 0:
        dd = (state.high_water_equity - state.equity) / state.high_water_equity * PCT
        if dd >= policy.drawdown_halt_pct:
            r.append(f"drawdown {dd:.2f}% >= halt {policy.drawdown_halt_pct}%")
    reserve = state.equity * policy.cash_reserve_pct / PCT
    if state.cash - state.reserved_buys < reserve:
        r.append("cash reserve threatened")
    return r


def size_buy(state: PortfolioState, policy: Policy, ticker: str, sector: str | None,
             limit_price: Decimal, score: Decimal, stop_pct: Decimal | None = None,
             conviction: Decimal | None = None, trust: Decimal | None = None) -> SizeDecision:
    d = SizeDecision(False)
    E, C = state.equity, state.cash
    if E <= 0 or limit_price <= 0:
        d.reasons.append("invalid equity or price")
        return d
    existing = state.exposure_by_ticker.get(ticker.upper(), ZERO)
    cap = effective_cap_pct(policy)
    target = min(policy.target_position_pct, cap)
    b_target = target * E / PCT - existing
    b_cap = cap * E / PCT - existing
    cash_buffer = max(policy.cash_reserve_pct, HARD_MIN_CASH_RESERVE_PCT) * E / PCT
    b_cash_gross = C - state.reserved_buys - cash_buffer
    slip = policy.slippage_buffer_bps / Decimal(10000)
    b_cash = b_cash_gross / (Decimal(1) + slip)
    b_total = policy.max_total_exposure_pct * E / PCT - state.total_exposure
    b_sector = None
    if sector:
        b_sector = policy.sector_cap_pct * E / PCT - state.sector_exposure.get(sector.lower(), ZERO)
    stop = stop_pct if stop_pct is not None else policy.stop_loss_pct
    b_risk = (policy.risk_per_trade_pct * E / PCT) / (stop / PCT) if stop > 0 else None
    # confidence scaling in [0.5, 1.0] above threshold
    span = Decimal(1) - policy.min_score
    scale = Decimal("0.5") + Decimal("0.5") * max(ZERO, min(Decimal(1), (score - policy.min_score) / span)) if span > 0 else Decimal(1)
    b_scaled = b_target * scale
    if conviction is not None and trust is not None:     # reference-build sizing: base x (0.5 + conviction) x (0.5 + trust); target/cap still bind below
        b_scaled = policy.base_position_pct * (Decimal("0.5") + max(ZERO, min(Decimal(1), conviction))) * (Decimal("0.5") + max(ZERO, min(Decimal(1), trust))) * E / PCT - existing

    terms = {"target": b_target, "hard_cap": b_cap, "cash": b_cash, "total_exposure": b_total,
             "risk_budget": b_risk, "score_scaled_target": b_scaled}
    if b_sector is not None:
        terms["sector"] = b_sector
    d.budget = {k: format(v.quantize(Decimal("0.01")), "f") for k, v in terms.items() if v is not None}
    budget = min(v for v in terms.values() if v is not None)
    if budget <= 0:
        binding = min((k for k, v in terms.items() if v is not None), key=lambda k: terms[k])
        d.reasons.append(f"no positive budget (binding constraint: {binding})")
        return d
    qty = floor_qty(budget / limit_price)
    if qty < 1:
        d.reasons.append("budget below one share at limit price")
        return d
    # final independent re-check against worst-case post-trade exposure
    notional = qty * limit_price
    if existing + notional > cap * E / PCT + Decimal("0.0001"):
        d.reasons.append("post-trade exposure would exceed hard cap")
        return d
    if notional * (Decimal(1) + slip) > C - state.reserved_buys - cash_buffer + Decimal("0.0001"):
        d.reasons.append("post-trade cash would breach reserve")
        return d
    d.approved, d.qty, d.notional = True, qty, notional
    return d


def entry_gate(state: PortfolioState, policy: Policy, ticker: str, sector: str | None, *, has_active_lifecycle: bool,
               event_already_traded: bool, minutes_since_open: float | None, minutes_to_close: float | None,
               session_in_pilot: bool, quote_age_s: float | None, spread_bps: Decimal | None,
               gap_pct: Decimal | None, avg_dollar_volume: Decimal | None, tradable: bool) -> list[str]:
    r = halt_reasons(state, policy)
    t = ticker.upper()
    if not session_in_pilot:
        r.append("outside pilot window")
    if minutes_since_open is None or minutes_to_close is None:
        r.append("market closed")
    else:
        if minutes_since_open < policy.entry_delay_minutes_after_open:
            r.append("within post-open settling delay")
        if minutes_to_close <= policy.entry_cutoff_minutes_before_close:
            r.append("past entry cutoff")
    if not tradable:
        r.append("asset not tradable/unsupported")
    if t in policy.blocked_tickers:
        r.append("ticker blocked by policy")
    if sector and sector.lower() in policy.excluded_sectors:
        r.append("sector excluded by policy")
    if has_active_lifecycle:
        r.append("active lifecycle already exists for ticker (no averaging/reopening)")
    if event_already_traded:
        r.append("event already traded")
    if state.active_lifecycles >= policy.max_open_positions:
        r.append("max open positions reached")
    if quote_age_s is None or quote_age_s > policy.stale_quote_seconds:
        r.append("stale or missing quote")
    if spread_bps is None or spread_bps > policy.max_spread_bps:
        r.append("spread too wide or unknown")
    if gap_pct is not None and abs(gap_pct) > policy.max_gap_pct:
        r.append("price gap too large (chasing)")
    if avg_dollar_volume is None or avg_dollar_volume < policy.min_avg_dollar_volume:
        r.append("insufficient liquidity")
    return r


def corrective_sell_qty(position_qty: Decimal, price: Decimal, state: PortfolioState, policy: Policy) -> Decimal:
    """If position value exceeds the hard cap (price drift / policy cut), shares to sell to return to target."""
    if price <= 0 or state.equity <= 0:
        return ZERO
    value = position_qty * price
    cap_v = effective_cap_pct(policy) * state.equity / PCT
    if value <= cap_v:
        return ZERO
    target_v = min(policy.target_position_pct, effective_cap_pct(policy)) * state.equity / PCT
    excess = value - target_v
    return min(position_qty, floor_qty(excess / price) + (Decimal(1) if (excess % price) > 0 else ZERO))
