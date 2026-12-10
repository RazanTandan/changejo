"""Database-level guarantees: migrations, pragmas, constraints, UTC handling."""

import asyncio
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.migrate import run_migrations
from app.db.models import ChangeEvent, Monitor, Observation
from app.db.session import begin_write, create_engine, create_sessionmaker


async def test_migrations_create_all_tables_and_are_repeatable(tmp_path: Path) -> None:
    engine = create_engine(tmp_path / "m.db")
    await run_migrations(engine)
    await run_migrations(engine)  # second run is a no-op, not an error
    async with engine.connect() as conn:
        tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
        version = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
    await engine.dispose()
    assert {"monitors", "check_runs", "observations", "change_events"} <= tables
    assert version is not None


async def test_sqlite_pragmas_are_applied(db_session: AsyncSession) -> None:
    pragmas = {}
    for name in ("foreign_keys", "journal_mode", "busy_timeout"):
        pragmas[name] = (await db_session.execute(text(f"PRAGMA {name}"))).scalar()
    assert pragmas == {"foreign_keys": 1, "journal_mode": "wal", "busy_timeout": 5000}


def _monitor() -> Monitor:
    now = datetime.now(UTC)
    return Monitor(
        name="m", url="https://example.com/", check_interval_seconds=300, next_check_at=now
    )


def _observation(monitor_id: int, text_value: str = "t") -> Observation:
    return Observation(
        monitor_id=monitor_id,
        url_revision=1,
        fetched_at=datetime.now(UTC),
        requested_url="https://example.com/",
        final_url="https://example.com/",
        http_status_code=200,
        extracted_text=text_value,
        content_hash="0" * 64,
    )


async def test_timestamps_round_trip_as_utc(db_session: AsyncSession) -> None:
    nepal = timezone(timedelta(hours=5, minutes=45))
    monitor = _monitor()
    monitor.next_check_at = datetime(2026, 1, 1, 12, 0, tzinfo=nepal)
    db_session.add(monitor)
    await db_session.commit()
    monitor_id = monitor.id
    db_session.expire_all()

    loaded = await db_session.get(Monitor, monitor_id)
    assert loaded is not None and loaded.next_check_at is not None
    assert loaded.next_check_at.tzinfo == UTC
    assert loaded.next_check_at == datetime(2026, 1, 1, 6, 15, tzinfo=UTC)


async def test_naive_datetimes_are_rejected(db_session: AsyncSession) -> None:
    monitor = _monitor()
    monitor.next_check_at = datetime(2026, 1, 1, 12, 0)  # noqa: DTZ001
    db_session.add(monitor)
    with pytest.raises(StatementError, match="Naive datetime"):
        await db_session.commit()


async def test_invalid_status_is_rejected_by_database(db_session: AsyncSession) -> None:
    monitor = _monitor()
    monitor.last_status = "exploded"  # type: ignore[assignment]
    db_session.add(monitor)
    with pytest.raises(IntegrityError):
        await db_session.commit()


async def test_change_event_cannot_link_observations_from_different_monitors(
    db_session: AsyncSession,
) -> None:
    a, b = _monitor(), _monitor()
    db_session.add_all([a, b])
    await db_session.flush()
    obs_a, obs_b = _observation(a.id), _observation(b.id)
    db_session.add_all([obs_a, obs_b])
    await db_session.flush()

    db_session.add(
        ChangeEvent(
            monitor_id=a.id,
            previous_observation_id=obs_a.id,
            current_observation_id=obs_b.id,  # belongs to monitor b
            diff_text="",
        )
    )
    with pytest.raises(IntegrityError):
        await db_session.commit()


async def test_models_and_migrations_are_in_sync(tmp_path: Path) -> None:
    """Fails if a model changed without a matching Alembic migration."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from app.db.base import Base
    from app.db.migrate import render_item

    engine = create_engine(tmp_path / "sync.db")
    await run_migrations(engine)
    async with engine.connect() as conn:
        diff = await conn.run_sync(
            lambda c: compare_metadata(
                MigrationContext.configure(
                    c, opts={"compare_type": True, "render_item": render_item}
                ),
                Base.metadata,
            )
        )
    await engine.dispose()
    assert diff == []


async def test_foreign_keys_are_off_during_migration_and_on_afterwards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.db import migrate

    seen: dict[str, object] = {}
    original = migrate._upgrade

    def spy(connection: object) -> None:
        seen["during"] = connection.exec_driver_sql("PRAGMA foreign_keys").scalar()  # type: ignore[attr-defined]
        original(connection)  # type: ignore[arg-type]

    monkeypatch.setattr(migrate, "_upgrade", spy)
    engine = create_engine(tmp_path / "fk.db")
    await run_migrations(engine)
    async with engine.connect() as conn:
        after = (await conn.exec_driver_sql("PRAGMA foreign_keys")).scalar()
    await engine.dispose()
    assert seen["during"] == 0
    assert after == 1


@pytest.mark.parametrize("use_begin_write", [True, False])
async def test_begin_write_prevents_lost_updates(tmp_path: Path, use_begin_write: bool) -> None:
    """A read-then-write unit of work must not overwrite a concurrent commit.

    The "checker" reads a value, waits (like a slow check), then writes based
    on what it read; the "editor" commits a change in between. With
    ``begin_write`` the editor waits for the checker and both changes survive.
    Without it (the ``False`` case documents the problem) one is lost.
    """
    engine = create_engine(tmp_path / "race.db")
    sessionmaker = create_sessionmaker(engine)
    async with engine.begin() as connection:
        await connection.exec_driver_sql("CREATE TABLE counter (id INTEGER PRIMARY KEY, n INT)")
        await connection.exec_driver_sql("INSERT INTO counter VALUES (1, 1)")

    async def checker() -> None:
        async with sessionmaker() as session:
            if use_begin_write:
                await begin_write(session)
            n = (await session.execute(text("SELECT n FROM counter"))).scalar_one()
            await asyncio.sleep(0.2)
            await session.execute(text("UPDATE counter SET n = :n"), {"n": n * 100})
            await session.commit()

    async def editor() -> None:
        await asyncio.sleep(0.05)
        async with sessionmaker() as session:
            await begin_write(session)
            await session.execute(text("UPDATE counter SET n = n + 1"))
            await session.commit()

    await asyncio.gather(checker(), editor())
    async with sessionmaker() as session:
        final = (await session.execute(text("SELECT n FROM counter"))).scalar_one()
    await engine.dispose()
    # Serialized: checker 1 -> 100, then editor -> 101. Lost update: 100.
    assert final == (101 if use_begin_write else 100)
