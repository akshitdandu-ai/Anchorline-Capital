# Deployment & runbook

## Environment variables (set in Vercel → Settings → Environment Variables; never commit)
`DATABASE_URL` (Neon **pooled** URL), `SESSION_SECRET`, `TICK_SECRET` (≥16 chars each), `ALPACA_KEY_ID`/`ALPACA_SECRET_KEY` (**paper** `PK…` keys), `GEMINI_API_KEY` (free, Google AI Studio; or `ANTHROPIC_API_KEY`, paid) with optional `LLM_PROVIDER`/`LLM_MODEL`, `SEC_USER_AGENT`, mail: `MAIL_ADDRESS`, `SMTP_*`, `IMAP_*`, `TRUSTED_AUTHSERV_IDS` (e.g. `mx.google.com` for Gmail), optional `LLM_PRICE_IN_PER_MTOK`/`LLM_PRICE_OUT_PER_MTOK`, `HOSTING_MONTHLY_USD`, and dashboard accounts `BOOTSTRAP_PASSWORD_KARTHIK|ANAND|ADMIN|FAMILY1|FAMILY2` (≥12 chars). See `.env.example`.

## Scheduling
Vercel Hobby cron is daily-only, so none is configured. Pick one: (a) always-on worker `python -m app.worker` (Dockerfile; most reliable), (b) external pinger calling `POST /internal/tick` with header `x-tick-secret` every minute (e.g. cron-job.org), (c) the bundled GitHub Actions `tick.yml` (needs repo secrets `TICK_URL`, `TICK_SECRET`; 5-minute minimum, may be delayed). Check `GET /readyz` and the dashboard System tab (heartbeats).

## Pre-open report
Scheduled for 08:45 ET (13:45 UTC in December, 19:15 IST), before the open, on every pilot session. If the engine first runs more than 10 minutes late, the report is still sent once and labelled **LATE**. Sessions before the engine existed are never backfilled.

## Runbook
- *Dashboard stale banner*: scheduler not ticking → check pinger/worker, `/readyz`.
- *Open incident `unexpected_position`*: a broker position the system did not create; it is quarantined and never traded or used for learning. Review in the Alpaca paper dashboard.
- *`exit_overdue`/`exit_blocked`*: exit retried each cycle; check halts/market state.
- *Mail*: `accepted` means the provider took it. Unauthenticated control emails are quarantined with an incident; nothing is applied.
- *Rotate secrets*: change env var, redeploy. Never paste keys into chat or the repo.


## Free LLM (Gemini) — what is and is not verified
`app/llm_gemini.py` calls Google's Generative Language REST API. Unit-tested against a fake HTTP transport (tests/test_gemini.py). **Live-checked once (16 Dec 2026) with the pilot key on synthetic text:** `gemini-3.1-flash-lite`, `gemini-3.5-flash-lite` and `gemini-3-flash-preview` returned schema-valid analyses in 2–6 s; `gemini-2.5-*` returned 404 for that key; `gemini-3.5-flash`/`gemini-flash-latest` timed out and `gemini-3.6-flash` returned 503. Quality on real filings and sustained-load quota behaviour are not yet verified. Free-tier keys have per-model per-minute/per-day quotas, so the adapter falls back across models (each has its own quota) and, if all are exhausted, treats it as *transient*: the event stays `new` and is retried next cycle; nothing is rejected or traded on a failed analysis. A free key cannot be guaranteed never to fail; a free-tier model is weaker than Claude, and the deterministic validators/risk gates still decide every order. Free-tier prompts may be used by Google to improve products; news text is public.


## Dashboard access mode (owner decision, 16 Dec 2026)
`DASHBOARD_ACCESS=open` removes the sign-in. Visitors pick a view (Owner summary, Investment Head, or one family) from a drop-down. This is a **deliberate deviation from brief section 9.4** ("each family representative can only access their own family"): with no login, **anyone with the link can open any view, including every family's share and the Investment Head's evidence and costs.** Mitigations: guests are read-only; they can never obtain the admin role; `/internal/tick` and `/internal/test-mail` still need `TICK_SECRET`; email metadata is hidden from the open System view; a warning banner is always shown. Default is `login` (role-based, passwords from `BOOTSTRAP_PASSWORD_*`); set `DASHBOARD_ACCESS=login` and the five passwords to restore the brief's separation. Tests: `tests/test_api.py::test_open_access_*`.


## Alignment with the reference build (owner decision, 16 Dec 2026)
The owner asked to follow `harshitsinha-boop/anchorline-pilot`, whose build states the submission deadline moved and the pilot runs **16–23 Dec 2026** (six sessions: 16, 17, 18, 21, 22, 23; 19–20 Dec is a weekend). *This extension is taken from that repo and the owner's instruction; it is not independently confirmed by the original brief, which said 14–18 Dec.* Adopted here (design only, no code copied):
- Window 16–23 Dec (`policy.PILOT_WINDOW`; immutable envelope 14–23 Dec). A still-baseline production policy is aligned once, as a versioned `operator_config` change; an email-made policy is never overridden.
- Pre-open report 08:45 ET (19:15 IST). Final report after the close on 23 Dec.
- Hold ≤ 2 trading days, never across a weekend/holiday gap (`no_weekend_hold`): a Friday entry is closed the same Friday.
- Story rules (deterministic, fail closed): older than 18 h before the open or 2 h intraday is not used; third-party stories must name the registered company behind the ticker (the Tesco/TSCO trap) and their link must open (HTTP 200), be English, not paywalled, and carry the headline.
- Also adopted: one-time confirmation codes for emails that would weaken core protections (cash reserve <5%, daily-loss halt >10%, stop loss >10%, max position >20%): the system replies with a 4-digit code, the control sender must reply `CONFIRM nnnn` within 24 h (5 attempts, code stored hashed); requests that break an immutable hard limit are still refused outright and never confirmable. Email commands `PAUSE`, `RESUME`, `PAUSE AND CLOSE` (exact text, authenticated control sender only; paused = no new entries, exits still run; close = market-sell everything). Trust-weighted sizing: `base% x (0.5+conviction) x (0.5+source trust) x exposure`, still bounded by the 10% cap, cash floor and exposure limits, plus a floor that refuses sources whose learned trust is below `min_source_trust`. Extra sources: SEC Form 4 insider purchases, PR Newswire, FDA press releases, Finnhub company news (only if `FINNHUB_API_KEY` is set). `/status` and `/verify` pages (`/api/status`, `/api/verify`): job last/next run, failures, data age, source health, pause state, unconfirmed orders; steps and ids for comparing the site to Alpaca, and the running commit (`VERCEL_GIT_COMMIT_SHA`).
**Unverified live:** the four new sources are tested only against fixtures (real payload formats not seen), the link check has not been run against real pages, and the confirmation-code and pause flows have not been exercised with real mail. Watch `/status` after the first trading day.
