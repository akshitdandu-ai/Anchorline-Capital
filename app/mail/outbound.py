"""Idempotent outbound mail with honest receipts.

status: queued -> accepted (provider accepted the message) | failed.  We NEVER write "delivered": SMTP acceptance is not
delivery. A retry with the same idempotency key never creates a second Email row; an already-accepted key is not re-sent.
"""
from __future__ import annotations

import email.utils
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import Email, audit
from .base import MailError, OutboundMail, OutMessage

ORIGIN_HEADER = "X-Anchorline-Origin"


def send_once(s: Session, mailer: OutboundMail, *, to: str, subject: str, text: str, html: str | None, idempotency_key: str,
              kind: str, now: datetime, domain: str = "anchorline.invalid", max_attempts: int = 5, extra_headers: dict | None = None) -> Email:
    row = s.scalars(select(Email).where(Email.idempotency_key == idempotency_key)).first()
    if row is not None and row.status == "accepted":
        return row
    if row is not None and row.attempts >= max_attempts:
        return row
    if row is None:
        row = Email(direction="out", to_addr=to, subject=subject[:500], body_excerpt=text[:4000], kind=kind, status="queued",
                    idempotency_key=idempotency_key, message_id=email.utils.make_msgid(domain=domain), attempts=0)
        s.add(row)
        try:
            s.commit()          # persist BEFORE the network call so a crash cannot lose the fact that we tried
        except IntegrityError:
            s.rollback()
            return s.scalars(select(Email).where(Email.idempotency_key == idempotency_key)).one()
    headers = {"Auto-Submitted": "auto-generated", ORIGIN_HEADER: "1", **(extra_headers or {})}
    row.attempts += 1
    try:
        rcpt = mailer.send(OutMessage(to=to, subject=subject, text=text, html=html, message_id=row.message_id or "", headers=headers))
        row.status = "accepted" if rcpt.accepted else "failed"
        row.provider_receipt = f"{rcpt.provider_ref} | {rcpt.detail}".strip(" |")
        audit(s, "email.sent", {"email_id": row.id, "kind": kind, "to": to, "status": row.status})
    except MailError as ex:
        row.status = "failed"
        row.provider_receipt = f"error: {ex}"
        audit(s, "email.send_failed", {"email_id": row.id, "kind": kind, "error": str(ex), "attempt": row.attempts})
    s.commit()
    return row
