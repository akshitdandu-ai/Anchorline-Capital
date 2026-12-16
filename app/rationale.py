"""Deterministic written rationale from VALIDATED fields only (no free-form model text is trusted for numbers)."""
from __future__ import annotations

import hashlib

from datetime import datetime
from decimal import Decimal

from .analyst import EventAnalysisModel
from .models import NewsEvent
from .policy import Policy


def build_entry_rationale(ev: NewsEvent, a: EventAnalysisModel, score: Decimal, comps: dict, policy: Policy, source_mult: Decimal) -> tuple[dict, str]:
    content = {
        "stock": a.company_name, "ticker": ev.ticker, "news_event": ev.headline, "news_source": ev.publisher or ev.source_id,
        "source_kind": ev.kind, "source_url": ev.canonical_url, "event_published_at": ev.published_at.isoformat() if ev.published_at else None,
        "event_id": ev.id, "news_text_sha256": hashlib.sha256((ev.excerpt or "").encode("utf-8")).hexdigest(), "reason_for_entry": a.conclusion, "what_is_new": a.what_is_new, "expected_direction": a.directional_bias,
        "expected_catalyst": a.expected_catalyst, "expected_holding_period": f"<= {policy.max_holding_sessions} trading sessions (entry session = day 1)",
        "evidence_excerpt": a.evidence_excerpt, "financial_implications": a.financial_implications, "priced_in_assessment": a.priced_in_assessment,
        "exit_conditions": {"stop_loss_pct": str(policy.stop_loss_pct), "take_profit_pct": str(policy.take_profit_pct),
                            "thesis_invalidation": "contradicting material news", "time": "mandatory by close of session 3 / pilot end"},
        "risk_factors": a.risks, "ways_trade_could_fail": [a.counter_thesis] + a.contradictory_evidence,
        "link_note": getattr(ev, "link_note", None), "confidence": a.confidence, "score": str(score), "score_components": comps, "source_reliability_multiplier": str(source_mult),
    }
    text = (f"BUY {ev.ticker} ({a.company_name}) because: {a.conclusion} | Event: \"{ev.headline}\" via {content['news_source']} "
            f"({ev.canonical_url}), published {content['event_published_at']}. Evidence: \"{a.evidence_excerpt}\" | Expected: {a.directional_bias}, "
            f"catalyst: {a.expected_catalyst}. Could fail because: {a.counter_thesis}. Exits: stop {policy.stop_loss_pct}% / target {policy.take_profit_pct}% / "
            f"deadline session {policy.max_holding_sessions}. Score {score} (confidence {a.confidence}, source multiplier {source_mult})."
            + (f" Note: {content['link_note']}." if content["link_note"] else ""))
    return content, text
