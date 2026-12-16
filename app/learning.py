"""Source-reliability learning from CLOSED trades. Idempotent per (source, trade).

Outcome metric (predeclared): net return after costs > 0 => success. Inconclusive band => half credit.
Benchmark-adjusted return is NOT available in v1 (no benchmark feed wired); that is flagged on every update.
Reliability = alpha/(alpha+beta) from Beta(3,3) prior, mapped to a bounded multiplier in [0.7, 1.2];
neutral (1.0) until MIN_OBS fractional observations. Never touches risk limits.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import LearningHistory, NewsEvent, SourceStat, Trade, audit

D = Decimal
PRIOR_ALPHA = D("3")
PRIOR_BETA = D("3")
MIN_OBS = D("3")
INCONCLUSIVE_BAND_PCT = D("0.05")
PRIMARY_SHARE = D("0.7")
MULT_MIN, MULT_MAX = D("0.7"), D("1.2")


def reliability(alpha: Decimal, beta: Decimal) -> Decimal:
    return alpha / (alpha + beta)


def multiplier_from(alpha: Decimal, beta: Decimal, observations: Decimal) -> Decimal:
    if observations < MIN_OBS:
        return D("1")
    rel = reliability(alpha, beta)
    m = D("1") - (D("0.5") - rel) * D("0.6") if rel < D("0.5") else D("1") + (rel - D("0.5")) * D("0.4")
    return max(MULT_MIN, min(MULT_MAX, m))


def get_stat(s: Session, source_id: str) -> SourceStat:
    st = s.get(SourceStat, source_id)
    if st is None:
        st = SourceStat(source_id=source_id, alpha=PRIOR_ALPHA, beta=PRIOR_BETA, observations=D("0"), multiplier=D("1"))
        s.add(st)
        s.flush()
    return st


def source_trust(s: Session, source_id: str) -> tuple[Decimal, Decimal]:
    """(Beta mean in [0,1], observations). Neutral 0.5 with 0 observations."""
    st = s.get(SourceStat, source_id)
    return (reliability(st.alpha, st.beta), st.observations) if st else (D("0.5"), D("0"))


def source_multiplier(s: Session, source_id: str) -> Decimal:
    st = s.get(SourceStat, source_id)
    return st.multiplier if st else D("1")


def attribution(s: Session, trade: Trade) -> dict[str, Decimal]:
    """Fractional weights summing to 1: primary source vs corroborating (independent) sources."""
    ev = s.get(NewsEvent, trade.event_id) if trade.event_id else None
    if ev is None:
        return {}
    others = set()
    if ev.cluster_id:
        for e in s.scalars(select(NewsEvent).where(NewsEvent.cluster_id == ev.cluster_id, NewsEvent.id != ev.id)):
            if e.source_id != ev.source_id:
                others.add(e.source_id)
    if not others:
        return {ev.source_id: D("1")}
    w = {ev.source_id: PRIMARY_SHARE}
    share = (D("1") - PRIMARY_SHARE) / len(others)
    for o in sorted(others):
        w[o] = share
    return w


def update_on_close(s: Session, trade: Trade) -> list[dict]:
    """Apply one learning update per (source, trade). Replays are no-ops. Quarantined/unexplained trades never teach."""
    if trade.state != "closed" or trade.quarantined or trade.return_pct is None:
        return []
    out = []
    ret = trade.return_pct
    if abs(ret) <= INCONCLUSIVE_BAND_PCT:
        succ, bucket = D("0.5"), "inconclusive"
    elif ret > 0:
        succ, bucket = D("1"), "wins"
    else:
        succ, bucket = D("0"), "losses"
    for source_id, w in attribution(s, trade).items():
        if s.scalars(select(LearningHistory.id).where(LearningHistory.source_id == source_id, LearningHistory.trade_id == trade.id)).first():
            continue
        st = get_stat(s, source_id)
        before = {"alpha": str(st.alpha), "beta": str(st.beta), "obs": str(st.observations), "multiplier": str(st.multiplier)}
        st.alpha += w * succ
        st.beta += w * (D("1") - succ)
        st.observations += w
        st.trades_attributed += 1
        st.total_return_pct += ret * w
        setattr(st, bucket, getattr(st, bucket) + 1) if bucket != "inconclusive" else setattr(st, "inconclusive", st.inconclusive + 1)
        st.multiplier = multiplier_from(st.alpha, st.beta, st.observations)
        st.version += 1
        after = {"alpha": str(st.alpha), "beta": str(st.beta), "obs": str(st.observations), "multiplier": str(st.multiplier)}
        reason = (f"trade {trade.ticker} net return {ret:.2f}% -> {bucket}; attribution {w}; "
                  f"n={st.observations} fractional obs; benchmark-adjusted outcome unavailable (flagged); "
                  f"{'neutral multiplier until n>=3' if st.observations < MIN_OBS else 'bounded multiplier applied'}")
        s.add(LearningHistory(source_id=source_id, trade_id=trade.id, attribution=w, outcome_metric="net_return_gt_0",
                              success_weight=succ, before=before, after=after, reason=reason))
        audit(s, "source_weight_updated", {"source": source_id, "before": before, "after": after, "trade": trade.id},
              correlation_id=trade.correlation_id)
        out.append({"source": source_id, "before": before, "after": after})
    return out
