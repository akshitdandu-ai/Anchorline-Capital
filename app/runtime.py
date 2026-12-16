"""Builds the Runtime from Settings. Anything not configured stays None and the system degrades safely (no trade / no mail)."""
from __future__ import annotations

from .config import Settings
from .service import Runtime


def build_runtime(st: Settings) -> Runtime:
    if st.broker == "fake":
        from .broker.fake import FakeBroker
        broker = FakeBroker()
    else:
        from .broker.alpaca import AlpacaPaperBroker
        broker = AlpacaPaperBroker(st)
    llm = None
    prov = st.resolved_provider()
    if prov == "anthropic" and st.anthropic_api_key:
        from .analyst import AnthropicLLM
        llm = AnthropicLLM(st.resolved_model(), st.anthropic_api_key)
    elif prov == "gemini" and st.gemini_api_key:
        from .llm_gemini import GeminiLLM
        llm = GeminiLLM(st.resolved_model(), st.gemini_api_key)
    mail_in = mail_out = None
    if st.smtp_host and st.smtp_user and st.smtp_password:
        from .mail.smtp_imap import SmtpOutbound
        mail_out = SmtpOutbound(st.smtp_host, st.smtp_port, st.smtp_user, st.smtp_password, st.mail_address or st.smtp_user)
    if st.imap_host and st.imap_user and st.imap_password:
        from .mail.smtp_imap import ImapInbound
        mail_in = ImapInbound(st.imap_host, st.imap_port, st.imap_user, st.imap_password, st.control_sender)
    from .news.fetchers import make_getter
    return Runtime(settings=st, broker=broker, llm=llm, mail_in=mail_in, mail_out=mail_out, getter=make_getter())
