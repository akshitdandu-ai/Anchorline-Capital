from __future__ import annotations

import json
from contextlib import contextmanager
from decimal import Decimal
from typing import Iterator

from datetime import datetime, timezone

from sqlalchemy import create_engine, event, String, Numeric, DateTime
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.types import TypeDecorator


class Money(TypeDecorator):
    """Exact decimal. NUMERIC on Postgres; canonical string on SQLite (no float round-trip)."""
    impl = Numeric(24, 8)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(String(64))
        return dialect.type_descriptor(Numeric(24, 8))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        v = value if isinstance(value, Decimal) else Decimal(str(value))
        return format(v, "f") if dialect.name == "sqlite" else v

    def process_result_value(self, value, dialect):
        return None if value is None else Decimal(str(value))


class UTCDateTime(TypeDecorator):
    """Always timezone-aware UTC in Python; rejects naive datetimes (SQLite would otherwise return naive)."""
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime refused; use timezone-aware UTC")
        v = value.astimezone(timezone.utc)
        return v.replace(tzinfo=None) if dialect.name == "sqlite" else v

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


_engine: Engine | None = None
_Session: sessionmaker | None = None


def normalize_url(url: str) -> str:
    """Neon/Heroku style postgres:// or postgresql:// -> SQLAlchemy psycopg3 driver."""
    for pre in ("postgres://", "postgresql://"):
        if url.startswith(pre):
            return "postgresql+psycopg://" + url[len(pre):]
    return url


def init_engine(url: str) -> Engine:
    global _engine, _Session
    url = normalize_url(url)
    kw = {"future": True, "pool_pre_ping": True}
    if url.startswith("sqlite"):
        kw["connect_args"] = {"check_same_thread": False}
    else:
        # Neon's pooler (pgbouncer, transaction mode) cannot reuse server-side prepared statements; serverless => small pool
        kw["connect_args"] = {"prepare_threshold": None, "connect_timeout": 15}
        kw.update(pool_size=3, max_overflow=2, pool_recycle=240)
    _engine = create_engine(url, **kw)
    if url.startswith("sqlite"):
        @event.listens_for(_engine, "connect")
        def _pragma(dbapi_con, _):
            cur = dbapi_con.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()
    _Session = sessionmaker(_engine, expire_on_commit=False, future=True)
    return _engine


def get_engine() -> Engine:
    assert _engine is not None, "init_engine not called"
    return _engine


@contextmanager
def session_scope() -> Iterator[Session]:
    assert _Session is not None, "init_engine not called"
    s = _Session()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


PG_AUDIT_GUARD = [
    """CREATE OR REPLACE FUNCTION audit_events_immutable() RETURNS trigger AS $$
       BEGIN RAISE EXCEPTION 'audit_events is append-only'; END; $$ LANGUAGE plpgsql""",
    "DROP TRIGGER IF EXISTS audit_events_no_change ON audit_events",
    """CREATE TRIGGER audit_events_no_change BEFORE UPDATE OR DELETE ON audit_events
       FOR EACH ROW EXECUTE FUNCTION audit_events_immutable()""",
]


def install_pg_guards(engine) -> None:
    """Database-level append-only protection for the audit table (Postgres only; SQLite relies on the ORM guard)."""
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as c:
        for stmt in PG_AUDIT_GUARD:
            c.exec_driver_sql(stmt)
