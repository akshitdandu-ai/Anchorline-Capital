# Anchorline Capital — news-driven paper-trading pilot

Autonomous US-equity **paper-trading** system for the Anchorline Capital pilot (Alpaca paper account only,
USD 100,000 pretend capital, sessions 16–23 Dec 2026, six US trading days). Not investment advice.

## Status (honest)

**Built and tested on synthetic/fake data (101 automated tests pass). NOT yet run live: no Alpaca paper keys,
Anthropic key, or app mailbox credentials have been supplied to the deployment, so nothing has traded or been emailed
by the deployed system.** A hosted instance exists but fails closed (HTTP 503 "not configured") until environment
variables are set; see `docs/DEPLOYMENT.md`.

| Component | State |
|---|---|
| Paper-only guard, calendar, policy, risk engine, executor/exit lifecycle, learning | implemented; simulation-tested |
| News ingestion (EDGAR/Fed/Alpaca), analyst validation, ranking, rationale | implemented; parsers tested on SYNTHETIC fixtures only |
| Email control plane (auth, forgery/injection/replay/loop tests), reports, idempotent send | implemented; FakeMail-tested, real IMAP/SMTP unverified |
| Scheduler (DB leases), worker, serverless tick endpoint | implemented; simulation-tested |
| API + role dashboards (Karthik / family / Anand / admin) | implemented; browser-checked on labelled fixture data |
| Alpaca adapter, EDGAR/Fed/Alpaca-news live fetch, Anthropic call, SMTP/IMAP | **unverified live** (credentials/network needed) |
| Postgres append-only trigger for audit table, migrations tool (Alembic) | not done (schema is created at startup) |

Timing: the pilot window is 16–23 Dec 2026 (see docs/DEPLOYMENT.md, "Alignment with the reference build"). The system went live on
16 Dec 2026, so the first session is covered from go-live; sessions are never backfilled. 20 round trips is unlikely in six
sessions; the system never forces trades.

Docs: `docs/ARCHITECTURE.md`, `docs/TRADING_AND_RISK.md`, `docs/DEPLOYMENT.md`, `docs/TESTING.md`.

## Secrets
No credentials live in this repo. See `.env.example` for the variable names (placeholders only).
Paper keys and mailbox access go to the faculty only via the designated form.
