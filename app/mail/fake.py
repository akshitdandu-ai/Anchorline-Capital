"""In-memory mail for tests. SIMULATED: a receipt from this class proves nothing about a real mailbox."""
from __future__ import annotations

from .base import MailError, OutMessage, RawInbound, SendReceipt

SIMULATED = True


class FakeMail:
    def __init__(self):
        self.inbox: list[RawInbound] = []
        self.sent: list[OutMessage] = []
        self.processed: set[str] = set()
        self.fail_next = 0
        self._n = 0

    def deliver(self, raw: bytes) -> str:
        self._n += 1
        uid = str(self._n)
        self.inbox.append(RawInbound(uid, raw))
        return uid

    def fetch_new(self):
        return [m for m in self.inbox if m.uid not in self.processed]

    def mark_processed(self, uid: str) -> None:
        self.processed.add(uid)

    def send(self, msg: OutMessage) -> SendReceipt:
        if self.fail_next:
            self.fail_next -= 1
            raise MailError("simulated smtp failure")
        self.sent.append(msg)
        return SendReceipt(True, provider_ref=f"fake-250-{len(self.sent)}", detail="SIMULATED")
