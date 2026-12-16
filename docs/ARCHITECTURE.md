# System architecture (PRD + SYSTEM_ARCHITECTURE + DATABASE_SCHEMA summary)

**Purpose.** Autonomous, news-driven US-equity **paper** trading pilot for Anchorline Capital (Alpaca paper only, pretend USD 100,000). Pilot sessions 16–23 Dec 2026 (America/New_York; the original brief said 14–18 Dec, the owner followed the extended window of the reference build), displayed in ET and IST.

## Components
| Layer | Module | Notes |
|---|---|---|
| Config & guard | `app/config.py` | Fails closed unless `TRADING_MODE=paper`, base URL exactly `https://paper-api.alpaca.markets`, key starts `PK`. `BROKER=fake` only in dev/test. |
| Clock | `app/clock.py` | XNYS calendar; handles holidays/early closes; ET/IST display. |
| Policy | `app/policy.py`, `app/policy_store.py` | Immutable hard limits (10% cap, 3-session hold, cash floor, pilot window) + amendable allowlist; every change is a new `policy_versions` row. |
| News | `app/news/*` | SEC EDGAR 8-K (primary), Fed RSS (macro context only), Alpaca news. SSRF-safe fetch, dedupe, clustering (syndication ≠ confirmation), rumour/commentary rejected. |
| Analyst | `app/analyst.py` | LLM *proposes* a schema-validated analysis; code *disposes*: ticker immutable, evidence must be verbatim in source, no unconfirmed actionable. |
| Ranking/risk | `app/ranking.py`, `app/risk.py` | Transparent score; deterministic sizing `min(target, cap, actual cash − reserve − buffer, exposure/sector/risk-budget limits)`; margin buying power is never used. |
| Execution | `app/execution.py`, `app/broker/*` | Persist intent → idempotent limit order (`client_order_id`) → reconcile. Timeouts are resolved by client id, never blindly retried. Unexplained broker positions are quarantined. |
| Learning | `app/learning.py` | Beta shrinkage, fractional attribution, neutral until 3 observations, bounded 0.7–1.2, idempotent per (source, trade). |
| Orchestration | `app/service.py`, `app/scheduler.py` | reconcile → policy → health → exits (always) → ingest → analyse → rank → enter. DB jobs with leases + engine lock. Never backfills. |
| Email | `app/mail/*`, `app/reports.py` | IMAP/SMTP adapters. Inbound: control sender only, trusted `Authentication-Results` (aligned DKIM/DMARC), loop guards, dedupe, deterministic parser, ack. Outbound: idempotent, “accepted” ≠ “delivered”. |
| API/UI | `app/api.py`, `web/` | Role-scoped JSON API; static SPA. Family view filtered server-side from the session, never from request parameters. |

## Hosting model
Engine = `/internal/tick` (guarded by `TICK_SECRET`) or `python -m app.worker` (always-on, preferred). Both use the same DB lease lock, so overlap is safe. Deliberate deviation from a Next.js/Redis stack: fewer moving parts, no build step, DB-backed jobs.

## Schema
22 tables, see `app/models.py` (users, families, family_allocations, policy_versions, emails, news_sources, news_events, event_analyses, opportunities, trades, trade_rationales, orders, fills, snapshots, source_stats, learning_history, jobs, locks, heartbeats, kv, risk_incidents, cost_events, audit_events). Money is `NUMERIC` (Decimal), timestamps are UTC-aware. `audit_events` is append-only at ORM level (a Postgres trigger is **not yet** installed — listed as a limitation).

## Roles
Investment Head (Karthik): full evidence + daily costs. Family Representative: own share only. Owner (Anand): plain-language summary. System Admin: system/health/costs. Accounts exist only if a `BOOTSTRAP_PASSWORD_*` env var is set.
