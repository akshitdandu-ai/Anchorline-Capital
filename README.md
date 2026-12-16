# Anchorline Capital — news-driven paper-trading pilot

Autonomous US-equity **paper-trading** system for the Anchorline Capital pilot (Alpaca paper account only,
USD 100,000 pretend capital, sessions 16–23 Dec 2026, six US trading days). Not investment advice.

## Status (honest)

**Built and tested on synthetic/fake data (138 automated tests pass), then deployed on Vercel with a Neon Postgres database,
a free Gemini model, a Gmail mailbox (IMAP/SMTP) and an every-5-minutes external cron tick.** Confirmed live so far: database,
scheduler ticks, mailbox login (IMAP), a test email sent (SMTP) and received, the Alpaca paper account read (ACTIVE, USD 100,000),
Gemini structured analysis on synthetic input. **Not yet confirmed live: any Alpaca order, real news-feed payloads (EDGAR, Fed,
Alpaca news, Form 4, PR Newswire, FDA, Finnhub), the link check on real pages, a real policy email from squad_1, or a full
trading day.** The system trades only when `/readyz` reports `ready_to_trade: true` (this needs `SEC_USER_AGENT`).

| Component | State |
|---|---|
| Paper-only guard, calendar, policy, risk engine, executor/exit lifecycle, learning | implemented; simulation-tested |
| News ingestion (EDGAR/Fed/Alpaca), analyst validation, ranking, rationale | implemented; parsers tested on SYNTHETIC fixtures only |
| Email control plane (auth, forgery/injection/replay/loop tests), reports, idempotent send | implemented; FakeMail-tested, real IMAP/SMTP unverified |
| Scheduler (DB leases), worker, serverless tick endpoint | implemented; simulation-tested |
| API + role dashboards (Karthik / family / Anand / admin) | implemented; browser-checked on labelled fixture data |
| Extra sources (Form 4, PR Newswire, FDA, Finnhub), confirmation codes, PAUSE/RESUME/PAUSE AND CLOSE, trust-weighted sizing, `/status`, `/verify` | implemented; fixture/simulation-tested, live behaviour unverified |
| Alpaca order flow, live news payloads, Gemini under real load, real squad_1 email auth | **unverified live** |
| Postgres append-only trigger for audit table, migrations tool (Alembic) | not done (schema is created at startup) |

Timing: the pilot window is 16–23 Dec 2026 (see docs/DEPLOYMENT.md, "Alignment with the reference build"). The system went live on
16 Dec 2026, so the first session is covered from go-live; sessions are never backfilled. 20 round trips is unlikely in six
sessions; the system never forces trades.

Docs: `docs/ARCHITECTURE.md`, `docs/TRADING_AND_RISK.md`, `docs/DEPLOYMENT.md`, `docs/TESTING.md`.

## Secrets
No credentials live in this repo. See `.env.example` for the variable names (placeholders only).
Paper keys and mailbox access go to the faculty only via the designated form.
