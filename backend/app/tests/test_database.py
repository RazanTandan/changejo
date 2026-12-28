"""Database-level guarantees: migrations, pragmas, constraints, UTC handling."""

import asyncio
import re
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.migrate import run_migrations
from app.db.models import ChangeEvent, ComparisonConfig, ExtractionMode, Monitor, Observation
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


def _config(monitor_id: int, version: int = 1) -> ComparisonConfig:
    return ComparisonConfig(
        monitor_id=monitor_id, version=version, extraction_mode=ExtractionMode.HTML_FULL_PAGE
    )


def _observation(monitor_id: int, config_id: int, text_value: str = "t") -> Observation:
    return Observation(
        monitor_id=monitor_id,
        config_id=config_id,
        comparison_format="text-1",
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
    config_a, config_b = _config(a.id), _config(b.id)
    db_session.add_all([config_a, config_b])
    await db_session.flush()
    obs_a, obs_b = _observation(a.id, config_a.id), _observation(b.id, config_b.id)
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


async def test_observation_cannot_use_another_monitors_settings_version(
    db_session: AsyncSession,
) -> None:
    a, b = _monitor(), _monitor()
    db_session.add_all([a, b])
    await db_session.flush()
    config_b = _config(b.id)
    db_session.add(config_b)
    await db_session.flush()
    db_session.add(_observation(a.id, config_b.id))
    with pytest.raises(IntegrityError):
        await db_session.commit()


@pytest.mark.parametrize(
    "values",
    [
        {"version": 0},
        {"ignore_rules": {"kind": "css"}},  # not a list
        {"normalization": []},  # not an object
        {"extraction_expression": "main"},  # whole page with an expression
        {"extraction_mode": "html_xpath"},  # XPath without an expression
    ],
)
async def test_database_refuses_invalid_settings_versions(
    db_session: AsyncSession, values: dict[str, object]
) -> None:
    monitor = _monitor()
    db_session.add(monitor)
    await db_session.flush()
    config = _config(monitor.id)
    for name, value in values.items():
        setattr(config, name, value)
    db_session.add(config)
    with pytest.raises(IntegrityError):
        await db_session.commit()


@pytest.mark.parametrize("column", ["ignore_rules", "normalization"])
async def test_database_refuses_settings_that_are_not_json(
    db_session: AsyncSession, column: str
) -> None:
    monitor = _monitor()
    db_session.add(monitor)
    await db_session.flush()
    db_session.add(_config(monitor.id))
    await db_session.flush()
    with pytest.raises(IntegrityError):
        # The column name comes from the fixed parametrize list above.
        await db_session.execute(text(f"UPDATE comparison_configs SET {column} = 'not json'"))  # noqa: S608


@pytest.mark.parametrize("value", ['{"a": 1}', "3", "not json"])
async def test_database_refuses_ignored_counts_that_are_not_a_list(
    db_session: AsyncSession, value: str
) -> None:
    monitor = _monitor()
    db_session.add(monitor)
    await db_session.flush()
    config = _config(monitor.id)
    db_session.add(config)
    await db_session.flush()
    observation = _observation(monitor.id, config.id)
    observation.ignored_counts = [2, 0]  # one count per rule: accepted
    db_session.add(observation)
    db_session.add(_observation(monitor.id, config.id))  # NULL (no rules): accepted
    await db_session.flush()
    with pytest.raises(IntegrityError):
        await db_session.execute(
            text("UPDATE observations SET ignored_counts = :value"), {"value": value}
        )


async def test_a_settings_version_number_is_used_once_per_monitor(
    db_session: AsyncSession,
) -> None:
    a, b = _monitor(), _monitor()
    db_session.add_all([a, b])
    await db_session.flush()
    db_session.add_all([_config(a.id), _config(b.id)])  # each monitor has its own "1"
    await db_session.flush()
    db_session.add(_config(a.id))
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


def _check_constraints(create_sql: str) -> dict[str, str]:
    """CHECK constraints of a CREATE TABLE statement: name -> condition, without
    spaces and with ``IN (...)`` lists sorted (the models build some from a set)."""
    found = {}
    for match in re.finditer(r'CONSTRAINT\s+"?(\w+)"?\s+CHECK\s*\(', create_sql):
        depth, end = 1, match.end()
        while depth:
            depth += {"(": 1, ")": -1}.get(create_sql[end], 0)
            end += 1
        condition = re.sub(r"\s+", "", create_sql[match.end() : end - 1])
        found[match.group(1)] = re.sub(
            r"IN\(([^()]*)\)",
            lambda m: "IN(" + ",".join(sorted(m.group(1).split(","))) + ")",
            condition,
        )
    return found


async def test_check_constraints_of_models_and_migrations_match(tmp_path: Path) -> None:
    """Alembic's comparison ignores CHECK constraints: compare them here."""
    from sqlalchemy.dialects import sqlite
    from sqlalchemy.schema import CreateTable

    from app.db.base import Base

    engine = create_engine(tmp_path / "checks.db")
    await run_migrations(engine)
    async with engine.connect() as conn:
        rows = (
            await conn.execute(text("SELECT name, sql FROM sqlite_master WHERE type = 'table'"))
        ).all()
    await engine.dispose()
    migrated = {name: _check_constraints(sql or "") for name, sql in rows}
    for table in Base.metadata.sorted_tables:
        model = _check_constraints(str(CreateTable(table).compile(dialect=sqlite.dialect())))
        assert model == migrated[table.name], table.name
    assert "ck_change_events_json_diff_matches_format" in migrated["change_events"]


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


async def test_a_failed_upgrade_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Migrations are all or nothing: one failing late leaves the database as
    it was (not half-upgraded), so the same version can retry or restore."""
    from alembic import command

    from app.db import migrate

    path = tmp_path / "old.db"
    engine = create_engine(path)
    v2 = "2fed9d6af79e"
    async with engine.connect() as conn:
        await conn.run_sync(lambda c: command.upgrade(migrate._alembic_config(c), v2))
        await conn.commit()

    original = migrate._upgrade

    def fails_at_the_end(connection: object) -> None:
        original(connection)  # type: ignore[arg-type]  # every migration ran...
        raise RuntimeError("disk full")  # ...and then something failed

    monkeypatch.setattr(migrate, "_upgrade", fails_at_the_end)
    with pytest.raises(RuntimeError, match="disk full"):
        await run_migrations(engine)
    async with engine.connect() as conn:
        revision = (await conn.exec_driver_sql("SELECT version_num FROM alembic_version")).scalar()
        tables = await conn.run_sync(lambda c: inspect(c).get_table_names())
    assert revision == v2
    assert "comparison_configs" not in tables  # created, then undone

    monkeypatch.setattr(migrate, "_upgrade", original)
    await run_migrations(engine)  # and the upgrade can simply run again
    async with engine.connect() as conn:
        tables = await conn.run_sync(lambda c: inspect(c).get_table_names())
    await engine.dispose()
    assert "comparison_configs" in tables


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
