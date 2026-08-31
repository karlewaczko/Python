"""SQLAlchemy-Session-Handling."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event, inspect, text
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
    engine = get_engine()
    Base.metadata.create_all(engine)
    migrate(engine)


# Spalten, die spaeter dazugekommen sind: bestehende Datenbanken nachziehen,
# damit ein Update nicht bedeutet, plentytour.db wegzuwerfen.
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "reps": {
        "routing_provider": "VARCHAR(20) DEFAULT ''",
        "routing_url": "VARCHAR(300) DEFAULT ''",
        "routing_api_key": "VARCHAR(200) DEFAULT ''",
    },
    "plan_days": {"geometry": "JSON"},
}


def migrate(engine=None) -> list[str]:
    """Fehlende Spalten ergaenzen (nur SQLite). Gibt die Aenderungen zurueck."""
    engine = engine or get_engine()
    if not engine.url.drivername.startswith("sqlite"):
        return []
    inspector = inspect(engine)
    applied: list[str] = []
    with engine.begin() as connection:
        for table, columns in _ADDED_COLUMNS.items():
            if not inspector.has_table(table):
                continue
            existing = {col["name"] for col in inspector.get_columns(table)}
            for name, definition in columns.items():
                if name in existing:
                    continue
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {definition}"))
                applied.append(f"{table}.{name}")
    return applied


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
