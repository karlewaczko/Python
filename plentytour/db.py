"""SQLAlchemy-Session-Handling."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from .config import settings
from .models import Base

_engine = None
_SessionFactory = None


def _connect_args(url: str) -> dict:
    return {"check_same_thread": False} if url.startswith("sqlite") else {}


def get_engine():
    global _engine, _SessionFactory
    if _engine is None:
        _engine = create_engine(
            settings.db_url, future=True, connect_args=_connect_args(settings.db_url)
        )
        if settings.db_url.startswith("sqlite"):

            @event.listens_for(_engine, "connect")
            def _fk_on(dbapi_conn, _rec):  # pragma: no cover - trivial
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                cur.close()

        _SessionFactory = sessionmaker(bind=_engine, future=True, expire_on_commit=False)
    return _engine


def init_db() -> None:
    Base.metadata.create_all(get_engine())


def reset_engine(db_url: str | None = None) -> None:
    """Nur fuer Tests / CLI: Engine neu aufbauen (optional mit neuer URL)."""
    global _engine, _SessionFactory
    if db_url:
        settings.db_url = db_url
    _engine = None
    _SessionFactory = None


def get_session() -> Session:
    get_engine()
    assert _SessionFactory is not None
    return _SessionFactory()


@contextmanager
def session_scope() -> Iterator[Session]:
    session = get_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def db_dependency() -> Iterator[Session]:
    """FastAPI-Dependency."""
    session = get_session()
    try:
        yield session
    finally:
        session.close()
