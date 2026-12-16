"""Versioned policy persistence. Every change is a new immutable PolicyVersion row."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import PolicyVersion, audit
from .policy import PILOT_WINDOW, Policy, apply_changes, diff_policies, policy_hash, policy_to_json


def latest_row(s: Session) -> PolicyVersion | None:
    return s.scalars(select(PolicyVersion).where(PolicyVersion.status == "applied").order_by(PolicyVersion.version.desc())).first()


def ensure_baseline(s: Session, now: datetime, pilot_start=None, pilot_end=None) -> PolicyVersion:
    row = latest_row(s)
    if row:
        return row
    kw: dict[str, Any] = {}
    if pilot_start:
        kw["pilot_start"] = pilot_start
    if pilot_end:
        kw["pilot_end"] = pilot_end
    vals = policy_to_json(Policy(**kw))
    row = PolicyVersion(version=1, values=vals, diff={}, source="baseline", effective_at=now, content_hash=policy_hash(vals),
                        previous_version=None, validation={"ok": True}, status="applied")
    s.add(row)
    audit(s, "policy.baseline", {"version": 1})
    s.flush()
    return row


def sync_operator_defaults(s: Session, now: datetime) -> PolicyVersion | None:
    """One-time, versioned alignment of a STILL-BASELINE policy (never touched by an authenticated email) to the code's current
    operator defaults (pilot window, holding rule). Never overrides an email-made change."""
    row = latest_row(s)
    if row is None or row.source not in ("baseline", "operator_config"):
        return None
    want = {"pilot_start": PILOT_WINDOW[0], "pilot_end": PILOT_WINDOW[1], "max_holding_sessions": 2,
            "cash_reserve_pct": Decimal("15"), "max_open_positions": 10, "max_total_exposure_pct": Decimal("85"),
            "entry_delay_minutes_after_open": 10, "max_new_positions_per_day": 8, "trim_above_pct": Decimal("9.5"),
            "min_price": Decimal("5"), "exclude_takeover_targets": True}
    have = Policy(**row.values)
    changes = {k: v for k, v in want.items() if getattr(have, k) != v}
    if not changes:
        return None
    pv, errs = apply_policy_change(s, changes, source="operator_config", now=now, operator=True)
    return pv


def current_policy(s: Session) -> tuple[Policy, int]:
    """Returns (policy, version). Raises if no valid policy exists (callers must then block entries: unknown policy)."""
    row = latest_row(s)
    if row is None:
        raise LookupError("no policy version stored")
    return Policy(**row.values), row.version


def apply_policy_change(s: Session, changes: dict[str, Any], *, source: str, now: datetime, email_id: str | None = None,
                        sender: str | None = None, received_at: datetime | None = None, operator: bool = False) -> tuple[PolicyVersion | None, list[str]]:
    row = latest_row(s)
    if row is None:
        raise LookupError("no baseline policy")
    cur = Policy(**row.values)
    new, errs = apply_changes(cur, changes, operator=operator)
    if errs or new is None:
        return None, errs
    vals = policy_to_json(new)
    diff = diff_policies(row.values, vals)
    if not diff:
        return None, ["no effective change (values already in force)"]
    pv = PolicyVersion(version=row.version + 1, values=vals, diff=diff, source=source, email_id=email_id, sender=sender,
                       received_at=received_at, effective_at=now, content_hash=policy_hash(vals), previous_version=row.version,
                       validation={"ok": True}, status="applied")
    s.add(pv)
    audit(s, "policy.applied", {"version": pv.version, "source": source, "diff": diff, "email_id": email_id})
    s.flush()
    return pv, []
