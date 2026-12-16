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
               gap_pct: Decimal | None, avg_dollar_volume: Decimal | None, tradable: bool,
               price: Decimal | None = None, new_today: int = 0, takeover_target: bool = False) -> list[str]:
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
    if new_today >= policy.max_new_positions_per_day:
        r.append("max new positions for today reached")
    if price is not None and price < policy.min_price:
        r.append(f"share price below the {policy.min_price} minimum")
    if takeover_target and policy.exclude_takeover_targets:
        r.append("takeover target: the price has already jumped, little is left to gain")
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
    """If a position has grown past the trim line (9.5% by default; the hard cap is 10%) or past a lowered cap, shares to sell to return to target."""
    if price <= 0 or state.equity <= 0:
        return ZERO
    value = position_qty * price
    cap_v = min(policy.trim_above_pct, effective_cap_pct(policy)) * state.equity / PCT
    if value <= cap_v:
        return ZERO
    target_v = min(policy.target_position_pct, effective_cap_pct(policy)) * state.equity / PCT
    excess = value - target_v
    return min(position_qty, floor_qty(excess / price) + (Decimal(1) if (excess % price) > 0 else ZERO))


# ---------------------------------------------------------------- the twelve checks (stored with every attempt, passed or not)
TAKEOVER_PATTERNS = (
    r"\b(to be|agrees? to be|agreed to be|will be) (acquired|bought|purchased|taken private)\b", r"\bacquired by\b", r"\bto be taken private\b",
    r"\bgo(ing)? private\b", r"\b(receives?|received|accepts?|accepted) (a |an )?(takeover|buyout|acquisition) (offer|proposal|bid)\b",
    r"\bagrees? to (a )?(buyout|takeover)\b", r"\btender offer for (all|the)\b.*\b(shares|common stock) of (the company|[A-Z])",
)


def looks_like_takeover_target(category: str | None, text: str, company: str | None = None) -> bool:
    """Deterministic: an M&A story whose wording says THIS company is being bought. Code decides, not the model.
    Two readings count: the target's own wording ("agrees to be acquired"), or someone else buying the named company ("X to acquire <company>")."""
    import re
    if (category or "") != "m_and_a":
        return False
    low = (text or "").lower()
    if any(re.search(p, low) for p in TAKEOVER_PATTERNS):
        return True
    words = [w for w in re.findall(r"[a-z0-9&]+", (company or "").lower()) if len(w) >= 3 and w not in ("inc", "corp", "the", "ltd", "plc", "company", "holdings", "group")]
    if words:
        return bool(re.search(r"\b(to acquire|acquires|will acquire|agreed to acquire|to buy|buys|to purchase|offer for|bid for|takeover of)\b[^.]{0,40}\b" + re.escape(words[0]) + r"\b", low))
    return False


CHECK_NAMES = {1: "Trading is on and today is in the pilot", 2: "The market is open and outside the first and last minutes",
               3: "A fresh story, linked, not used before", 4: "The stock can be traded, is liquid, is not already held and is not blocked",
               5: "The size is within the limit", 6: "Enough cash is left", 7: "There is room for another position",
               8: "The portfolio has not lost too much", 9: "Conviction and source trust are high enough", 10: "The price has not already jumped",
               11: "An exit within the holding limit, a stop and a target are set", 12: "The rule version is recorded"}


