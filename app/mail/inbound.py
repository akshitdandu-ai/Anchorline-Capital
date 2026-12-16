"""Inbound control-plane pipeline. Emails are DATA until proven authentic AND parsed deterministically AND validated.

Order: dedupe -> sender filter -> loop guard -> authentication -> parse -> resolve -> validate (hard limits) -> version.
Every outcome is persisted with its reason. Strangers get no reply (no backscatter); the control sender gets an ack.
"""
from __future__ import annotations

import email
import email.policy
import hashlib
import re
from datetime import datetime, timezone
from email.message import Message
from email.utils import parsedate_to_datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import Settings
from ..models import Email, RiskIncident, audit
from ..policy import AMENDABLE_FIELDS
from ..policy_store import apply_policy_change, current_policy
from .auth import verify_sender, from_address
from .base import OutboundMail
from .instructions import parse_instruction, resolve, clean_body
from .outbound import ORIGIN_HEADER, send_once


def _body_text(msg: Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and not part.get_filename():
                try:
                    return part.get_content()
                except Exception:
                    return part.get_payload(decode=True).decode("utf-8", "replace")
        return ""
    try:
        return msg.get_content() if msg.get_content_type().startswith("text/") else ""
    except Exception:
        return (msg.get_payload(decode=True) or b"").decode("utf-8", "replace")


def _loop_reason(msg: Message, addr: str | None) -> str | None:
    if msg.get(ORIGIN_HEADER):
        return "our own outbound message"
    auto = (msg.get("Auto-Submitted") or "no").strip().lower()
    if auto != "no":
        return f"Auto-Submitted: {auto}"
    if (msg.get("Precedence") or "").lower() in ("bulk", "junk", "list", "auto_reply"):
        return "Precedence header marks bulk/auto mail"
    if msg.get("X-Auto-Response-Suppress") or msg.get("List-Id") or msg.get("List-Unsubscribe"):
        return "list/auto-response headers present"
    if addr and re.match(r"^(mailer-daemon|postmaster|no-?reply)@", addr):
        return "system sender"
    return None


def _record(s: Session, **kw) -> Email:
    row = Email(direction="in", **kw)
    s.add(row)
    s.flush()
    return row


def _incident(s: Session, kind: str, detail: dict, now: datetime):
    s.add(RiskIncident(kind=kind, severity="warn", detail=detail, started_at=now))


def process_inbound(s: Session, raw: bytes, settings: Settings, mailer: OutboundMail | None, now: datetime) -> Email:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    mid = (msg.get("Message-ID") or "").strip() or None
    body = _body_text(msg)
    chash = hashlib.sha256((str(msg.get("Subject", "")) + "\n" + clean_body(body)).encode()).hexdigest()
    if mid is None:
        mid = f"<nomid-{chash[:24]}>"
    existing = s.scalars(select(Email).where(Email.direction == "in", Email.message_id == mid)).first()
    if existing is not None:
        return existing           # replay of the same message: idempotent no-op
    addr, why = from_address(msg)
    subject = str(msg.get("Subject", ""))[:300]
    base = dict(message_id=mid, content_hash=chash, from_addr=addr, to_addr=str(msg.get("To", ""))[:256], subject=subject, created_at=now)

    # 1) stranger: not the control sender. Not a command, no reply (avoids backscatter / being used as a relay).
    if addr != settings.control_sender.lower():
        row = _record(s, **base, kind="other", status="ignored", auth_result="n/a", outcome={"reason": "not from the control sender; not a command"})
        audit(s, "email.ignored", {"email_id": row.id, "reason": "non-control sender"})
        return row
    # 2) loop guard
    lg = _loop_reason(msg, addr)
    if lg:
        row = _record(s, **base, kind="other", status="ignored", auth_result="n/a", outcome={"reason": f"loop guard: {lg}"})
        return row
    # 3) authentication
    auth = verify_sender(msg, settings.control_sender, settings.trusted_authserv_ids)
    if auth.status != "verified":
        row = _record(s, **base, kind="policy", status="quarantined", auth_result=auth.status, auth_evidence=auth.evidence,
                      body_excerpt=None, outcome={"reason": "sender not authenticated; NOT applied", "evidence": auth.evidence})
        audit(s, "email.unauthenticated", {"email_id": row.id, "evidence": auth.evidence})
        _incident(s, "unauthenticated_control_email", {"email_id": row.id, "evidence": auth.evidence}, now)
        return row
    # 4) content-replay (same text, different message-id)
    prior = s.scalars(select(Email).where(Email.direction == "in", Email.content_hash == chash, Email.status.in_(["applied", "rejected"]))).first()
    excerpt = clean_body(body)[:1500]
    if prior is not None:
        row = _record(s, **base, kind="policy", status="ignored", auth_result="verified", auth_evidence=auth.evidence, body_excerpt=excerpt,
                      outcome={"reason": "identical to earlier instruction; no change", "duplicate_of": prior.id})
        _ack(s, mailer, settings, row, now, "No change: this instruction is identical to one already processed.")
        return row

    row = _record(s, **base, kind="policy", status="received", auth_result="verified", auth_evidence=auth.evidence, body_excerpt=excerpt)
    parsed = parse_instruction(subject, body)
    try:
        cur, ver = current_policy(s)
    except LookupError:
        row.status, row.outcome = "quarantined", {"reason": "no baseline policy stored"}
        return row
    changes, conflicts = resolve(parsed, cur)
    if parsed.ambiguous or conflicts or (not parsed.ops and parsed.unrecognised):
        row.status = "quarantined"
        row.outcome = {"reason": "needs clarification", "ambiguous": parsed.ambiguous, "unrecognised": parsed.unrecognised, "conflicts": conflicts}
        _ack(s, mailer, settings, row, now, _clarify_text(parsed, conflicts))
        return row
    if not parsed.ops:
        row.status, row.kind = "ignored", "other"
        row.outcome = {"reason": "authenticated message from control sender contained no recognised policy instruction"}
        return row
    pv, errs = apply_policy_change(s, changes, source="email", now=now, email_id=row.id, sender=addr, received_at=_date(msg, now))
    if pv is None:
        needs = any("clarification" in e for e in errs)
        row.status = "quarantined" if needs else "rejected"
        row.outcome = {"reason": "; ".join(errs), "proposed": {k: str(v) for k, v in changes.items()}}
        _ack(s, mailer, settings, row, now, "Not applied. Reasons:\n- " + "\n- ".join(errs) +
             "\n\nHard limits from the brief (10% per-stock cap, 3 trading-day maximum hold, cash never exhausted, pilot window) cannot be relaxed by email."
             + ("\nPlease confirm the intended change in a new message." if needs else ""))
        return row
    row.status = "applied"
    row.outcome = {"policy_version": pv.version, "diff": pv.diff}
    lines = [f"- {k}: {v['old']} -> {v['new']}" for k, v in pv.diff.items()]
    _ack(s, mailer, settings, row, now,
         f"Policy version {pv.version} is now in force from {now.isoformat()} (prospective).\nChanges:\n" + "\n".join(lines) +
         "\n\nApplies to new decisions only. Existing positions and open orders are not altered, except where a limit requires a corrective exit; "
         "the 3-trading-day maximum hold and the 10% per-stock cap are unchanged.")
    return row


def _date(msg: Message, now: datetime) -> datetime:
    try:
        d = parsedate_to_datetime(str(msg.get("Date")))
        return d.astimezone(timezone.utc) if d.tzinfo else now
    except Exception:
        return now


def _clarify_text(parsed, conflicts) -> str:
    out = ["Nothing was changed. I could not safely interpret this instruction, and I do not guess numbers."]
    for a in parsed.ambiguous:
        out.append(f'- Ambiguous (relative wording): "{a}"')
    for u in parsed.unrecognised:
        out.append(f'- Not recognised: "{u}"')
    out += [f"- {c}" for c in conflicts]
    out.append("Please reply with explicit values, e.g. 'max position 8%' or 'block ticker XYZ'. Amendable fields: " + ", ".join(sorted(AMENDABLE_FIELDS)))
    return "\n".join(out)


def _ack(s: Session, mailer: OutboundMail | None, settings: Settings, row: Email, now: datetime, text: str):
    if mailer is None or not settings.control_sender:
        return
    send_once(s, mailer, to=settings.control_sender, subject=f"Re: {row.subject or 'policy instruction'}"[:200],
              text=text + f"\n\n(Anchorline Capital automated acknowledgement for message {row.message_id}; automated, do not reply to this ack.)",
              html=None, idempotency_key=f"ack:{row.id}", kind="ack", now=now)
