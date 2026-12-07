"""Database engine, session factory, and declarative base.

Uses SQLAlchemy 2.x style with PostgreSQL (psycopg3 driver).
The engine is created lazily from settings to avoid connection
attempts at import time (important for tests).
"""

from __future__ import annotations

import threading
from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import MetaData, Table, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Base(DeclarativeBase):
    metadata = metadata


@lru_cache(maxsize=1)
def get_engine():
    """Lazily create the database engine. Not called at import time."""
    url = settings.effective_database_url()
    connect_args: dict[str, object] = {}
    if url.startswith("postgresql"):
        connect_args = {
            "connect_timeout": settings.db_connect_timeout_seconds,
            "options": (
                f"-c statement_timeout={settings.db_statement_timeout_ms} "
                f"-c lock_timeout={settings.db_lock_timeout_ms} "
                f"-c idle_in_transaction_session_timeout="
                f"{settings.db_idle_in_transaction_timeout_ms}"
            ),
        }
    return create_engine(
        url,
        pool_pre_ping=settings.db_pool_pre_ping,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_recycle=settings.db_pool_recycle,
        pool_timeout=settings.db_pool_timeout_seconds,
        connect_args=connect_args,
        future=True,
    )


_SessionLocal: sessionmaker | None = None


def get_session_factory():
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)
    return _SessionLocal


def SessionLocal() -> Session:  # type: ignore[misc]
    """Backward-compatible callable — returns a new session."""
    return get_session_factory()()


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency that yields a database session per request."""
    factory = get_session_factory()
    db = factory()
    try:
        yield db
    finally:
        db.close()


# ── Reflection cache ────────────────────────────────────────────────────────
# Reflecting a table (autoload_with) issues several pg_catalog queries and can
# take 0.5–1s per table. Cache reflected Table objects and table-name lists per
# (database, schema) so dashboards and CRUD endpoints stay fast after the first
# request instead of paying the reflection cost on every call.

_REFLECT_LOCK = threading.Lock()
_TABLE_CACHE: dict[tuple[str, str, str], Table] = {}
_TABLE_NAMES_CACHE: dict[tuple[str, str], tuple[str, ...]] = {}


def _bind_key(bind) -> str:
    try:
        url = str(bind.url)
    except Exception:
        url = "default"
    # Include the engine identity so distinct engines (e.g. per-test in-memory
    # SQLite databases that share a URL) never share cached metadata.
    return f"{url}#{id(bind)}"


def reflect_table(bind, name: str, schema: str | None = "public") -> Table:
    """Return a reflected Table, cached per (database, schema, table)."""
    key = (_bind_key(bind), schema or "", name)
    with _REFLECT_LOCK:
        cached = _TABLE_CACHE.get(key)
        if cached is not None:
            return cached
        table = Table(name, MetaData(), schema=schema, autoload_with=bind)
        _TABLE_CACHE[key] = table
        return table


def list_table_names(bind, schema: str | None = "public") -> tuple[str, ...]:
    """Return public table names, cached per (database, schema)."""
    key = (_bind_key(bind), schema or "")
    with _REFLECT_LOCK:
        cached = _TABLE_NAMES_CACHE.get(key)
        if cached is not None:
            return cached
        from sqlalchemy import inspect

        names = tuple(inspect(bind).get_table_names(schema=schema))
        _TABLE_NAMES_CACHE[key] = names
        return names


def clear_reflection_cache() -> None:
    """Clear cached reflected tables (e.g. after migrations or DB switch)."""
    with _REFLECT_LOCK:
        _TABLE_CACHE.clear()
        _TABLE_NAMES_CACHE.clear()
