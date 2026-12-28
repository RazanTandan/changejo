"""Alembic environment.

Two ways in:
1. The app at startup (app/db/migrate.py) passes an open connection in
   ``config.attributes["connection"]``.
2. The ``alembic`` command line, which opens its own connection using the
   database path from the app settings.
"""

import asyncio

from alembic import context
from sqlalchemy.engine import Connection

from app.core.config import get_settings
from app.db import models  # noqa: F401  (registers tables on Base.metadata)
from app.db.base import Base
from app.db.migrate import begin_migration, render_item
from app.db.session import create_engine

config = context.config
target_metadata = Base.metadata


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # SQLite can't ALTER most things; "batch" mode rebuilds tables instead.
        render_as_batch=True,
        render_item=render_item,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_with_new_engine() -> None:
    engine = create_engine(get_settings().database_path)
    async with engine.connect() as connection:
        # Off during migrations: SQLite table rebuilds drop the old table, and
        # with enforcement on that could cascade-delete child rows.
        await connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        await begin_migration(connection)  # all or nothing
        await connection.run_sync(do_run_migrations)
        await connection.commit()
    await engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("Offline (SQL script) migrations are not supported")

existing_connection = config.attributes.get("connection")
if existing_connection is not None:
    do_run_migrations(existing_connection)
else:
    asyncio.run(run_with_new_engine())
