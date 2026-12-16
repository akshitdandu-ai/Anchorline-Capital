# Trading strategy and risk management

## Entry requirements (all must hold; each failure is persisted as a reason)
1. A specific public event from a registered source with an accessible link; cluster-primary only; kind is official/original (not rumour/commentary); fresh (policy `event_max_age_hours`).
2. Analyst output validates (schema, verbatim evidence, ticker unchanged, confirmed, bullish, actionable).
3. Score ≥ `min_score` (default **0.60 — an uncalibrated judgement**, tunable by authenticated email) where score = weighted(evidence, materiality, surprise, price confirmation, liquidity) × source multiplier × freshness.
4. Deterministic gate: pilot session, entry window, no halt, no duplicate lifecycle/event, spread, gap/chasing, liquidity (`min_avg_dollar_volume`, IEX feed understates volume), quote freshness, asset tradable, sector/exposure/position-count caps.
5. Size from **actual cash** (never margin buying power) with reserve and slippage buffer; hard cap 10% per stock.

## Exits
Mandatory by close of session 3 (entry session = day 1) or pilot end; liquidation window then market-order escalation; stop-loss, take-profit, thesis invalidation, corrective trim if a position exceeds its cap; overdue exits (weekend/halt) are retried at the next opportunity and recorded as critical incidents. Exits run even when entries are blocked.

## Halts / blocks (entries only)
Broker unavailable/unreconciled, clock skew > 120 s, unknown policy, unexplained broker position, daily-loss/drawdown halt, circuit breaker (3 consecutive cycle failures). Seeking 20 round trips never overrides any gate; **trades are never forced**.

## Known limits
Scoring weights, thresholds and the learning prior are judgement, not fitted to data. The dashboard chart compares the account with SPY (S&P 500 fund) for display only; trade scoring and learning do not use it, so benchmark-adjusted outcomes remain unavailable. 20 round trips is unlikely given missed sessions (see below).
