"""Settings + the paper-only guard. Startup FAILS CLOSED on any live-trading indication."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from urllib.parse import urlparse

PAPER_HOST = "paper-api.alpaca.markets"
DATA_HOST = "data.alpaca.markets"
BRIEF_PILOT_START = date(2026, 12, 16)   # default pilot window (owner decision: 16-23 Dec; the original brief said 14-18 Dec)
BRIEF_PILOT_END = date(2026, 12, 23)
INITIAL_CAPITAL = Decimal("100000")


class ConfigError(RuntimeError):
    pass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _opt_decimal(name: str) -> Decimal | None:
    v = _env(name)
    return Decimal(v) if v else None


@dataclass
class Settings:
    app_env: str = "production"
    database_url: str = "sqlite:///./anchorline.db"
    session_secret: str = ""
    dashboard_access: str = "login"    # "login" (default, role-based) | "open" (read-only view picker, no passwords)
    tick_secret: str = ""
    tick_budget_seconds: int = 50
    trading_mode: str = "paper"
    alpaca_base_url: str = f"https://{PAPER_HOST}"
    alpaca_data_url: str = f"https://{DATA_HOST}"
    alpaca_key_id: str = ""
    alpaca_secret_key: str = ""
    market_data_feed: str = "iex"      # iex (free) | sip
    broker: str = "alpaca"  # alpaca | fake (fake only in dev/test)
    anthropic_api_key: str = ""
    llm_provider: str = ""             # anthropic | gemini (auto: gemini if only GEMINI_API_KEY is set)
    gemini_api_key: str = ""
    llm_model: str = "claude-opus-5-5"
    llm_price_in: Decimal | None = None
    llm_price_out: Decimal | None = None
    sec_user_agent: str = ""
    news_sources_enabled: list[str] = field(default_factory=lambda: ["sec_edgar_8k", "fed_press", "alpaca_news", "sec_form4", "prnewswire", "fda_press", "finnhub_news"])
    finnhub_api_key: str = ""
    mail_address: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    imap_host: str = ""
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = ""
    control_sender: str = "squad_1@pg27.mesaschool.co"
    report_recipient: str = "squad_1@pg27.mesaschool.co"
    trusted_authserv_ids: list[str] = field(default_factory=list)
    pilot_start: date = BRIEF_PILOT_START
    pilot_end: date = BRIEF_PILOT_END
    hosting_monthly_usd: Decimal | None = None
    email_monthly_usd: Decimal | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        s = cls(
            app_env=_env("APP_ENV", "production"),
            database_url=_env("DATABASE_URL", "sqlite:///./anchorline.db"),
            session_secret=_env("SESSION_SECRET"),
            dashboard_access="open" if _env("DASHBOARD_ACCESS").lower() == "open" else "login",
            tick_secret=_env("TICK_SECRET"),
            tick_budget_seconds=int(_env("TICK_BUDGET_SECONDS", "50")),
            trading_mode=_env("TRADING_MODE", "paper"),
            alpaca_base_url=_env("ALPACA_BASE_URL", f"https://{PAPER_HOST}").rstrip("/").removesuffix("/v2"),   # adapter adds /v2 itself
            alpaca_data_url=_env("ALPACA_DATA_URL", f"https://{DATA_HOST}").rstrip("/"),
            alpaca_key_id=_env("ALPACA_KEY_ID"),
            alpaca_secret_key=_env("ALPACA_SECRET_KEY"),
            market_data_feed=_env("MARKET_DATA_FEED", "iex").lower(),
            broker=_env("BROKER", "alpaca"),
            anthropic_api_key=_env("ANTHROPIC_API_KEY"),
            llm_provider=_env("LLM_PROVIDER").lower(),
            gemini_api_key=_env("GEMINI_API_KEY"),
            finnhub_api_key=_env("FINNHUB_API_KEY"),
            llm_model=_env("LLM_MODEL", ""),
            llm_price_in=_opt_decimal("LLM_PRICE_IN_PER_MTOK"),
            llm_price_out=_opt_decimal("LLM_PRICE_OUT_PER_MTOK"),
            sec_user_agent=_env("SEC_USER_AGENT"),
            news_sources_enabled=[x.strip() for x in _env("NEWS_SOURCES_ENABLED", "sec_edgar_8k,fed_press,alpaca_news,sec_form4,prnewswire,fda_press,finnhub_news").split(",") if x.strip()],
            mail_address=_env("MAIL_ADDRESS"),
            smtp_host=_env("SMTP_HOST"),
            smtp_port=int(_env("SMTP_PORT", "587")),
            smtp_user=_env("SMTP_USER"),
            smtp_password=_env("SMTP_PASSWORD"),
            imap_host=_env("IMAP_HOST"),
            imap_port=int(_env("IMAP_PORT", "993")),
            imap_user=_env("IMAP_USER"),
            imap_password=_env("IMAP_PASSWORD"),
            control_sender=_env("CONTROL_SENDER", "squad_1@pg27.mesaschool.co").lower(),
            report_recipient=_env("REPORT_RECIPIENT", "squad_1@pg27.mesaschool.co").lower(),
            trusted_authserv_ids=[x.strip().lower() for x in _env("TRUSTED_AUTHSERV_IDS").split(",") if x.strip()],
            pilot_start=date.fromisoformat(_env("PILOT_START", BRIEF_PILOT_START.isoformat())),
            pilot_end=date.fromisoformat(_env("PILOT_END", BRIEF_PILOT_END.isoformat())),
            hosting_monthly_usd=_opt_decimal("HOSTING_MONTHLY_USD"),
            email_monthly_usd=_opt_decimal("EMAIL_MONTHLY_USD"),
        )
        s.validate()
        return s

    def resolved_provider(self) -> str:
        if self.llm_provider in ("anthropic", "gemini"):
            return self.llm_provider
        if self.anthropic_api_key:
            return "anthropic"
        return "gemini" if self.gemini_api_key else ""

    def resolved_model(self) -> str:
        return self.llm_model or ("gemini-3.1-flash-lite" if self.resolved_provider() == "gemini" else "claude-opus-5-5")

    def validate(self) -> None:
        assert_paper_only(self)
        if self.broker == "fake" and self.app_env not in ("dev", "test"):
            raise ConfigError("BROKER=fake is only permitted when APP_ENV is dev or test")
        if self.app_env == "production":
            if len(self.session_secret) < 24:
                raise ConfigError("SESSION_SECRET must be set (>=24 chars) in production")


def assert_paper_only(s: Settings) -> None:
    """Fail closed. Refuses live mode, non-paper endpoints and live-style key ids."""
    if s.trading_mode != "paper":
        raise ConfigError(f"TRADING_MODE must be 'paper' (got {s.trading_mode!r})")
    u = urlparse(s.alpaca_base_url)
    if u.scheme != "https" or u.hostname != PAPER_HOST or u.port not in (None, 443) or u.path not in ("", "/", "/v2"):
        raise ConfigError("ALPACA_BASE_URL must be exactly https://paper-api.alpaca.markets (paper only)")
    d = urlparse(s.alpaca_data_url)
    if d.scheme != "https" or d.hostname != DATA_HOST:
        raise ConfigError("ALPACA_DATA_URL must be https://data.alpaca.markets")
    if s.broker == "alpaca" and s.alpaca_key_id and not s.alpaca_key_id.startswith("PK"):
        raise ConfigError("ALPACA_KEY_ID does not look like a paper key (paper keys start with 'PK'); refusing to start")
