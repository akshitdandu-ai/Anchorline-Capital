"""Transparent, configurable scoring. Weights are HYPOTHESES (not calibrated probabilities). A score never
triggers a trade by itself: it ranks candidates for the deterministic risk gate."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from .analyst import EventAnalysisModel
from .broker.base import Quote
from .models import NewsEvent
from .policy import Policy

D = Decimal
SCORING_VERSION = "v1"


@dataclass
class Scored:
    score: Decimal
    components: dict
    decision: str                       # BUY | NO_TRADE
    reasons: list[str] = field(default_factory=list)


def _clamp(x: float, lo=0.0, hi=1.0) -> float:
    return max(lo, min(hi, x))


def freshness(age_hours: float) -> float:
    return _clamp(0.6 + 0.4 * math.exp(-max(0.0, age_hours) / 6.0), 0.6, 1.0)     # 1.0 now -> ~0.6 after a day


def score_candidate(ev: NewsEvent, a: EventAnalysisModel, quote: Quote | None, adv: Decimal | None, source_mult: Decimal,
                    policy: Policy, now: datetime) -> Scored:
    reasons: list[str] = []
    if a.directional_bias != "bullish":
        reasons.append(f"direction is {a.directional_bias}: long-only system never shorts (informs exits/avoidance only)")
    if not a.actionable:
        reasons.append("analyst concluded not actionable")
    if not a.confirmed:
        reasons.append("event not confirmed")
    if source_mult < policy.min_source_multiplier:
        reasons.append(f"source reliability {source_mult:.2f} below policy minimum {policy.min_source_multiplier}")
    if quote is None:
        reasons.append("no quote: price/volume confirmation unavailable")
    if adv is None:
        reasons.append("no liquidity data")
    ev_quality = (1.0 if ev.kind == "official_disclosure" else 0.7) * a.confidence
    surprise = a.surprise if a.surprise is not None else 0.3                     # missing non-critical input => lower, not zero
    confirm = 0.0
    if quote is not None and quote.prev_close:
        r = float((quote.mid - quote.prev_close) / quote.prev_close * 100)
        if r > float(policy.max_gap_pct):
            confirm = 0.0
            reasons.append(f"already moved {r:.1f}% (chasing)")
        elif r < -1.0:
            confirm = 0.1
        else:
            confirm = _clamp(0.5 + r / 2.0 * 0.5 / 1.0, 0.3, 1.0)                  # mild confirming move scores higher
    liq = 0.0
    if adv is not None and quote is not None and quote.spread_bps is not None:
        liq = _clamp(math.log10(max(float(adv), 1.0) / float(policy.min_avg_dollar_volume)) / 2.0 + 0.5) * _clamp(1 - float(quote.spread_bps) / float(policy.max_spread_bps))
    comps = {"evidence": ev_quality, "materiality": a.materiality, "surprise": surprise, "confirmation": confirm, "liquidity": liq}
    w = {k: float(v) for k, v in policy.weights.items()}
    wsum = sum(w.values()) or 1.0
    base = sum(comps[k] * w.get(k, 0.0) for k in comps) / wsum
    age_h = ((now - ev.published_at).total_seconds() / 3600.0) if ev.published_at else 24.0
    fr = freshness(age_h)
    final = _clamp(base * float(source_mult) * fr)
    score = D(str(round(final, 4)))
    if score < policy.min_score:
        reasons.append(f"score {score} below threshold {policy.min_score}")
    return Scored(score=score, components={**{k: round(v, 4) for k, v in comps.items()}, "base": round(base, 4), "freshness": round(fr, 4),
                                           "source_multiplier": str(source_mult), "weights": {k: str(v) for k, v in policy.weights.items()},
                                           "scoring_version": SCORING_VERSION},
                  decision="NO_TRADE" if reasons else "BUY", reasons=reasons)
