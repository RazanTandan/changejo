"""Database engine and session lifecycle.

One engine per process. Each API request gets its own short-lived session
(a unit of work), which is closed when the request ends.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import Request
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def database_url(path: Path) -> str:
    return f"sqlite+aiosqlite:///{path.as_posix()}"


def create_engine(path: Path) -> AsyncEngine:
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_async_engine(database_url(path))

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        # Enforce foreign keys (SQLite leaves them off by default).
        cursor.execute("PRAGMA foreign_keys=ON")
        # WAL lets readers continue while one writer commits (API + scheduler).
        cursor.execute("PRAGMA journal_mode=WAL")
        # Safe with WAL; fewer disk syncs than FULL.
        cursor.execute("PRAGMA synchronous=NORMAL")
        # Wait up to 5 s for a competing writer instead of failing immediately.
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

    return engine


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: objects stay readable after commit (needed to
    # build API responses without extra queries in async code).
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request."""
    sessionmaker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    async with sessionmaker() as session:
        yield session
