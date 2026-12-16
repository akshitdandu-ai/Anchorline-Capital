"""Exchange-calendar logic. All scheduling derives from XNYS sessions, never hardcoded 8pm/2:30am IST."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import pandas as pd

NY = ZoneInfo("America/New_York")
IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc


@lru_cache(maxsize=1)
def cal():
    return xcals.get_calendar("XNYS", start="2025-01-01", end="2027-12-31")


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("naive datetime not allowed")
    return dt.astimezone(UTC)


def to_ny(dt: datetime) -> datetime:
    return as_utc(dt).astimezone(NY)


def to_ist(dt: datetime) -> datetime:
    return as_utc(dt).astimezone(IST)


def fmt_both(dt: datetime) -> str:
    return f"{to_ny(dt):%Y-%m-%d %H:%M} ET / {to_ist(dt):%Y-%m-%d %H:%M} IST"


def is_session(d: date) -> bool:
    return cal().is_session(pd.Timestamp(d))


def session_open_close(d: date) -> tuple[datetime, datetime]:
    """UTC open/close for a session date (handles early closes)."""
    ts = pd.Timestamp(d)
    if not cal().is_session(ts):
        raise ValueError(f"{d} is not an XNYS session")
    o = cal().session_open(ts).to_pydatetime()
    c = cal().session_close(ts).to_pydatetime()
    return o.astimezone(UTC), c.astimezone(UTC)


def is_early_close(d: date) -> bool:
    o, c = session_open_close(d)
    return (c - o) < timedelta(hours=6, minutes=30)


def sessions_in_range(start: date, end: date) -> list[date]:
    return [s.date() for s in cal().sessions_in_range(pd.Timestamp(start), pd.Timestamp(end))]


def next_session(d: date) -> date:
    return cal().date_to_session(pd.Timestamp(d + timedelta(days=1)), direction="next").date()


def prev_session(d: date) -> date:
    return cal().date_to_session(pd.Timestamp(d - timedelta(days=1)), direction="previous").date()


def session_on_or_before(d: date) -> date:
    return cal().date_to_session(pd.Timestamp(d), direction="previous").date()


def current_session_date(now: datetime) -> date | None:
    """Session date if `now` falls within [open, close] of today's NY session, else None."""
    d = to_ny(now).date()
    if not is_session(d):
        return None
    o, c = session_open_close(d)
    return d if o <= as_utc(now) <= c else None


def market_is_open(now: datetime) -> bool:
    return current_session_date(now) is not None


def entry_session_number(entry_session: date, on: date) -> int:
    """1-based session count where the entry session is day 1 (conservative convention)."""
    if on < entry_session:
        return 0
    return len(sessions_in_range(entry_session, on))


def exit_deadline_session(entry_session: date, max_sessions: int, pilot_end: date, no_weekend_hold: bool = False) -> date:
    """Entry session = day 1. Deadline = close of session `max_sessions` (inclusive), capped at the
    last session on/before pilot_end. Derived purely from calendar + persisted entry session, so a
    restart or missed job can never reset the counter."""
    sessions = sessions_in_range(entry_session, entry_session + timedelta(days=20))
    deadline = sessions[max_sessions - 1]
    if no_weekend_hold:
        # never carry a position across a gap of more than one calendar day (weekend/holiday): sell in the session before it
        for i in range(0, max_sessions - 1):
            if (sessions[i + 1] - sessions[i]).days > 1:
                deadline = sessions[i]
                break
    last_allowed = session_on_or_before(pilot_end)
    return min(deadline, last_allowed)


def deadline_close_utc(deadline_session: date) -> datetime:
    return session_open_close(deadline_session)[1]


def pilot_sessions(pilot_start: date, pilot_end: date) -> list[date]:
    return sessions_in_range(pilot_start, pilot_end)


def minutes_to_close(now: datetime) -> float | None:
    d = current_session_date(now)
    if d is None:
        return None
    return (session_open_close(d)[1] - as_utc(now)).total_seconds() / 60.0


def minutes_since_open(now: datetime) -> float | None:
    d = current_session_date(now)
    if d is None:
        return None
    return (as_utc(now) - session_open_close(d)[0]).total_seconds() / 60.0