def gate_checks(*, policy: Policy, policy_version: int | None, state: PortfolioState, reasons: list[str], session: str | None, in_pilot: bool,
                minutes_since_open: float | None, minutes_to_close: float | None, tradable: bool, adv: Decimal | None, spread_bps: Decimal | None,
                quote_age_s: float | None, gap_pct: Decimal | None, price: Decimal | None, has_link: bool, score: Decimal | None, trust: Decimal | None,
                new_today: int, decision: "SizeDecision | None", exit_deadline: str | None, slippage_bps: Decimal) -> list[dict]:
    """The twelve checks as stored evidence: what was found, what was needed, and whether it passed (None = not reached because an earlier
    check had already stopped the trade). Pure: derived from the same inputs and reasons the gate used; it never approves anything itself."""
    def has(*frags: str) -> bool:
        return any(any(f in x for f in frags) for x in reasons)
    fmt = lambda v, nd=2: "unknown" if v is None else format(Decimal(v).quantize(Decimal(10) ** -nd), "f")      # noqa: E731
    cap = effective_cap_pct(policy)
    gate_stopped = bool(reasons)
    out: list[dict] = []

    def add(n, passed, found, needed):
        out.append({"n": n, "name": CHECK_NAMES[n], "passed": passed, "found": found, "needed": needed})

    add(1, in_pilot and not has("outside pilot window"), f"session {session or 'none'}", f"inside {policy.pilot_start} to {policy.pilot_end}")
    add(2, not has("market closed", "post-open settling", "entry cutoff"),
        "market closed" if minutes_since_open is None else f"{fmt(minutes_since_open, 0)} min after the open, {fmt(minutes_to_close, 0)} min before the close",
        f"at least {policy.entry_delay_minutes_after_open} min after the open and more than {policy.entry_cutoff_minutes_before_close} min before the close")
    add(3, has_link and not has("event already traded", "takeover target"),
        ("link saved" if has_link else "no link") + ("; already traded" if has("event already traded") else "; not used before") + ("; takeover target" if has("takeover target") else ""),
        "a saved link, a story not used before, and not a takeover target")
    add(4, not has("not tradable", "blocked by policy", "excluded by policy", "active lifecycle", "insufficient liquidity", "stale or missing quote", "spread too wide", "share price below"),
        f"tradable {'yes' if tradable else 'no'}, price {fmt(price)}, spread {fmt(spread_bps, 1)} bp, quote age {fmt(quote_age_s, 0)} s, average daily value {fmt(adv, 0)}",
        f"tradable, price at least {policy.min_price}, spread at most {policy.max_spread_bps} bp, quote under {policy.stale_quote_seconds} s old, daily value at least {fmt(policy.min_avg_dollar_volume, 0)}, not held, not blocked")
    if decision is not None and decision.approved:
        pct = decision.notional / state.equity * PCT if state.equity else ZERO
        add(5, pct <= cap, f"{fmt(pct)}% of the portfolio", f"at most {cap}% (target {policy.target_position_pct}%)")
        left = state.cash - state.reserved_buys - decision.notional * (Decimal(1) + slippage_bps / Decimal(10000))
        floor = state.equity * max(policy.cash_reserve_pct, HARD_MIN_CASH_RESERVE_PCT) / PCT
        add(6, left >= floor, f"${fmt(left, 0)} left after the buy", f"at least ${fmt(floor, 0)} ({policy.cash_reserve_pct}% of the portfolio)")
    elif decision is not None:
        add(5, False, "; ".join(decision.reasons) or "no positive size", f"a size within {cap}%")
        add(6, None if not has("cash reserve") else False, "not reached" if not has("cash reserve") else "cash reserve threatened", "cash kept above the floor")
    else:
        add(5, None, "not reached" if gate_stopped else "not evaluated", f"at most {cap}%")
        add(6, False if has("cash reserve") else None, "cash reserve threatened" if has("cash reserve") else "not reached", f"cash above {policy.cash_reserve_pct}% of the portfolio")
    add(7, not has("max open positions", "max new positions"), f"{state.active_lifecycles} open, {new_today} opened today",
        f"under {policy.max_open_positions} open and {policy.max_new_positions_per_day} new a day")
    add(8, not has("daily loss", "drawdown", "negative cash", "non-positive equity"), "no loss halt in force" if not has("daily loss", "drawdown") else next(x for x in reasons if "daily loss" in x or "drawdown" in x),
        f"loss under {policy.daily_loss_halt_pct}% for the day and {policy.drawdown_halt_pct}% from the peak")
    add(9, (score is None or score >= policy.min_score) and (trust is None or trust >= policy.min_source_trust),
        f"score {fmt(score)}, source trust {fmt(trust)}", f"score at least {policy.min_score}, source trust at least {policy.min_source_trust}")
    add(10, not has("price gap too large"), f"{fmt(gap_pct)}% from the previous close", f"within {policy.max_gap_pct}%")
    if decision is not None and decision.approved:
        add(11, bool(exit_deadline), f"sell by the close of {exit_deadline}, stop {policy.stop_loss_pct}% below, target {policy.take_profit_pct}% above",
            f"exit within {policy.max_holding_sessions} trading days, a stop and a target")
    else:
        add(11, None, "not reached", "an exit date, a stop and a target")
    add(12, policy_version is not None, f"rules version {policy_version}", "the version in force is stored with the trade")
    return out
