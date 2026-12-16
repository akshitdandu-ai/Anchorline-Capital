"""Order & position lifecycle. Broker-confirmed fills are the only truth; submitted != executed.

Invariants enforced here:
 * client_order_id persisted BEFORE any network call; timeouts are reconciled by client id, never blindly retried
 * reservations are committed before the next candidate is sized (no overspend across simultaneous candidates)
 * exits are never blocked by entry halts
 * unexplained broker positions are quarantined, never labelled news-driven
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import clock
from .broker.base import (ACTIVE_STATUSES, Broker, BrokerError, BrokerTimeout, BrokerUnavailable)
from .models import AuditEvent, BenchmarkPoint, Fill, Order, RiskIncident, Snapshot, Trade, TradeRationale, audit
from .money import ZERO, q2
from .policy import Policy
from .risk import PortfolioState, corrective_sell_qty, effective_cap_pct, entry_gate, gate_checks, size_buy

log = logging.getLogger("anchorline.exec")
PENDING_ENTRY_STATES = ("reserved", "submitted", "acknowledged", "partially_filled", "unknown")
ACTIVE_TRADE_STATES = PENDING_ENTRY_STATES + ("open", "exit_pending")
PCT = Decimal(100)


@dataclass
class Candidate:
    ticker: str
    sector: str | None
    event_id: str
    opportunity_id: str | None
    score: Decimal
    rationale: dict                    # deterministic, validated fields (built by rationale.py)
    rationale_text: str
    source_url: str
    source_reliability: dict
    conviction: Decimal | None = None   # analyst confidence 0..1 (for trust-weighted sizing)
    trust: Decimal | None = None        # source trust 0..1 (Beta mean)
    takeover_target: bool = False       # an M&A story saying THIS company is being bought (rule: no entry)


@dataclass
class ReconcileReport:
    ok: bool = True
    issues: list[str] = field(default_factory=list)
    entries_blocked: list[str] = field(default_factory=list)
    closed_trade_ids: list[str] = field(default_factory=list)


def _open_incident(s: Session, kind: str, severity: str, detail: dict, trade_id: str | None = None):
    existing = s.scalars(select(RiskIncident).where(RiskIncident.kind == kind, RiskIncident.trade_id == trade_id,
                                                    RiskIncident.resolved_at.is_(None))).first()
    if existing:
        return existing
    inc = RiskIncident(kind=kind, severity=severity, detail=detail, trade_id=trade_id)
    s.add(inc)
    audit(s, f"risk_incident:{kind}", {"severity": severity, **detail}, correlation_id=trade_id)
    return inc


def _resolve_incident(s: Session, kind: str, trade_id: str | None, now: datetime):
    for inc in s.scalars(select(RiskIncident).where(RiskIncident.kind == kind, RiskIncident.trade_id == trade_id,
                                                    RiskIncident.resolved_at.is_(None))):
        inc.resolved_at = now
        audit(s, f"risk_incident_resolved:{kind}", {}, correlation_id=trade_id)


class Executor:
    def __init__(self, broker: Broker):
        self.broker = broker

    # ------------------------------------------------------------------ portfolio state
    def portfolio_state(self, s: Session, policy: Policy, now: datetime) -> PortfolioState:
        acct = self.broker.get_account()
        positions = {p.symbol: p for p in self.broker.list_positions()}
        exposure: dict[str, Decimal] = {}
        sector: dict[str, Decimal] = {}
        reserved = ZERO
        sector_of = {t.ticker: (t.sector or "").lower() for t in s.scalars(select(Trade).where(Trade.state.in_(ACTIVE_TRADE_STATES)))}
        for sym, p in positions.items():
            v = max(p.market_value, p.qty * p.avg_entry_price) if p.market_value > 0 else p.qty * p.avg_entry_price
            exposure[sym] = exposure.get(sym, ZERO) + v
        for t in s.scalars(select(Trade).where(Trade.state.in_(PENDING_ENTRY_STATES))):
            limit = t.entry_limit or ZERO
            remaining = max(ZERO, t.planned_qty - t.entry_qty)
            pend = remaining * limit
            if t.state == "unknown":
                pend = t.planned_qty * limit  # outcome unknown: assume the whole order may exist
            exposure[t.ticker] = exposure.get(t.ticker, ZERO) + pend
            reserved += pend
        for sym, v in exposure.items():
            sec = sector_of.get(sym)
            if sec:
                sector[sec] = sector.get(sec, ZERO) + v
        active = s.scalars(select(Trade).where(Trade.state.in_(ACTIVE_TRADE_STATES))).all()
        prev_eq = acct.last_equity
        snap_max = s.scalars(select(Snapshot.equity).order_by(Snapshot.equity.desc()).limit(1)).first()
        hwm = max([x for x in (snap_max, acct.equity) if x is not None])
        return PortfolioState(equity=acct.equity, cash=acct.cash, buying_power=acct.buying_power,
                              exposure_by_ticker=exposure, reserved_buys=reserved, sector_exposure=sector,
                              active_lifecycles=len(active), prev_close_equity=prev_eq, high_water_equity=hwm)

    def snapshot(self, s: Session, now: datetime) -> Snapshot:
        acct = self.broker.get_account()
        pos = self.broker.list_positions()
        sd = clock.to_ny(now).date().isoformat()
        snap = Snapshot(taken_at=now, session_date=sd, cash=acct.cash, equity=acct.equity, buying_power=acct.buying_power,
                        long_market_value=acct.long_market_value,
                        positions=[{"symbol": p.symbol, "qty": str(p.qty), "avg": str(p.avg_entry_price),
                                    "mv": str(p.market_value), "upl": str(p.unrealized_pl)} for p in pos],
                        source="broker" if not getattr(self.broker, "SIMULATED", False) else "fixture")
        s.add(snap)
        self.record_benchmark(s, snap)
        return snap

    BENCHMARK = "SPY"   # SPDR S&P 500 ETF: the usual stand-in for "the S&P 500" in a chart

    def record_benchmark(self, s: Session, snap: Snapshot) -> None:
        """Store SPY's price next to this snapshot so the chart can compare the portfolio with the market. Best effort:
        a failure here never blocks a snapshot and never invents a value (the chart simply has fewer points)."""
        try:
            q = self.broker.get_quote(self.BENCHMARK)
            px = q.last or ((q.bid + q.ask) / 2 if q.bid and q.ask else None)
            if not px or px <= 0:
                return
            if s.scalars(select(BenchmarkPoint.id).limit(1)).first() is None:
                self.backfill_benchmark(s, snap.taken_at)
            s.add(BenchmarkPoint(taken_at=snap.taken_at, symbol=self.BENCHMARK, price=px, source="quote"))
        except Exception as ex:           # noqa: BLE001 - deliberately never fatal
            log.warning("benchmark price unavailable: %s", type(ex).__name__)

    def backfill_benchmark(self, s: Session, until: datetime) -> int:
        """First time only: give snapshots taken earlier (before this feature was live) a SPY price from Alpaca's own 5-minute bars,
        using the last bar that had started at or before the snapshot (at most 10 minutes old). Anything without a bar is left empty."""
        earlier = s.scalars(select(Snapshot).where(Snapshot.taken_at < until).order_by(Snapshot.taken_at)).all()
        if not earlier:
            return 0
        bars = self.broker.get_bars(self.BENCHMARK, earlier[0].taken_at - timedelta(minutes=15), until, "5Min")
        bars = sorted(bars, key=lambda b: b[0])
        added = 0
        for sn in earlier:
            prior = [b for b in bars if b[0] <= sn.taken_at and sn.taken_at - b[0] <= timedelta(minutes=10)]
            if prior and prior[-1][1] > 0:
                s.add(BenchmarkPoint(taken_at=sn.taken_at, symbol=self.BENCHMARK, price=prior[-1][1], source="bars"))
                added += 1
        return added

    # ------------------------------------------------------------------ entries
    def try_enter(self, s: Session, c: Candidate, policy: Policy, policy_version: int, now: datetime) -> tuple[Trade | None, list[str]]:
        """Gate -> size -> reserve (commit) -> persist order -> submit. Returns (trade, reasons-if-rejected)."""
        t = c.ticker.upper()
        sess = clock.current_session_date(now)
        in_pilot = bool(sess and policy.pilot_start <= sess <= policy.pilot_end)
        try:
            asset = self.broker.get_asset(t)
            quote = self.broker.get_quote(t)
            adv = self.broker.get_avg_dollar_volume(t)
            state = self.portfolio_state(s, policy, now)
        except BrokerError as ex:
            return None, [f"broker data unavailable: {type(ex).__name__}"]
        age = (now - quote.at).total_seconds()
        gap = ((quote.mid - quote.prev_close) / quote.prev_close * PCT) if quote.prev_close else None
        has_active = s.scalars(select(Trade.id).where(Trade.ticker == t, Trade.state.in_(ACTIVE_TRADE_STATES))).first() is not None
        event_traded = s.scalars(select(Trade.id).where(Trade.event_id == c.event_id,
                                                        Trade.state.notin_(("rejected", "failed", "canceled")))).first() is not None
        new_today = len(s.scalars(select(Trade.id).where(Trade.entry_session == (sess.isoformat() if sess else ""),
                                                        Trade.state.notin_(("rejected", "failed", "canceled")))).all())
        price = quote.ask if quote.ask and quote.ask > 0 else quote.mid
        reasons = entry_gate(state, policy, t, c.sector, has_active_lifecycle=has_active, event_already_traded=event_traded,
                             minutes_since_open=clock.minutes_since_open(now), minutes_to_close=clock.minutes_to_close(now),
                             session_in_pilot=in_pilot, quote_age_s=age, spread_bps=quote.spread_bps, gap_pct=gap,
                             avg_dollar_volume=adv, tradable=bool(asset and asset.tradable and asset.status == "active"),
                             price=price, new_today=new_today, takeover_target=c.takeover_target)
        deadline = (clock.exit_deadline_session(sess, policy.max_holding_sessions, policy.pilot_end, policy.no_weekend_hold).isoformat() if sess else None)

        def checks(decision=None):
            try:
                return gate_checks(policy=policy, policy_version=policy_version, state=state, reasons=reasons, session=sess.isoformat() if sess else None, in_pilot=in_pilot,
                                   minutes_since_open=clock.minutes_since_open(now), minutes_to_close=clock.minutes_to_close(now),
                                   tradable=bool(asset and asset.tradable and asset.status == "active"), adv=adv, spread_bps=quote.spread_bps, quote_age_s=age,
                                   gap_pct=gap, price=price, has_link=bool(c.source_url), score=c.score, trust=c.trust, new_today=new_today, decision=decision,
                                   exit_deadline=deadline, slippage_bps=policy.slippage_buffer_bps)
            except Exception as ex:      # noqa: BLE001 - the evidence report must never be able to block or break a trade decision
                log.warning("gate check report failed: %s", type(ex).__name__)
                return []

        if reasons:
            audit(s, "gate_checked", {"ticker": t, "event_id": c.event_id, "passed": False, "reasons": reasons, "checks": checks(), "policy_version": policy_version})
            return None, reasons
        slip = policy.slippage_buffer_bps / Decimal(10000)
        limit = q2(quote.ask * (Decimal(1) + slip))
        decision = size_buy(state, policy, t, c.sector, limit, c.score, conviction=c.conviction, trust=c.trust)
        gate_report = checks(decision)
        audit(s, "gate_checked", {"ticker": t, "event_id": c.event_id, "passed": bool(decision.approved), "reasons": decision.reasons, "checks": gate_report, "policy_version": policy_version})
        if not decision.approved:
            return None, decision.reasons

        trade = Trade(ticker=t, sector=c.sector, state="reserved", event_id=c.event_id, opportunity_id=c.opportunity_id,
                      policy_version=policy_version, entry_limit=limit, planned_qty=decision.qty,
                      reserved_notional=decision.notional, entry_session=sess.isoformat(),
                      exit_deadline_session=clock.exit_deadline_session(sess, policy.max_holding_sessions, policy.pilot_end, policy.no_weekend_hold).isoformat())
        s.add(trade)
        s.flush()
        sizing = {"proposed_qty": str(decision.qty), "entry_limit_price": str(limit), "entry_price_reference_ask": str(quote.ask),
                  "position_value": str(q2(decision.notional)), "pct_of_equity": str(q2(decision.notional / state.equity * PCT)),
                  "expected_upside_pct": str(policy.take_profit_pct), "expected_downside_pct": str(policy.stop_loss_pct),
                  "max_loss_at_stop_usd": str(q2(decision.notional * policy.stop_loss_pct / PCT)), "risk_budget": decision.budget}
        s.add(TradeRationale(trade_id=trade.id, kind="entry", content={**c.rationale, "sizing": sizing, "gate_checks": gate_report},
                             text=f"{c.rationale_text} | Size: {decision.qty} sh @ limit {limit} (~{sizing['pct_of_equity']}% of equity).",
                             source_url=c.source_url, source_reliability=c.source_reliability))
        audit(s, "trade_reserved", {"ticker": t, "qty": str(decision.qty), "limit": str(limit), "budget": decision.budget,
                                    "policy_version": policy_version}, correlation_id=trade.correlation_id)
        coid = f"anc-{trade.id[:16]}-buy-1"
        order = Order(trade_id=trade.id, client_order_id=coid, side="buy", ticker=t, order_type="limit", qty=decision.qty,
                      limit_price=limit, tif="day", status="pending_submit", purpose="entry")
        s.add(order)
        s.commit()  # reservation + intent durable BEFORE any network call

        # immediate pre-submission recheck against fresh broker state, excluding our own reservation
        try:
            fresh = self.portfolio_state(s, policy, now)
            fresh.exposure_by_ticker[t] = fresh.exposure_by_ticker.get(t, ZERO) - decision.notional
            fresh.reserved_buys -= decision.notional
            recheck = size_buy(fresh, policy, t, c.sector, limit, c.score, conviction=c.conviction, trust=c.trust)
            if not recheck.approved or recheck.qty < decision.qty:
                return self._fail_entry(s, trade, order, ["pre-submit recheck failed: " + "; ".join(recheck.reasons or ["size shrank"])]), ["pre-submit recheck failed"]
        except BrokerError as ex:
            return self._fail_entry(s, trade, order, [f"pre-submit state unavailable: {type(ex).__name__}"]), ["broker unavailable"]
        return self._submit(s, trade, order, policy, now), []

    def _fail_entry(self, s, trade: Trade, order: Order, why: list[str]) -> Trade:
        order.status = "rejected"
        trade.state, trade.reserved_notional = "failed", ZERO
        audit(s, "trade_entry_aborted", {"reasons": why}, correlation_id=trade.correlation_id)
        s.commit()
        return trade

    def _submit(self, s: Session, trade: Trade, order: Order, policy: Policy, now: datetime) -> Trade:
        try:
            bo = self.broker.submit_order(symbol=order.ticker, side=order.side, qty=order.qty, order_type=order.order_type,
                                          limit_price=order.limit_price, time_in_force=order.tif, client_order_id=order.client_order_id)
        except BrokerTimeout:
            order.status, trade.state = "unknown", "unknown"
            audit(s, "order_submit_unknown", {"client_order_id": order.client_order_id}, correlation_id=trade.correlation_id)
            s.commit()
            self._resolve_unknown(s, order, trade, now)
            return trade
        except BrokerUnavailable:
            order.status, trade.state = "unknown", "unknown"
            s.commit()
            return trade
        except BrokerError as ex:
            order.status = "rejected"
            if order.side == "buy":
                trade.state, trade.reserved_notional = "failed", ZERO
            audit(s, "order_rejected", {"client_order_id": order.client_order_id, "error": str(ex)[:300]}, correlation_id=trade.correlation_id)
            s.commit()
            return trade
        order.broker_order_id, order.status, order.raw_status = bo.id, bo.status, bo.raw_status
        order.submitted_at = bo.submitted_at or now
        if order.side == "buy":
            trade.state = "acknowledged"
        audit(s, "order_submitted", {"client_order_id": order.client_order_id, "broker_order_id": bo.id, "side": order.side,
                                     "qty": str(order.qty), "limit": str(order.limit_price)}, correlation_id=trade.correlation_id)
        s.commit()
        return trade

    def _resolve_unknown(self, s: Session, order: Order, trade: Trade, now: datetime) -> None:
        """Query broker by client_order_id. Found -> adopt. Not found (404) -> safe to conclude it never reached the broker."""
        try:
            bo = self.broker.get_order_by_client_id(order.client_order_id)
        except BrokerError:
            return  # still unknown; retry next cycle (blocks new entries via state)
        if bo is None:
            order.status = "rejected"
            if order.side == "buy":
                trade.state, trade.reserved_notional = "failed", ZERO
            audit(s, "order_unknown_resolved_absent", {"client_order_id": order.client_order_id}, correlation_id=trade.correlation_id)
        else:
            order.broker_order_id, order.status, order.raw_status = bo.id, bo.status, bo.raw_status
            order.filled_qty, order.filled_avg_price = bo.filled_qty, bo.filled_avg_price
            if order.side == "buy":
                trade.state = "acknowledged"
            audit(s, "order_unknown_resolved_found", {"client_order_id": order.client_order_id, "broker_order_id": bo.id}, correlation_id=trade.correlation_id)
        s.commit()

    # ------------------------------------------------------------------ reconciliation
    def reconcile(self, s: Session, policy: Policy, now: datetime) -> ReconcileReport:
        rep = ReconcileReport()
        try:
            acct = self.broker.get_account()
            broker_positions = {p.symbol: p for p in self.broker.list_positions()}
            broker_orders = {o.client_order_id: o for o in self.broker.list_orders(status="all")}
            broker_orders_by_id = {o.id: o for o in broker_orders.values()}
            fills = self.broker.list_fills()
        except BrokerError as ex:
            rep.ok = False
            rep.issues.append(f"broker unavailable during reconcile: {type(ex).__name__}")
            rep.entries_blocked.append("broker_state_unknown")
            return rep
        if acct.trading_blocked or acct.status not in ("ACTIVE", "SIMULATED", ""):
            rep.entries_blocked.append(f"account_status:{acct.status}")

        # 1) orders: resolve unknowns, sync status/filled
        local_orders = s.scalars(select(Order)).all()
        for o in local_orders:
            trade = s.get(Trade, o.trade_id)
            if o.status == "unknown" or (o.status == "pending_submit" and o.client_order_id in broker_orders):
                bo = broker_orders.get(o.client_order_id)
                if bo is None and o.status == "unknown":
                    self._resolve_unknown(s, o, trade, now)
                    continue
            bo = broker_orders.get(o.client_order_id)
            if bo is None:
                if o.status == "pending_submit" and (now - o.created_at.replace(tzinfo=now.tzinfo)).total_seconds() > 120:
                    # persisted but never submitted (crash between commit and submit): safe to submit again with same id
                    trade_ = s.get(Trade, o.trade_id)
                    self._submit(s, trade_, o, policy, now)
                continue
            o.broker_order_id, o.status, o.raw_status = bo.id, bo.status, bo.raw_status
            o.filled_qty, o.filled_avg_price, o.last_synced_at = bo.filled_qty, bo.filled_avg_price, now

        # 2) fills: insert unique broker executions; synthesize deltas only if activities don't cover an order's fills
        known = {f.execution_id for f in s.scalars(select(Fill))}
        by_order_id = {o.broker_order_id: o for o in s.scalars(select(Order)) if o.broker_order_id}
        for f in fills:
            o = by_order_id.get(f.order_id)
            if o is None or f.execution_id in known:
                continue
            s.add(Fill(order_id=o.id, trade_id=o.trade_id, execution_id=f.execution_id, side=f.side, qty=f.qty, price=f.price, filled_at=f.at))
            known.add(f.execution_id)
        s.flush()
        for o in s.scalars(select(Order).where(Order.filled_qty > 0)):
            got = sum((f.qty for f in s.scalars(select(Fill).where(Fill.order_id == o.id))), ZERO)
            if got < o.filled_qty:
                delta = o.filled_qty - got
                px = o.filled_avg_price or o.limit_price or ZERO
                s.add(Fill(order_id=o.id, trade_id=o.trade_id, execution_id=f"{o.broker_order_id}:syn:{o.filled_qty}", side=o.side,
                           qty=delta, price=px, filled_at=now, synthetic_id=True))
        s.flush()

        # 3) trade aggregates & state machine
        for t in s.scalars(select(Trade).where(Trade.state.in_(ACTIVE_TRADE_STATES))):
            if t.quarantined and not s.scalars(select(Order).where(Order.trade_id == t.id)).first():
                continue
            self._recompute_trade(s, t, policy, now, broker_positions, rep)
        s.flush()

        # 4) unexplained broker positions -> quarantine (never invent a news rationale)
        tracked: dict[str, Decimal] = {}
        for t in s.scalars(select(Trade).where(Trade.state.in_(("open", "exit_pending", "partially_filled")))):
            tracked[t.ticker] = tracked.get(t.ticker, ZERO) + (t.entry_qty - t.exit_qty)
        for sym, p in broker_positions.items():
            extra = p.qty - tracked.get(sym, ZERO)
            if extra > 0:
                q = Trade(ticker=sym, state="open", quarantined=True, entry_qty=extra, entry_avg_price=p.avg_entry_price, entry_at=now,
                          entry_session=clock.to_ny(now).date().isoformat(), exit_deadline_session=clock.exit_deadline_session(
                              clock.session_on_or_before(clock.to_ny(now).date()), policy.max_holding_sessions, policy.pilot_end, policy.no_weekend_hold).isoformat(),
                          planned_qty=extra, policy_version=None)
                s.add(q)
                s.flush()
                _open_incident(s, "unexpected_position", "critical", {"symbol": sym, "qty": str(extra)}, q.id)
                audit(s, "position_quarantined", {"symbol": sym, "qty": str(extra), "note": "no known news-driven lifecycle; safe exit only"})
                rep.issues.append(f"unexpected position quarantined: {sym} x{extra}")
        # external open orders (not ours) pause entries
        for coid, bo in broker_orders.items():
            if not coid.startswith("anc-") and bo.status in ACTIVE_STATUSES:
                rep.entries_blocked.append("external_open_order")
                _open_incident(s, "external_open_order", "warn", {"symbol": bo.symbol, "order": bo.id})
                break
        s.commit()
        return rep

    def _recompute_trade(self, s: Session, t: Trade, policy: Policy, now: datetime, broker_positions, rep: ReconcileReport):
        orders = s.scalars(select(Order).where(Order.trade_id == t.id)).all()
        fills = s.scalars(select(Fill).where(Fill.trade_id == t.id)).all()
        buys = [f for f in fills if f.side == "buy"]
        sells = [f for f in fills if f.side == "sell"]
        if buys and not t.quarantined:
            qty = sum((f.qty for f in buys), ZERO)
            t.entry_qty = qty
            t.entry_avg_price = sum((f.qty * f.price for f in buys), ZERO) / qty
            t.entry_at = min(f.filled_at for f in buys)
            first_session = clock.to_ny(t.entry_at).date()
            t.entry_session = first_session.isoformat()  # lifecycle clock starts at first FILL, from persisted data
            t.exit_deadline_session = clock.exit_deadline_session(first_session, policy.max_holding_sessions, policy.pilot_end, policy.no_weekend_hold).isoformat()
            if t.stop_price is None:
                t.stop_price = q2(t.entry_avg_price * (Decimal(1) - policy.stop_loss_pct / PCT))
                t.target_price = q2(t.entry_avg_price * (Decimal(1) + policy.take_profit_pct / PCT))
        if sells:
            t.exit_qty = sum((f.qty for f in sells), ZERO)
            t.exit_avg_price = sum((f.qty * f.price for f in sells), ZERO) / t.exit_qty
            t.exit_at = max(f.filled_at for f in sells)
        entry_orders = [o for o in orders if o.side == "buy"]
        exit_orders = [o for o in orders if o.side == "sell"]
        entry_active = any(o.status in ACTIVE_STATUSES or o.status in ("pending_submit", "unknown") for o in entry_orders)
        exit_active = any(o.status in ACTIVE_STATUSES or o.status in ("pending_submit", "unknown") for o in exit_orders)
        net = t.entry_qty - t.exit_qty

        if t.state in PENDING_ENTRY_STATES:
            if t.entry_qty > 0 and not entry_active:
                t.state, t.reserved_notional = "open", ZERO          # filled, or partial fill then cancel/expire: actual exposure
            elif t.entry_qty > 0:
                t.state = "partially_filled"
            elif not entry_active and entry_orders and all(o.status in ("canceled", "expired", "rejected") for o in entry_orders):
                t.state, t.reserved_notional = "canceled", ZERO
                audit(s, "entry_canceled_unfilled", {"ticker": t.ticker}, correlation_id=t.correlation_id)
        if t.state in ("open", "exit_pending") and t.entry_qty > 0:
            if net <= 0 and not exit_active:
                self._close(s, t, now, rep)
                return
            t.state = "exit_pending" if exit_active else "open"
        # sanity: local net vs broker position
        bp = broker_positions.get(t.ticker)
        if t.state in ("open", "exit_pending") and not t.quarantined:
            bq = bp.qty if bp else ZERO
            if bq < net - Decimal("0.000001") and not exit_active:
                rep.issues.append(f"{t.ticker}: broker position {bq} below local net {net}")
                _open_incident(s, "position_mismatch", "warn", {"symbol": t.ticker, "broker": str(bq), "local": str(net)}, t.id)

    def _close(self, s: Session, t: Trade, now: datetime, rep: ReconcileReport):
        if t.state == "closed":
            return  # replay-safe: one completion
        gross = (t.exit_avg_price - t.entry_avg_price) * t.entry_qty
        t.gross_pnl, t.net_pnl = gross, gross - t.fees
        basis = t.entry_avg_price * t.entry_qty
        t.return_pct = (t.net_pnl / basis * PCT) if basis > 0 else ZERO
        t.state = "closed"
        t.outcome = {"holding_seconds": int((t.exit_at - t.entry_at).total_seconds()) if t.exit_at and t.entry_at else None,
                     "exit_reason": t.exit_reason, "fees_note": "paper account: no itemised fees; recorded as 0"}
        audit(s, "trade_closed", {"ticker": t.ticker, "net_pnl": str(q2(t.net_pnl)), "return_pct": str(q2(t.return_pct))}, correlation_id=t.correlation_id)
        _resolve_incident(s, "exit_overdue", t.id, now)
        _resolve_incident(s, "exit_blocked", t.id, now)
        _resolve_incident(s, "unexpected_position", t.id, now)
        rep.closed_trade_ids.append(t.id)

    # ------------------------------------------------------------------ order housekeeping
    def cancel_stale_entries(self, s: Session, policy: Policy, now: datetime) -> int:
        n = 0
        ttl = timedelta(minutes=policy.entry_order_ttl_minutes)
        for o in s.scalars(select(Order).where(Order.side == "buy", Order.status.in_(tuple(ACTIVE_STATUSES)))):
            sub = o.submitted_at
            if sub is not None and now - sub.replace(tzinfo=now.tzinfo) > ttl and o.broker_order_id:
                try:
                    self.broker.cancel_order(o.broker_order_id)
                    n += 1
                    audit(s, "entry_order_canceled_stale", {"client_order_id": o.client_order_id})
                except BrokerError:
                    pass
        s.commit()
        return n

    def cancel_all_pending_buys(self, s: Session, why: str) -> int:
        n = 0
        for o in s.scalars(select(Order).where(Order.side == "buy", Order.status.in_(tuple(ACTIVE_STATUSES)))):
            if o.broker_order_id:
                try:
                    self.broker.cancel_order(o.broker_order_id)
                    n += 1
                    audit(s, "pending_buy_canceled", {"client_order_id": o.client_order_id, "why": why})
                except BrokerError:
                    pass
        s.commit()
        return n

    # ------------------------------------------------------------------ exits (never blocked by entry halts)
    def manage_exits(self, s: Session, policy: Policy, now: datetime, close_all: bool = False) -> list[dict]:
        actions: list[dict] = []
        try:
            state = self.portfolio_state(s, policy, now)
            positions = {p.symbol: p for p in self.broker.list_positions()}
        except BrokerError as ex:
            return [{"action": "none", "reason": f"broker unavailable: {type(ex).__name__}"}]
        today = clock.to_ny(now).date()
        in_session = clock.market_is_open(now)
        mtc = clock.minutes_to_close(now)
        for t in s.scalars(select(Trade).where(Trade.state.in_(("open", "exit_pending")))):
            net = t.entry_qty - t.exit_qty
            if net <= 0:
                continue
            pos = positions.get(t.ticker)
            sells = s.scalars(select(Order).where(Order.trade_id == t.id, Order.side == "sell")).all()
            pending_sell = sum((o.qty - o.filled_qty for o in sells if o.status in ACTIVE_STATUSES or o.status in ("pending_submit", "unknown")), ZERO)
            available = min(net, (pos.qty if pos else ZERO)) - pending_sell
            deadline = datetime.fromisoformat(t.exit_deadline_session).date() if t.exit_deadline_session else None
            overdue = bool(deadline and today > deadline)
            try:
                quote = self.broker.get_quote(t.ticker)
            except BrokerError:
                quote = None
            reason, qty, force_market = None, ZERO, False

            # priority 1: mandatory time exit
            if deadline:
                dl_close = clock.deadline_close_utc(deadline) if clock.is_session(deadline) else None
                in_window = (dl_close is not None and now >= dl_close - timedelta(minutes=policy.liquidation_start_minutes_before_close)
                             and now.astimezone(dl_close.tzinfo) <= dl_close + timedelta(hours=1))
                if overdue or in_window:
                    reason, qty = "holding_deadline" if not overdue else "holding_deadline_overdue", net
                    force_market = overdue or (mtc is not None and mtc <= policy.market_exit_minutes_before_close and today == deadline)
            if reason is None and close_all:                      # PAUSE AND CLOSE (authenticated control email): sell everything
                reason, qty, force_market = "pause_and_close", net, True
            if reason is None and t.thesis_invalidated:
                reason, qty = "thesis_invalidated", net
            if reason is None and quote is not None:
                if t.stop_price and quote.bid > 0 and quote.bid <= t.stop_price:
                    reason, qty = "stop_loss", net
                elif t.target_price and quote.bid >= t.target_price:
                    reason, qty = "take_profit", net
            if reason is None and quote is not None:
                cs = corrective_sell_qty(net, quote.mid, state, policy)
                if cs > 0:
                    reason, qty = "risk_cap_breach_corrective", cs
                    _open_incident(s, "position_over_cap", "warn", {"ticker": t.ticker, "sell_qty": str(cs)}, t.id)
            if reason is None:
                continue
            if not in_session:
                if overdue:
                    _open_incident(s, "exit_overdue", "critical", {"ticker": t.ticker, "deadline": str(deadline), "note": "market closed; exit retried at next open"}, t.id)
                actions.append({"trade": t.id, "ticker": t.ticker, "action": "wait_market_closed", "reason": reason})
                continue
            # stale exit order -> cancel & re-price
            ttl = timedelta(minutes=policy.exit_order_ttl_minutes)
            replaced = False
            for o in sells:
                if o.status in ACTIVE_STATUSES and o.broker_order_id and o.submitted_at and now - o.submitted_at.replace(tzinfo=now.tzinfo) > ttl:
                    try:
                        self.broker.cancel_order(o.broker_order_id)
                        replaced = True
                    except BrokerError:
                        pass
            if pending_sell > 0 and not replaced:
                actions.append({"trade": t.id, "ticker": t.ticker, "action": "exit_in_flight", "reason": reason})
                continue
            if replaced:
                continue  # next cycle re-issues once cancel is reconciled
            qty = min(qty, available)
            if qty <= 0 or quote is None:
                continue
            otype, limit = "limit", q2(max(Decimal("0.01"), quote.bid * (Decimal(1) - policy.slippage_buffer_bps / Decimal(10000))))
            if force_market:
                otype, limit = "market", None
            seq = len(sells) + 1
            order = Order(trade_id=t.id, client_order_id=f"anc-{t.id[:16]}-sell-{seq}", side="sell", ticker=t.ticker, order_type=otype,
                          qty=qty, limit_price=limit, tif="day", status="pending_submit", purpose=f"exit:{reason}")
            s.add(order)
            t.exit_reason = t.exit_reason or reason
            s.add(TradeRationale(trade_id=t.id, kind="exit", content={"reason": reason, "qty": str(qty), "order_type": otype},
                                 text=f"Exit {qty} {t.ticker}: {reason}", source_url=None))
            audit(s, "exit_decision", {"ticker": t.ticker, "reason": reason, "qty": str(qty), "type": otype}, correlation_id=t.correlation_id)
            s.commit()
            self._submit(s, t, order, policy, now)
            if order.status == "rejected":
                _open_incident(s, "exit_blocked", "critical", {"ticker": t.ticker, "reason": reason, "note": "exit rejected (halt?); retrying"}, t.id)
                s.commit()
            elif t.state == "open":
                t.state = "exit_pending"
                s.commit()
            actions.append({"trade": t.id, "ticker": t.ticker, "action": "exit_submitted", "reason": reason, "qty": str(qty), "type": otype})
        return actions
