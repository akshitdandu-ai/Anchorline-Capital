# Requirement → code → test → status

Status: **T** = implemented and simulation-tested, **L** = needs live verification/credentials, **X** = not done.

| Brief requirement | Code | Test | Status |
|---|---|---|---|
| Paper trading only; never live funds | `config.assert_paper_only`, `broker/alpaca.py` | `test_core` (guard) | T (L: real Alpaca) |
| USD 100,000 pretend capital | `config.INITIAL_CAPITAL`, `queries.portfolio` | `test_api` | T |
| Entry needs a specific public news event + persisted reason + source link | `analyst.py`, `rationale.py`, `execution.try_enter` | `test_analyst`, `test_e2e` | T (L: real feeds) |
| No stock > 10% of portfolio | `policy.HARD_MAX_POSITION_PCT`, `risk.size_buy`, corrective sells | `test_core`, `test_execution` | T |
| Sell within 3 trading days (entry session = day 1); default hold is **2 days and never over a weekend** (immutable ceiling stays 3) | `clock.exit_deadline_session`, `policy.no_weekend_hold`, `execution.manage_exits` | `test_core`, `test_execution` | T |
| Cash never exhausted; no margin | `risk.size_buy` (actual cash, reserve, buffer) | `test_core` | T |
| Seek 20 round trips, never force | `queries.round_trips`, all gates | `test_e2e` | T |
| Learn source weights after completed trades | `learning.py` | `test_core` | T |
| Daily pre-open email (actual vs plan, outcomes, no-trade reasons) | `reports.py`, `scheduler.py` | `test_e2e` | T (L: real SMTP) |
| Missed sessions disclosed, never backfilled | `reports.gather`, `scheduler.plan_fixed` | `test_e2e` | T |
| Policy changes from squad_1, authenticated, prospective | `mail/auth.py`, `mail/inbound.py`, `policy_store.py` | `test_mail` | T (L: real Gmail headers; no squad_1 mail exists in the connected mailbox yet) |
| Weakening policy emails need a one-time confirmation code; PAUSE / RESUME / PAUSE AND CLOSE commands (reference-build extension, owner-requested) | `mail/inbound.py`, `service.control_state`, `execution.manage_exits` | `test_mail`, `test_execution` | T (L: real mail flow) |
| Source trust weights sizing and gates entries (learned, bounded) | `risk.size_buy`, `learning.source_trust`, `service.evaluate_and_enter` | `test_core` | T (L: no real trade history yet) |
| Extra news sources: Form 4, PR Newswire, FDA, Finnhub | `news/extra.py`, `news/fetchers.py` | `test_news_extra` | T on fixtures only (L: real payloads unseen) |
| `/status` and `/verify` pages for reviewers | `queries.status_report/verify_report`, `api.py`, `web/app.js` | `test_api` | T |
| Other emails are not commands; injection/forgery safe | `mail/inbound.py` | `test_mail` | T |
| Dashboards: Karthik / family (own share) / Anand (**DEVIATION: owner chose open access, no passwords; see docs/DEPLOYMENT.md**) | `api.py`, `web/` | `test_api`, browser check | T |
| Server-side family filtering | `queries.family_view`, `api.family` | `test_api` | T |
| Daily costs, unknown ≠ 0 | `queries.costs`, `analyst` cost events | `test_analyst`, `test_e2e` | T (hosting/email unknown unless configured) |
| No fake data; fixtures labelled | `snapshots.source`, banners | `test_api` | T |
| No secrets in repo/dashboard | `.env.example`, env-only accounts | `test_api` | T |
| Idempotent orders, no duplicates on timeout | `execution._submit/_resolve_unknown` | `test_execution` | T (L: Alpaca client-id lookup) |
| Append-only audit | ORM guard + Postgres trigger (`db.install_pg_guards`) | trigger verified on Neon | T |
| Postgres schema | `models.py` | DDL applied to Neon branch, 23 tables | T |
| Deployed, reachable | Vercel `anchorline-capital-ten.vercel.app` | `/healthz` returns 503 until env vars set (fails closed) | **partial: needs credentials** |
| Live end-to-end paper trade | – | – | **X (blocked on credentials)** |
