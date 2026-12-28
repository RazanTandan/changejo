"""Apply database migrations at application startup."""

import logging
from pathlib import Path
from typing import Any, Literal

from alembic import command
from alembic.autogenerate.api import AutogenContext
from alembic.config import Config
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.db.base import UTCDateTime

logger = logging.getLogger(__name__)

_BACKEND_DIR = Path(__file__).resolve().parents[2]


def render_item(type_: str, obj: Any, autogen_context: AutogenContext) -> str | Literal[False]:
    """Write UTCDateTime as a plain DateTime in migration files, so migrations
    don't depend on application code that may change later."""
    if type_ == "type" and isinstance(obj, UTCDateTime):
        return "sa.DateTime()"
    return False


class MigrationIntegrityError(RuntimeError):
    pass


def _alembic_config(connection: Connection) -> Config:
    config = Config(_BACKEND_DIR / "alembic.ini")
    config.attributes["connection"] = connection
    return config


def _upgrade(connection: Connection) -> None:
    command.upgrade(_alembic_config(connection), "head")


async def begin_migration(connection: AsyncConnection) -> None:
    """Make the whole upgrade one transaction: all of it is applied, or none.

    Python's sqlite3 only opens transactions for data changes, so on its own
    every ``CREATE``/``ALTER``/``DROP`` would be committed at once, and a
    migration failing halfway would leave a half-upgraded database that no
    version of the app can start on. SQLite itself can undo schema changes
    within a transaction; an explicit BEGIN gives it the chance.
    """
    await connection.exec_driver_sql("BEGIN")


async def run_migrations(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        # Must run before any transaction starts, or SQLite ignores it.
        await connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        await begin_migration(connection)
        await connection.run_sync(_upgrade)
        # Re-check every foreign key, since enforcement was off.
        violations = (await connection.exec_driver_sql("PRAGMA foreign_key_check")).fetchall()
        if violations:
            await connection.rollback()
            raise MigrationIntegrityError(
                f"Foreign key violations after migration: {len(violations)} row(s)"
            )
        await connection.commit()
        await connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    logger.info("Database schema is up to date")
