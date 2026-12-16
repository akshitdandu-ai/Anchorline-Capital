"""DB-backed scheduler with leases. Driven by a worker loop OR by an external pinger calling /internal/tick.

Schedule is derived from the XNYS calendar in America/New_York (never hardcoded IST times). Jobs are idempotent by run_key.
NEVER backfills: fixed jobs are only planned for today's session onward; a late job runs once and says it was late.
"""
from __future__ import annotations

import logging
import os
import time
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import clock, service
from .models import Job, Lock, audit
from .policy_store import current_policy, sync_operator_defaults
from .reports import send_report

log = logging.getLogger("anchorline.sched")
LEASE_S = 240
PREOPEN_ET = (8, 45)      # 08:45 ET = 19:15 IST, before the open (reference build)
LATE_AFTER = timedelta(minutes=10)
BACKOFF = [30, 60, 120, 300, 600]


def acquire_lock(s: Session, name: str, owner: str, now: datetime, ttl_s: int) -> bool:
    exp = now + timedelta(seconds=ttl_s)
    r = s.execute(update(Lock).where(Lock.name == name, (Lock.expires_at < now) | (Lock.owner == owner)).values(owner=owner, expires_at=exp))
    if r.rowcount == 1:
        s.commit()
        return True
    s.add(Lock(name=name, owner=owner, expires_at=exp))
    try:
        s.commit()
        return True
    except IntegrityError:
        s.rollback()
        return False


def release_lock(s: Session, name: str, owner: str):
    s.execute(update(Lock).where(Lock.name == name, Lock.owner == owner).values(expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc)))
    s.commit()


def enqueue(s: Session, name: str, run_key: str, due_at: datetime) -> bool:
    if s.scalars(select(Job.id).where(Job.run_key == run_key)).first():
        return False
    s.add(Job(name=name, run_key=run_key, due_at=due_at))
    try:
        s.commit()
        return True
    except IntegrityError:
        s.rollback()
        return False


def reconcile_pending(s: Session, pol, today: date) -> None:
    """If the pilot window or report time changed, pending fixed jobs that no longer match are removed or re-timed (never done jobs)."""
    sessions = set(clock.pilot_sessions(pol.pilot_start, pol.pilot_end))
    for j in s.scalars(select(Job).where(Job.status == "pending", Job.name.in_(("preopen_report", "eod", "final_report")))).all():
        try:
            d = date.fromisoformat(j.run_key.split(":")[1])
        except Exception:
            continue
        if d not in sessions or (j.name == "final_report" and d != pol.pilot_end):
            s.delete(j)
        elif j.name == "preopen_report":
            j.due_at = datetime(d.year, d.month, d.day, *PREOPEN_ET, tzinfo=clock.NY).astimezone(clock.UTC)
    s.commit()


def plan_fixed(s: Session, now: datetime) -> None:
    sync_operator_defaults(s, now)            # before planning, so reports follow the operator window even outside market hours
    s.commit()
    pol, _ = current_policy(s)
    today = clock.to_ny(now).date()
    reconcile_pending(s, pol, today)
    for d in clock.pilot_sessions(pol.pilot_start, pol.pilot_end):
        if d < today:
            continue                                     # never plan/backfill the past
        o, c = clock.session_open_close(d)
        pre = datetime(d.year, d.month, d.day, *PREOPEN_ET, tzinfo=clock.NY).astimezone(clock.UTC)
        enqueue(s, "preopen_report", f"preopen:{d}", pre)
        enqueue(s, "eod", f"eod:{d}", c + timedelta(minutes=5))
        if d == pol.pilot_end:
            enqueue(s, "final_report", f"final:{d}", c + timedelta(minutes=30))


