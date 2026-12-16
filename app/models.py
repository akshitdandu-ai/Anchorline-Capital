"""Relational schema. See docs/DATABASE_SCHEMA.md. UTC timestamps, Decimal money, immutable audit rows."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (JSON, Boolean, DateTime, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint, event)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .db import Money, UTCDateTime


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _id() -> str:
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UTCDateTime()}


# ------------------------------------------------------------------ identity & access
class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(String(32))  # investment_head | family_rep | owner | admin
    family_id: Mapped[str | None] = mapped_column(ForeignKey("families.id"), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(nullable=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class Family(Base):
    __tablename__ = "families"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    contact_name: Mapped[str | None] = mapped_column(String(128), nullable=True)


class FamilyAllocation(Base):
    """Configurable share of the aggregate portfolio. `illustrative` rows are NOT agreed allocations."""
    __tablename__ = "family_allocations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    family_id: Mapped[str] = mapped_column(ForeignKey("families.id"))
    share_pct: Mapped[Decimal] = mapped_column(Money)
    illustrative: Mapped[bool] = mapped_column(Boolean, default=True)
    effective_from: Mapped[datetime] = mapped_column(default=_now)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


# ------------------------------------------------------------------ policy
class PolicyVersion(Base):
    __tablename__ = "policy_versions"
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    values: Mapped[dict] = mapped_column(JSON)
    diff: Mapped[dict] = mapped_column(JSON, default=dict)
    source: Mapped[str] = mapped_column(String(16))  # baseline | email | admin
    email_id: Mapped[str | None] = mapped_column(ForeignKey("emails.id"), nullable=True)
    sender: Mapped[str | None] = mapped_column(String(256), nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(nullable=True)
    effective_at: Mapped[datetime] = mapped_column(default=_now)
    content_hash: Mapped[str] = mapped_column(String(64))
    previous_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    validation: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="applied")


# ------------------------------------------------------------------ email
class Email(Base):
    __tablename__ = "emails"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    direction: Mapped[str] = mapped_column(String(8))  # in | out
    message_id: Mapped[str | None] = mapped_column(String(512), nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    from_addr: Mapped[str | None] = mapped_column(String(256), nullable=True)
    to_addr: Mapped[str | None] = mapped_column(String(256), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(512), nullable=True)
    body_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)  # minimised
    kind: Mapped[str | None] = mapped_column(String(32), nullable=True)  # policy | report | ack | other
    auth_result: Mapped[str | None] = mapped_column(String(32), nullable=True)  # verified|unverified|failed
    auth_evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(24))  # received|applied|rejected|quarantined|ignored|queued|accepted|failed
    outcome: Mapped[dict] = mapped_column(JSON, default=dict)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_receipt: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    __table_args__ = (
        UniqueConstraint("direction", "message_id", name="uq_email_dir_msgid"),
        UniqueConstraint("idempotency_key", name="uq_email_idem"),
    )


# ------------------------------------------------------------------ news / research
class NewsSource(Base):
    __tablename__ = "news_sources"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    category: Mapped[str] = mapped_column(String(32))  # primary_regulatory | official_macro | licensed_news | aggregator
    endpoint: Mapped[str] = mapped_column(String(512))
    base_reliability: Mapped[Decimal] = mapped_column(Money, default=Decimal("0.5"))  # documented prior tier, not learned
    fetch_interval_s: Mapped[int] = mapped_column(Integer, default=60)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(16), default="unknown")  # ok|degraded|down|unknown
    last_success_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(nullable=True)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class NewsEvent(Base):
    __tablename__ = "news_events"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    source_id: Mapped[str] = mapped_column(ForeignKey("news_sources.id"))
    provider_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    canonical_url: Mapped[str] = mapped_column(String(1024))
    headline: Mapped[str] = mapped_column(Text)
    publisher: Mapped[str | None] = mapped_column(String(256), nullable=True)
    kind: Mapped[str] = mapped_column(String(24), default="unknown")  # official_disclosure|original|syndicated|commentary|rumour|macro
    published_at: Mapped[datetime | None] = mapped_column(nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(default=_now)
    fetched_at: Mapped[datetime] = mapped_column(default=_now)
    content_hash: Mapped[str] = mapped_column(String(64))
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)  # permitted excerpt only
    tickers: Mapped[list] = mapped_column(JSON, default=list)  # candidate tickers
    ticker: Mapped[str | None] = mapped_column(String(16), nullable=True)  # resolved, unambiguous
    sector: Mapped[str | None] = mapped_column(String(64), nullable=True)
    form_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    accession: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cluster_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    is_cluster_primary: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(24), default="new")  # new|rejected|prefiltered_out|analyzed|duplicate
    reject_reason: Mapped[str | None] = mapped_column(String(256), nullable=True)
    __table_args__ = (
        UniqueConstraint("source_id", "canonical_url", name="uq_news_src_url"),
        Index("ix_news_ticker_pub", "ticker", "published_at"),
    )


class EventAnalysis(Base):
    __tablename__ = "event_analyses"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    event_id: Mapped[str] = mapped_column(ForeignKey("news_events.id"), unique=True)
    model: Mapped[str] = mapped_column(String(64))
    prompt_version: Mapped[str] = mapped_column(String(16))
    analysis: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    valid: Mapped[bool] = mapped_column(Boolean, default=False)
    rejection_reason: Mapped[str | None] = mapped_column(String(512), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class Opportunity(Base):
    """Every ranked candidate, including rejected ones."""
    __tablename__ = "opportunities"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    event_id: Mapped[str] = mapped_column(ForeignKey("news_events.id"))
    analysis_id: Mapped[str | None] = mapped_column(ForeignKey("event_analyses.id"), nullable=True)
    session_date: Mapped[str] = mapped_column(String(10))
    ticker: Mapped[str] = mapped_column(String(16))
    components: Mapped[dict] = mapped_column(JSON, default=dict)
    score: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    source_multiplier: Mapped[Decimal] = mapped_column(Money, default=Decimal("1"))
    decision: Mapped[str] = mapped_column(String(12))  # BUY|NO_TRADE
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    scoring_version: Mapped[str] = mapped_column(String(16), default="v1")
    created_at: Mapped[datetime] = mapped_column(default=_now)


# ------------------------------------------------------------------ trading
class Trade(Base):
    """One position lifecycle. States: proposed, rejected, reserved, submitted, acknowledged,
    partially_filled, filled(open), exit_pending, closed, canceled, failed, unknown."""
    __tablename__ = "trades"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    correlation_id: Mapped[str] = mapped_column(String(32), default=_id, index=True)
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    sector: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state: Mapped[str] = mapped_column(String(20), index=True)
    quarantined: Mapped[bool] = mapped_column(Boolean, default=False)  # unexplained broker position
    opportunity_id: Mapped[str | None] = mapped_column(ForeignKey("opportunities.id"), nullable=True)
    event_id: Mapped[str | None] = mapped_column(ForeignKey("news_events.id"), nullable=True)
    policy_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    entry_session: Mapped[str | None] = mapped_column(String(10), nullable=True)
    exit_deadline_session: Mapped[str | None] = mapped_column(String(10), nullable=True)
    entry_limit: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    planned_qty: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    reserved_notional: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    entry_qty: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    entry_avg_price: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    entry_at: Mapped[datetime | None] = mapped_column(nullable=True)
    exit_qty: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    exit_avg_price: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    exit_at: Mapped[datetime | None] = mapped_column(nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stop_price: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    target_price: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    thesis_invalidated: Mapped[bool] = mapped_column(Boolean, default=False)
    gross_pnl: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    fees: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    net_pnl: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    return_pct: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    max_favourable_pct: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    max_adverse_pct: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    outcome: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)


class TradeRationale(Base):
    """Written at decision time; never rewritten when the outcome is known."""
    __tablename__ = "trade_rationales"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    trade_id: Mapped[str] = mapped_column(ForeignKey("trades.id"), index=True)
    kind: Mapped[str] = mapped_column(String(8))  # entry | exit
    content: Mapped[dict] = mapped_column(JSON)
    text: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    source_reliability: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    trade_id: Mapped[str] = mapped_column(ForeignKey("trades.id"), index=True)
    client_order_id: Mapped[str] = mapped_column(String(64), unique=True)
    broker_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    side: Mapped[str] = mapped_column(String(4))
    ticker: Mapped[str] = mapped_column(String(16))
    order_type: Mapped[str] = mapped_column(String(12), default="limit")
    qty: Mapped[Decimal] = mapped_column(Money)
    limit_price: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    tif: Mapped[str] = mapped_column(String(8), default="day")
    status: Mapped[str] = mapped_column(String(20))  # pending_submit|submitted|accepted|partially_filled|filled|canceled|rejected|expired|unknown
    filled_qty: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    filled_avg_price: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    purpose: Mapped[str] = mapped_column(String(32), default="entry")  # entry|exit:<reason>
    submitted_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(nullable=True)
    raw_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class Fill(Base):
    __tablename__ = "fills"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    trade_id: Mapped[str] = mapped_column(ForeignKey("trades.id"), index=True)
    execution_id: Mapped[str] = mapped_column(String(128), unique=True)
    side: Mapped[str] = mapped_column(String(4))
    qty: Mapped[Decimal] = mapped_column(Money)
    price: Mapped[Decimal] = mapped_column(Money)
    fees: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    filled_at: Mapped[datetime] = mapped_column()
    synthetic_id: Mapped[bool] = mapped_column(Boolean, default=False)  # id derived from order deltas when activities API unavailable


class Snapshot(Base):
    __tablename__ = "snapshots"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    taken_at: Mapped[datetime] = mapped_column(default=_now, index=True)
    session_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    cash: Mapped[Decimal] = mapped_column(Money)
    equity: Mapped[Decimal] = mapped_column(Money)
    buying_power: Mapped[Decimal] = mapped_column(Money)
    long_market_value: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    positions: Mapped[list] = mapped_column(JSON, default=list)
    source: Mapped[str] = mapped_column(String(12), default="broker")  # broker | fixture


class BenchmarkPoint(Base):
    """Price of the benchmark fund (SPY, an S&P 500 index fund) at the moment of an account snapshot.
    source: 'quote' (read live with the snapshot) or 'bars' (filled in later from Alpaca's own 5-minute bars)."""
    __tablename__ = "benchmark_points"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    taken_at: Mapped[datetime] = mapped_column(index=True)
    symbol: Mapped[str] = mapped_column(String(12), default="SPY")
    price: Mapped[Decimal] = mapped_column(Money)
    source: Mapped[str] = mapped_column(String(8), default="quote")


# ------------------------------------------------------------------ learning
class SourceStat(Base):
    __tablename__ = "source_stats"
    source_id: Mapped[str] = mapped_column(ForeignKey("news_sources.id"), primary_key=True)
    alpha: Mapped[Decimal] = mapped_column(Money, default=Decimal("3"))
    beta: Mapped[Decimal] = mapped_column(Money, default=Decimal("3"))
    observations: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    trades_attributed: Mapped[int] = mapped_column(Integer, default=0)
    events_evaluated: Mapped[int] = mapped_column(Integer, default=0)
    wins: Mapped[int] = mapped_column(Integer, default=0)
    losses: Mapped[int] = mapped_column(Integer, default=0)
    inconclusive: Mapped[int] = mapped_column(Integer, default=0)
    total_return_pct: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    multiplier: Mapped[Decimal] = mapped_column(Money, default=Decimal("1"))
    version: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(default=_now)


class LearningHistory(Base):
    __tablename__ = "learning_history"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    source_id: Mapped[str] = mapped_column(ForeignKey("news_sources.id"))
    trade_id: Mapped[str] = mapped_column(ForeignKey("trades.id"))
    attribution: Mapped[Decimal] = mapped_column(Money)
    outcome_metric: Mapped[str] = mapped_column(String(48))
    success_weight: Mapped[Decimal] = mapped_column(Money)
    before: Mapped[dict] = mapped_column(JSON)
    after: Mapped[dict] = mapped_column(JSON)
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    __table_args__ = (UniqueConstraint("source_id", "trade_id", name="uq_learn_once"),)


# ------------------------------------------------------------------ ops
class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    name: Mapped[str] = mapped_column(String(48), index=True)
    run_key: Mapped[str] = mapped_column(String(128), unique=True)  # idempotent enqueue
    due_at: Mapped[datetime] = mapped_column(index=True)
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending|running|done|failed
    lease_owner: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)


