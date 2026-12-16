# Testing plan and status

Run: `pip install -r requirements-dev.txt && python -m pytest -q` (135 tests at time of writing, all on SYNTHETIC/FAKE data).

| Area | Covered by simulation | NOT verified live |
|---|---|---|
| Paper guard, risk sizing, calendar, policy bounds, learning math | `tests/test_core.py` | – |
| Order lifecycle: timeout-after/before accept, partial fills, restart/crash recovery, quarantine, forced/overdue exits, halts, outage | `tests/test_execution.py` (FakeBroker) | Alpaca adapter behaviour (no keys in build env) |
| News parsing/dedupe/clustering/SSRF, analyst validation, cost recording | `tests/test_news.py`, `tests/test_analyst.py` (synthetic fixtures) | Real EDGAR/Fed/Alpaca payloads; real Anthropic call |
| Email auth/forgery/injection/replay/loop/hard limits/ack/idempotent send | `tests/test_mail.py` (FakeMail) | Real IMAP/SMTP, real Gmail `Authentication-Results` format |
| Form 4 / PR Newswire / FDA / Finnhub parsers, Gemini client, confirmation codes, pause commands, trust sizing, `/status` + `/verify` | `tests/test_news_extra.py`, `tests/test_gemini.py`, `tests/test_mail.py`, `tests/test_core.py`, `tests/test_api.py` | Real payloads of the four new sources, real Gemini load, real confirmation-code and pause mail |
| Orchestration, scheduler leases, late-report disclosure, breaker | `tests/test_e2e.py` | A full live trading day |
| API auth, CSRF, role gates, family filtering, tick auth | `tests/test_api.py` | Hosted deployment under load |
| Dashboard | Manual Chromium screenshots on labelled fixture data | Accessibility audit with assistive tech |

Live verification checklist (needs credentials): Alpaca account/clock/order/cancel round trip with a tiny paper order; EDGAR fetch with `SEC_USER_AGENT`; one analysis call; send a test email to **the owner's own address**, not faculty; send a real policy email from the control sender and confirm `dkim/dmarc=pass` is accepted with the real `TRUSTED_AUTHSERV_IDS`.
