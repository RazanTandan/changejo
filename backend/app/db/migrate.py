"""Apply database migrations at application startup."""

import logging
from pathlib import Path
from typing import Any, Literal

from alembic import command
from alembic.autogenerate.api import AutogenContext
from alembic.config import Config
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine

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


async def run_migrations(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        # Must run before any transaction starts, or SQLite ignores it.
        await connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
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
