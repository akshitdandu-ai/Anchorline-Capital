"""Normalise -> validate -> dedupe -> cluster -> persist. Rejections are persisted WITH a reason (auditable)."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import NewsEvent, NewsSource, audit
from ..policy import Policy
from .normalize import canonical_url, classify_kind, content_hash, jaccard, tokens
from .sources import RawItem
from .tickers import TickerResolver

FUTURE_SKEW = timedelta(minutes=5)
CLUSTER_WINDOW = timedelta(hours=12)
CLUSTER_SIM = 0.5


def ingest_items(s: Session, items: list[RawItem], resolver: TickerResolver, policy: Policy, now: datetime) -> dict:
    stats = {"new": 0, "duplicate": 0, "rejected": 0, "clustered": 0}
    for it in items:
        src = s.get(NewsSource, it.source_id)
        if src is None:
            continue
        url = canonical_url(it.url)
        ch = content_hash(it.headline, it.url)
        if s.scalars(select(NewsEvent.id).where(NewsEvent.source_id == it.source_id, NewsEvent.canonical_url == url)).first():
            stats["duplicate"] += 1
            continue
        reject = None
        if it.published_at is None:
            reject = "missing publication timestamp"
        elif it.published_at > now + FUTURE_SKEW:
            reject = "future-dated headline"
        elif now - it.published_at > timedelta(hours=policy.event_max_age_hours):
            reject = f"stale (> {policy.event_max_age_hours}h old)"
        elif not url.startswith("https://"):
            reject = "unverifiable link"
        ticker, terr = (None, None)
        if it.cik is not None:
            ticker, terr = resolver.from_cik(it.cik)
        elif it.symbols:
            ticker, terr = resolver.from_symbols(it.symbols)
        elif src.category != "official_macro":
            terr = "no ticker"
        kind = classify_kind(src.category, it.headline)
        if reject is None and src.category != "official_macro" and ticker is None:
            reject = terr or "no ticker"
        if reject is None and kind in ("rumour", "commentary"):
            reject = f"{kind}: not actionable on its own"
        ev = NewsEvent(source_id=it.source_id, provider_id=it.provider_id, canonical_url=url, headline=it.headline[:1000],
                       publisher=it.publisher, kind=kind, published_at=it.published_at, first_seen_at=now, fetched_at=now,
                       content_hash=ch, excerpt=(it.body or "")[:4000] or None, tickers=list(it.symbols or ([ticker] if ticker else [])),
                       ticker=ticker, sector=resolver.sector(ticker) if ticker else None, form_type=it.form_type,
                       accession=it.accession, status="rejected" if reject else "new", reject_reason=reject)
        s.add(ev)
        try:
            s.flush()
        except IntegrityError:
            s.rollback()
            stats["duplicate"] += 1
            continue
        if reject:
            stats["rejected"] += 1
            audit(s, "news_rejected", {"url": url, "reason": reject, "headline": it.headline[:120]})
            continue
        if assign_cluster(s, ev):
            stats["clustered"] += 1
        stats["new"] += 1
        audit(s, "news_ingested", {"event_id": ev.id, "ticker": ev.ticker, "source": ev.source_id, "cluster": ev.cluster_id})
    s.commit()
    return stats


def assign_cluster(s: Session, ev: NewsEvent) -> bool:
    """Same company + near-in-time + similar headline (or same accession) => one cluster. Syndication is not
    independent confirmation: only the cluster primary can ever become a trade."""
    if ev.published_at is None or ev.ticker is None:
        ev.cluster_id = ev.id
        return False
    lo, hi = ev.published_at - CLUSTER_WINDOW, ev.published_at + CLUSTER_WINDOW
    mine = tokens(ev.headline)
    peers = s.scalars(select(NewsEvent).where(NewsEvent.ticker == ev.ticker, NewsEvent.id != ev.id, NewsEvent.status != "rejected",
                                             NewsEvent.published_at >= lo, NewsEvent.published_at <= hi)).all()
    for p in peers:
        if (ev.accession and p.accession == ev.accession) or jaccard(mine, tokens(p.headline)) >= CLUSTER_SIM:
            ev.cluster_id = p.cluster_id or p.id
            members = [p] + [e for e in peers if e.cluster_id == ev.cluster_id and e.id != p.id]
            members.append(ev)
            primary = sorted(members, key=lambda e: (e.kind != "official_disclosure", e.published_at or now_min(), e.first_seen_at))[0]
            for m in members:
                m.cluster_id = ev.cluster_id
                m.is_cluster_primary = (m.id == primary.id)
                if m.id != primary.id and m.status == "new":
                    m.status = "duplicate"
            return True
    ev.cluster_id = ev.id
    return False


def now_min() -> datetime:
    from datetime import timezone
    return datetime.min.replace(tzinfo=timezone.utc)