def claim(s: Session, owner: str, now: datetime, limit: int = 20) -> list[Job]:
    cand = s.scalars(select(Job).where(Job.due_at <= now, ((Job.status == "pending") | ((Job.status == "running") & (Job.lease_expires_at < now))),
                                       Job.attempts < Job.max_attempts).order_by(Job.due_at).limit(limit)).all()
    got = []
    for j in cand:
        prev_status, prev_attempts = j.status, j.attempts
        r = s.execute(update(Job).where(Job.id == j.id, Job.status == prev_status, Job.attempts == prev_attempts)
                      .values(status="running", lease_owner=owner, lease_expires_at=now + timedelta(seconds=LEASE_S), attempts=prev_attempts + 1, started_at=now))
        s.commit()
        if r.rowcount == 1:
            s.refresh(j)
            got.append(j)
    return got


def execute(rt: service.Runtime, s: Session, job: Job, now: datetime) -> dict:
    if job.name == "cycle":
        return service.run_cycle(rt, s, now)
    if job.name == "mail":
        return service.poll_mail(rt, s, now)
    if job.name == "eod":
        return service.end_of_day(rt, s, now)
    if job.name in ("preopen_report", "final_report"):
        if rt.mail_out is None:
            raise RuntimeError("mail not configured: report cannot be sent")
        d = date.fromisoformat(job.run_key.split(":")[1])
        row = send_report(s, rt.mail_out, rt.settings, d, now, "final" if job.name == "final_report" else "preopen", scheduled_for=job.due_at)
        if row.status != "accepted":
            raise RuntimeError(f"report not accepted by mail provider (attempts={row.attempts})")
        return {"email_id": row.id, "status": row.status, "receipt": row.provider_receipt}
    raise RuntimeError(f"unknown job {job.name}")


def run_due(rt: service.Runtime, s: Session, now: datetime, budget_s: float = 50.0, owner: str | None = None, cycle_every_s: int = 60) -> dict:
    owner = owner or f"w-{uuid.uuid4().hex[:8]}"
    t0 = time.monotonic()
    rt.deadline = t0 + budget_s
    service.ensure_baseline(s, now, rt.settings.pilot_start, rt.settings.pilot_end)
    service.seed_sources(s)
    s.commit()
    plan_fixed(s, now)
    bucket = int(now.timestamp() // cycle_every_s)
    enqueue(s, "mail", f"mail:{bucket}", now)
    pol, _ = current_policy(s)
    in_hours = clock.market_is_open(now) or (clock.current_session_date(now) is not None and pol.pilot_start <= clock.to_ny(now).date() <= pol.pilot_end)
    if in_hours:
        enqueue(s, "cycle", f"cycle:{bucket}", now)
    summary = {"ran": [], "skipped_lock": False}
    if not acquire_lock(s, "engine", owner, now, LEASE_S):
        summary["skipped_lock"] = True
        return summary
    try:
        for job in claim(s, owner, now):
            if time.monotonic() - t0 > budget_s:
                job.status, job.attempts = "pending", job.attempts - 1       # not started: give the attempt back
                s.commit()
                continue
            try:
                res = execute(rt, s, job, now)
                job.status, job.result, job.finished_at, job.last_error = "done", res, now, None
            except Exception as ex:
                s.rollback()
                job = s.get(Job, job.id)
                job.last_error = f"{type(ex).__name__}: {str(ex)[:300]}"
                if job.attempts >= job.max_attempts:
                    job.status = "failed"
                else:
                    job.status = "pending"
                    job.due_at = now + timedelta(seconds=BACKOFF[min(job.attempts - 1, len(BACKOFF) - 1)])
                audit(s, "job_failed", {"job": job.name, "key": job.run_key, "error": job.last_error, "attempt": job.attempts})
            s.commit()
            summary["ran"].append({"job": job.name, "key": job.run_key, "status": job.status})
        # sweep: stale one-minute jobs that were never run must not pile up
        s.execute(update(Job).where(Job.name.in_(("cycle", "mail")), Job.status == "pending", Job.due_at < now - timedelta(minutes=5)).values(status="done", result={"skipped": "stale"}))
        s.commit()
    finally:
        release_lock(s, "engine", owner)
    return summary