class Lock(Base):
    """Lease lock: serialises the decision engine across overlapping ticks/workers."""
    __tablename__ = "locks"
    name: Mapped[str] = mapped_column(String(48), primary_key=True)
    owner: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column()


class Heartbeat(Base):
    __tablename__ = "heartbeats"
    component: Mapped[str] = mapped_column(String(32), primary_key=True)
    at: Mapped[datetime] = mapped_column(default=_now)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class KV(Base):
    """Small durable key/value (circuit-breaker state, cursors)."""
    __tablename__ = "kv"
    key: Mapped[str] = mapped_column(String(96), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(default=_now, onupdate=_now)


class RiskIncident(Base):
    __tablename__ = "risk_incidents"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    kind: Mapped[str] = mapped_column(String(48))
    severity: Mapped[str] = mapped_column(String(8))  # info|warn|critical
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    trade_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    started_at: Mapped[datetime] = mapped_column(default=_now)
    resolved_at: Mapped[datetime | None] = mapped_column(nullable=True)


class CostEvent(Base):
    __tablename__ = "cost_events"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    day: Mapped[str] = mapped_column(String(10), index=True)
    provider: Mapped[str] = mapped_column(String(32))  # llm|news_api|market_data|hosting|email|infra
    units: Mapped[Decimal | None] = mapped_column(Money, nullable=True)
    unit_name: Mapped[str | None] = mapped_column(String(24), nullable=True)
    amount_usd: Mapped[Decimal | None] = mapped_column(Money, nullable=True)  # None == UNKNOWN (never zero-filled)
    basis: Mapped[str] = mapped_column(String(12))  # measured_usage|estimated|actual|unknown
    price_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)


class AuditEvent(Base):
    """Append-only. UPDATE/DELETE are blocked at ORM level (and by trigger in migrations on Postgres)."""
    __tablename__ = "audit_events"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    at: Mapped[datetime] = mapped_column(default=_now, index=True)
    kind: Mapped[str] = mapped_column(String(48), index=True)
    correlation_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    actor: Mapped[str] = mapped_column(String(64), default="system")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


@event.listens_for(AuditEvent, "before_update")
def _no_update(mapper, conn, target):
    raise RuntimeError("audit_events is append-only")


@event.listens_for(AuditEvent, "before_delete")
def _no_delete(mapper, conn, target):
    raise RuntimeError("audit_events is append-only")


def audit(s, kind: str, detail: dict | None = None, correlation_id: str | None = None, actor: str = "system") -> AuditEvent:
    e = AuditEvent(kind=kind, detail=detail or {}, correlation_id=correlation_id, actor=actor)
    s.add(e)
    return e
