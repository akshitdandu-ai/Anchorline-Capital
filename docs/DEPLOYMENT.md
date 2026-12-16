# Deployment & runbook

## Environment variables (set in Vercel → Settings → Environment Variables; never commit)
`DATABASE_URL` (Neon **pooled** URL), `SESSION_SECRET`, `TICK_SECRET` (≥16 chars each), `ALPACA_KEY_ID`/`ALPACA_SECRET_KEY` (**paper** `PK…` keys), `GEMINI_API_KEY` (free, Google AI Studio; or `ANTHROPIC_API_KEY`, paid) with optional `LLM_PROVIDER`/`LLM_MODEL`, `SEC_USER_AGENT`, mail: `MAIL_ADDRESS`, `SMTP_*`, `IMAP_*`, `TRUSTED_AUTHSERV_IDS` (e.g. `mx.google.com` for Gmail), optional `LLM_PRICE_IN_PER_MTOK`/`LLM_PRICE_OUT_PER_MTOK`, `HOSTING_MONTHLY_USD`, and dashboard accounts `BOOTSTRAP_PASSWORD_KARTHIK|ANAND|ADMIN|FAMILY1|FAMILY2` (≥12 chars). See `.env.example`.

## Scheduling
Vercel Hobby cron is daily-only, so none is configured. Pick one: (a) always-on worker `python -m app.worker` (Dockerfile; most reliable), (b) external pinger calling `POST /internal/tick` with header `x-tick-secret` every minute (e.g. cron-job.org), (c) the bundled GitHub Actions `tick.yml` (needs repo secrets `TICK_URL`, `TICK_SECRET`; 5-minute minimum, may be delayed). Check `GET /readyz` and the dashboard System tab (heartbeats).

## Pre-open report
Scheduled for 09:00 ET (14:00 UTC in December). If the engine first runs later, the report is still sent once and labelled **LATE**. Sessions 14 and 15 Dec had no system activity and are disclosed in the report; they are never backfilled.

## Runbook
- *Dashboard stale banner*: scheduler not ticking → check pinger/worker, `/readyz`.
- *Open incident `unexpected_position`*: a broker position the system did not create; it is quarantined and never traded or used for learning. Review in the Alpaca paper dashboard.
- *`exit_overdue`/`exit_blocked`*: exit retried each cycle; check halts/market state.
- *Mail*: `accepted` means the provider took it. Unauthenticated control emails are quarantined with an incident; nothing is applied.
- *Rotate secrets*: change env var, redeploy. Never paste keys into chat or the repo.


## Free LLM (Gemini) — what is and is not verified
`app/llm_gemini.py` calls Google's Generative Language REST API. Verified only against a **fake HTTP transport** (tests/test_gemini.py); no live call has been made. Free-tier keys have per-model per-minute/per-day quotas, so the adapter falls back across models (each has its own quota) and, if all are exhausted, treats it as *transient*: the event stays `new` and is retried next cycle; nothing is rejected or traded on a failed analysis. A free key cannot be guaranteed never to fail; a free-tier model is weaker than Claude, and the deterministic validators/risk gates still decide every order. Free-tier prompts may be used by Google to improve products; news text is public.
