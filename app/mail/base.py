"""Mail provider interfaces. Real adapters (IMAP/SMTP) and a fake for tests share these."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class RawInbound:
    uid: str
    raw: bytes


@dataclass
class OutMessage:
    to: str
    subject: str
    text: str
    html: str | None = None
    message_id: str = ""
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class SendReceipt:
    accepted: bool
    provider_ref: str = ""     # e.g. SMTP server reply; proves ACCEPTANCE by the provider, never delivery
    detail: str = ""


class MailError(RuntimeError):
    pass


class InboundMail(Protocol):
    def fetch_new(self) -> list[RawInbound]: ...
    def mark_processed(self, uid: str) -> None: ...


class OutboundMail(Protocol):
    def send(self, msg: OutMessage) -> SendReceipt: ...
