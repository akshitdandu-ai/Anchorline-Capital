"""Real IMAP/SMTP adapters (stdlib). UNVERIFIED against a live mailbox until credentials are supplied.

Least privilege: IMAP search is restricted to the control sender, so the system never reads other mail.
Messages are fetched with BODY.PEEK (does not alter flags); processing state is kept in our DB, and we add the
IMAP flag \\Seen only after successful processing.
"""
from __future__ import annotations

import imaplib
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate

from .base import MailError, OutMessage, RawInbound, SendReceipt


class ImapInbound:
    def __init__(self, host: str, port: int, user: str, password: str, only_from: str, folder: str = "INBOX", timeout: int = 20):
        self.host, self.port, self.user, self.password = host, port, user, password
        self.only_from, self.folder, self.timeout = only_from, folder, timeout

    def _connect(self) -> imaplib.IMAP4_SSL:
        try:
            c = imaplib.IMAP4_SSL(self.host, self.port, ssl_context=ssl.create_default_context(), timeout=self.timeout)
            c.login(self.user, self.password)
            c.select(self.folder)
            return c
        except Exception as ex:
            raise MailError(f"imap connect failed: {type(ex).__name__}") from None

    def fetch_new(self) -> list[RawInbound]:
        c = self._connect()
        try:
            typ, data = c.uid("SEARCH", None, "UNSEEN", "FROM", f'"{self.only_from}"')
            if typ != "OK":
                raise MailError("imap search failed")
            out = []
            for uid in (data[0] or b"").split():
                typ, msg = c.uid("FETCH", uid, "(BODY.PEEK[])")
                if typ == "OK" and msg and isinstance(msg[0], tuple):
                    out.append(RawInbound(uid.decode(), msg[0][1]))
            return out
        finally:
            try:
                c.logout()
            except Exception:
                pass

    def mark_processed(self, uid: str) -> None:
        c = self._connect()
        try:
            c.uid("STORE", uid, "+FLAGS", "(\\Seen)")
        finally:
            try:
                c.logout()
            except Exception:
                pass


class SmtpOutbound:
    def __init__(self, host: str, port: int, user: str, password: str, from_addr: str, timeout: int = 20):
        self.host, self.port, self.user, self.password, self.from_addr, self.timeout = host, port, user, password, from_addr, timeout

    def send(self, msg: OutMessage) -> SendReceipt:
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = self.from_addr, msg.to, msg.subject
        m["Date"] = formatdate(localtime=False)
        if msg.message_id:
            m["Message-ID"] = msg.message_id
        for k, v in msg.headers.items():
            m[k] = v
        m.set_content(msg.text)
        if msg.html:
            m.add_alternative(msg.html, subtype="html")
        ctx = ssl.create_default_context()
        try:
            if self.port == 465:
                srv = smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout, context=ctx)
            else:
                srv = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
                srv.starttls(context=ctx)
            with srv:
                srv.login(self.user, self.password)
                refused = srv.send_message(m)
                if refused:
                    raise MailError(f"recipient refused: {list(refused)}")
                code, reply = srv.noop()
            return SendReceipt(True, provider_ref=f"smtp-accepted:{m['Message-ID'] or ''}", detail=f"{code} {reply.decode(errors='replace')[:120]}")
        except MailError:
            raise
        except Exception as ex:
            raise MailError(f"smtp send failed: {type(ex).__name__}") from None
