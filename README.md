# Anchorline Capital — news-driven paper-trading pilot

Autonomous US-equity **paper-trading** system for the Anchorline Capital pilot (Alpaca paper account only,
USD 100,000 pretend capital, sessions 14–18 Dec 2026). Not investment advice.

## Status: work in progress

This repository is an in-progress build. **Nothing here has traded, emailed, or been deployed yet.**

| Component | State |
|---|---|
| Paper-only config guard (fails closed on live endpoints/keys) | written |
| Exchange calendar, holding-deadline logic (America/New_York, IST display) | written, spot-checked |
| Versioned, typed policy with immutable hard limits (10% cap, 3-session hold, cash floor) | written |
| Relational schema (22 tables, exact decimals, append-only audit) | written |
| Deterministic risk engine (sizing, entry gates, corrective sells) | written, spot-checked |
| Alpaca adapter, execution/exit lifecycle, news ingestion, analyst, learning | not started |
| Email control plane + daily reports | not started |
| Dashboards (Karthik / family / Anand) and API | not started |
| Tests, deployment, live verification | not started |

Known timing fact: the pilot began on 14 Dec 2026, before this build existed. Earlier sessions are missed and
will be reported as missed, never backfilled.

## Secrets
No credentials live in this repo. See `.env.example` for the variable names (placeholders only).
Paper keys and mailbox access go to the faculty only via the designated form.
