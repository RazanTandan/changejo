"""Backup, verification, and restore of the SQLite database.

Uses the real app (migrations, API, check service, SQLite in WAL mode) with a
stub website, so the database looks like a real one: a monitor with a
baseline, a change, and a failed check.
"""

import shutil
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.db import backup as backup_module
from app.db.backup import (
    BackupError,
    create_backup,
    default_backup_path,
    restore_backup,
    verify_backup,
)
from app.main import create_app
from app.services.safe_fetcher import FetchError
from app.tests.conftest import make_settings
from app.tests.test_checks import StubWebsite, page
from app.tools import backup as backup_cli

EXPECTED = {"monitors": 1, "check_runs": 3, "observations": 2, "change_events": 1}


@asynccontextmanager
async def running_app(settings: Settings) -> AsyncIterator[tuple[FastAPI, AsyncClient]]:
    application = create_app(settings, fetcher=StubWebsite())
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield application, client


async def add_history(app: FastAPI, client: AsyncClient, name: str = "News") -> int:
    """One monitor with a baseline, a change, and a failed check."""
    site: StubWebsite = app.state.fetcher
    response = await client.post(
        "/api/monitors",
        json={"name": name, "url": "https://example.com/news", "check_interval_seconds": 3600},
    )
    assert response.status_code == 201, response.text
    monitor_id: int = response.json()["id"]
    site.body = page("Version 1.0")
    assert (await client.post(f"/api/monitors/{monitor_id}/check")).json()["status"] == "baseline"
    site.body = page("Version 2.0")
    assert (await client.post(f"/api/monitors/{monitor_id}/check")).json()["status"] == "changed"
    site.error = FetchError("timeout", "The website took too long to respond")
    assert (await client.post(f"/api/monitors/{monitor_id}/check")).json()["status"] == "failed"
    site.error = None
    return monitor_id


async def get(client: AsyncClient, path: str) -> Any:
    response = await client.get(path)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path, database_path=tmp_path / "data" / "monitor.db")


def names_starting_with(folder: Path, prefix: str) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.name.startswith(prefix))


def make_stale_wal_files(database: Path) -> list[Path]:
    leftovers = [Path(f"{database}-wal"), Path(f"{database}-shm")]
    for path in leftovers:
        path.write_bytes(b"stale")
    return leftovers


def copy_file(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)


def any_exist(paths: list[Path]) -> bool:
    return any(path.exists() for path in paths)


def journal_mode_byte(path: Path) -> int:
    # Byte 18 of the SQLite header: 1 = rollback journal (single file), 2 = WAL.
    return path.read_bytes()[18]


# --- create ----------------------------------------------------------------------


async def test_backup_while_running_contains_everything(settings: Settings, tmp_path: Path) -> None:
    target = tmp_path / "backup.db"
    async with running_app(settings) as (app, client):
        await add_history(app, client)
        info = create_backup(settings.database_path, target)

    assert info.path == target
    assert info.counts == EXPECTED
    assert info.size_bytes == target.stat().st_size
    assert info.schema_revision in backup_module.known_schema_revisions()
    # One self-contained file: no WAL mode, nothing next to it.
    assert journal_mode_byte(target) == 1
    assert names_starting_with(tmp_path, "backup") == ["backup.db"]


async def test_copying_the_live_file_misses_recent_changes_but_backup_does_not(
    settings: Settings, tmp_path: Path
) -> None:
    """Why the backup API is needed: while the app runs, recent changes are in
    the -wal file, so a plain copy of monitor.db alone is incomplete."""
    async with running_app(settings) as (app, client):
        await add_history(app, client)
        naive = tmp_path / "naive-copy.db"
        shutil.copyfile(settings.database_path, naive)
        info = create_backup(settings.database_path, tmp_path / "backup.db")

    assert info.counts == EXPECTED
    try:
        naive_counts = verify_backup(naive).counts
    except BackupError:
        naive_counts = None  # not even a usable database
    assert naive_counts != EXPECTED


async def test_backup_is_a_consistent_snapshot_during_a_write(
    settings: Settings, tmp_path: Path
) -> None:
    """A write transaction in progress neither blocks the backup nor leaks
    half-done changes into it."""
    async with running_app(settings) as (app, client):
        await add_history(app, client)
        writer = sqlite3.connect(settings.database_path, timeout=5)
        try:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("DELETE FROM change_events")
            info = create_backup(settings.database_path, tmp_path / "backup.db")
            writer.rollback()
        finally:
            writer.close()
    assert info.counts == EXPECTED


async def test_default_location_is_a_backups_folder_next_to_the_database(
    settings: Settings,
) -> None:
    async with running_app(settings) as (app, client):
        await add_history(app, client)
        info = create_backup(settings.database_path)
    assert info.path.parent == settings.database_path.parent / "backups"
    assert info.path.name.startswith("changejo-") and info.path.suffix == ".db"
    assert default_backup_path(
        Path("/x/monitor.db"), datetime(2026, 12, 25, 9, 5, 7, tzinfo=UTC)
    ) == Path("/x/backups/changejo-20261225-090507.db")


async def test_backup_never_overwrites(settings: Settings, tmp_path: Path) -> None:
    target = tmp_path / "backup.db"
    target.write_bytes(b"precious")
    async with running_app(settings):
        with pytest.raises(BackupError, match="already exists"):
            create_backup(settings.database_path, target)
    assert target.read_bytes() == b"precious"


def test_backup_of_a_missing_database_creates_nothing(tmp_path: Path) -> None:
    database = tmp_path / "missing.db"
    with pytest.raises(BackupError, match="No database"):
        create_backup(database, tmp_path / "backup.db")
    assert not database.exists()
    assert not (tmp_path / "backup.db").exists()


async def test_failed_verification_leaves_no_backup_file(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_during_verification: list[str] = []

    def broken(path: Path) -> Any:
        # A backup still being made/checked must not have the final name yet,
        # so a crash at this point can't leave something that looks finished.
        seen_during_verification.extend(names_starting_with(tmp_path, "backup"))
        raise BackupError("simulated damage")

    monkeypatch.setattr(backup_module, "verify_backup", broken)
    async with running_app(settings):
        with pytest.raises(BackupError, match="simulated damage"):
            create_backup(settings.database_path, tmp_path / "backup.db")
    assert seen_during_verification == ["backup.db.partial"]
    assert names_starting_with(tmp_path, "backup") == []


# --- verify ----------------------------------------------------------------------


@pytest.fixture
async def good_backup(tmp_path: Path) -> Path:
    """A backup (monitor "News" with history) made from a *separate* database,
    so the test's own database is untouched."""
    source = make_settings(tmp_path, database_path=tmp_path / "source" / "monitor.db")
    async with running_app(source) as (app, client):
        await add_history(app, client)
        return create_backup(source.database_path, tmp_path / "good.db").path


def monitor_names(database: Path) -> list[str]:
    connection = sqlite3.connect(database)
    try:
        return [row[0] for row in connection.execute("SELECT name FROM monitors ORDER BY id")]
    finally:
        connection.close()


def test_verify_rejects_a_file_that_is_not_a_database(tmp_path: Path) -> None:
    path = tmp_path / "notes.db"
    path.write_bytes(b"just some text, not SQLite" * 100)
    with pytest.raises(BackupError, match="Not a readable SQLite database"):
        verify_backup(path)


def test_verify_rejects_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(BackupError, match="not found"):
        verify_backup(tmp_path / "nope.db")


def test_verify_catches_damage_that_still_reads_normally(good_backup: Path) -> None:
    """An index that no longer matches its table: every count still looks
    right, only the integrity check notices."""
    connection = sqlite3.connect(good_backup)
    connection.execute("PRAGMA writable_schema=ON")
    connection.execute(
        "UPDATE sqlite_master SET sql = replace(sql, '(monitor_id,', '(id,') "
        "WHERE name = 'ix_check_runs_history'"
    )
    connection.commit()
    connection.close()
    connection = sqlite3.connect(good_backup)
    try:  # the damage is invisible to ordinary reads
        assert connection.execute("SELECT COUNT(*) FROM check_runs").fetchone()[0] == 3
    finally:
        connection.close()
    with pytest.raises(BackupError, match="damaged"):
        verify_backup(good_backup)


def test_verify_rejects_another_apps_database(tmp_path: Path) -> None:
    path = tmp_path / "other.db"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE notes (text TEXT)")
    connection.commit()
    connection.close()
    with pytest.raises(BackupError, match="Not a ChangeJo database"):
        verify_backup(path)


def test_verify_rejects_a_damaged_backup(good_backup: Path) -> None:
    data = bytearray(good_backup.read_bytes())
    page_size = int.from_bytes(data[16:18], "big")
    # Scribble over every page after the first (the header stays readable).
    for offset in range(page_size, len(data), page_size):
        data[offset : offset + 64] = b"\xff" * 64
    good_backup.write_bytes(bytes(data))
    with pytest.raises(BackupError, match="damaged|Not a readable"):
        verify_backup(good_backup)


def test_verify_rejects_a_backup_from_a_newer_version(good_backup: Path) -> None:
    connection = sqlite3.connect(good_backup)
    connection.execute("UPDATE alembic_version SET version_num = 'from_the_future'")
    connection.commit()
    connection.close()
    with pytest.raises(BackupError, match="newer version"):
        verify_backup(good_backup)


def test_verify_accepts_an_older_known_version(good_backup: Path) -> None:
    oldest = "8587bd9508fc"  # the initial schema
    assert oldest in backup_module.known_schema_revisions()
    connection = sqlite3.connect(good_backup)
    connection.execute("UPDATE alembic_version SET version_num = ?", (oldest,))
    connection.commit()
    connection.close()
    assert verify_backup(good_backup).schema_revision == "8587bd9508fc"


# --- restore ---------------------------------------------------------------------


async def test_restore_round_trip_brings_back_monitors_and_history(
    settings: Settings, tmp_path: Path
) -> None:
    async with running_app(settings) as (app, client):
        monitor_id = await add_history(app, client)
        before = {
            "monitor": await get(client, f"/api/monitors/{monitor_id}"),
            "checks": await get(client, f"/api/monitors/{monitor_id}/checks"),
            "versions": await get(client, f"/api/monitors/{monitor_id}/observations"),
            "changes": await get(client, f"/api/monitors/{monitor_id}/changes"),
        }
        backup = create_backup(settings.database_path, tmp_path / "backup.db").path
        # Things go wrong after the backup: the monitor is deleted, another added.
        assert (await client.delete(f"/api/monitors/{monitor_id}")).status_code == 204
        await add_history(app, client, name="Added later")

    result = restore_backup(backup, settings.database_path)
    assert result.restored.counts == EXPECTED
    assert result.previous_database is not None
    assert verify_backup(result.previous_database).counts == EXPECTED  # the replaced state is kept

    async with running_app(settings) as (app, client):
        monitors = await get(client, "/api/monitors")
        assert [m["name"] for m in monitors["items"]] == ["News"]
        assert await get(client, f"/api/monitors/{monitor_id}") == before["monitor"]
        assert await get(client, f"/api/monitors/{monitor_id}/checks") == before["checks"]
        assert await get(client, f"/api/monitors/{monitor_id}/observations") == before["versions"]
        changes = await get(client, f"/api/monitors/{monitor_id}/changes")
        assert changes == before["changes"]
        change = await get(client, f"/api/changes/{changes['items'][0]['id']}")
        assert "+Version 2.0" in change["diff_text"]
        # And the restored app keeps working: a new check is saved.
        app.state.fetcher.body = page("Version 2.0")
        check = await client.post(f"/api/monitors/{monitor_id}/check")
        assert check.json()["status"] == "unchanged"


async def test_restore_refuses_while_the_app_is_running(
    settings: Settings, good_backup: Path
) -> None:
    async with running_app(settings) as (app, client):
        await add_history(app, client, name="Live")
        with pytest.raises(BackupError, match="in use"):
            restore_backup(good_backup, settings.database_path)
        # Nothing was touched: the running app still works with its data.
        assert [m["name"] for m in (await get(client, "/api/monitors"))["items"]] == ["Live"]
        assert (await client.post("/api/monitors/1/check")).status_code == 200
    assert list(settings.database_path.parent.glob("*.before-restore-*")) == []


async def test_restore_on_a_fresh_install(settings: Settings, good_backup: Path) -> None:
    assert not settings.database_path.exists()
    result = restore_backup(good_backup, settings.database_path)
    assert result.previous_database is None
    async with running_app(settings) as (app, client):
        assert [m["name"] for m in (await get(client, "/api/monitors"))["items"]] == ["News"]


async def test_restore_removes_a_leftover_wal_from_another_database(
    settings: Settings, good_backup: Path, tmp_path: Path
) -> None:
    """monitor.db was deleted by hand but its -wal stayed behind. SQLite
    would replay that WAL over the restored file: the backup's "News" would
    silently turn into the other database's monitors."""
    other = make_settings(tmp_path, database_path=tmp_path / "other" / "monitor.db")
    async with running_app(other) as (app, client):
        await add_history(app, client, name="Other")
        # A real WAL full of the other database's pages (as after a crash).
        copy_file(Path(f"{other.database_path}-wal"), Path(f"{settings.database_path}-wal"))
    assert not settings.database_path.exists()

    result = restore_backup(good_backup, settings.database_path)
    assert monitor_names(settings.database_path) == ["News"]
    assert result.restored.counts == EXPECTED
    async with running_app(settings) as (app, client):
        assert [m["name"] for m in (await get(client, "/api/monitors"))["items"]] == ["News"]


async def test_restore_replaces_a_damaged_database_and_stale_wal(
    settings: Settings, good_backup: Path
) -> None:
    settings.database_path.parent.mkdir(parents=True, exist_ok=True)
    settings.database_path.write_bytes(b"garbage, not a database" * 50)
    leftovers = make_stale_wal_files(settings.database_path)

    result = restore_backup(good_backup, settings.database_path)
    assert not any_exist(leftovers)
    assert result.previous_database is not None
    assert result.previous_database.read_bytes().startswith(b"garbage")
    async with running_app(settings) as (app, client):
        assert (await get(client, "/api/monitors"))["total"] == 1


async def test_restore_of_an_invalid_backup_changes_nothing(
    settings: Settings, tmp_path: Path
) -> None:
    async with running_app(settings) as (app, client):
        await add_history(app, client, name="Keep me")
    original = settings.database_path.read_bytes()
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database" * 100)

    with pytest.raises(BackupError):
        restore_backup(bad, settings.database_path)
    assert settings.database_path.read_bytes() == original
    assert list(settings.database_path.parent.glob("*.before-restore-*")) == []


async def test_failed_copy_puts_the_previous_database_back(
    settings: Settings, good_backup: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running_app(settings) as (app, client):
        await add_history(app, client, name="Keep me")

    def disk_full(src: Any, dst: Any) -> None:
        Path(dst).write_bytes(b"half")
        raise OSError("disk full")

    monkeypatch.setattr(shutil, "copyfile", disk_full)
    with pytest.raises(OSError, match="disk full"):
        restore_backup(good_backup, settings.database_path)
    # The same database is back in place (its journal mode was switched by
    # the in-use check, so compare contents, not bytes).
    assert monitor_names(settings.database_path) == ["Keep me"]
    assert verify_backup(settings.database_path).counts == EXPECTED
    assert list(settings.database_path.parent.glob("*.restoring")) == []
    assert list(settings.database_path.parent.glob("*.before-restore-*")) == []


def test_restore_refuses_the_live_database_as_its_own_backup(good_backup: Path) -> None:
    with pytest.raises(BackupError, match="live database itself"):
        restore_backup(good_backup, good_backup)


# --- command line ------------------------------------------------------------------


async def test_command_line_create_verify_restore(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "cli.db"
    async with running_app(settings) as (app, client):
        await add_history(app, client)
        assert backup_cli.run(["create", str(target)], settings) == 0
        out = capsys.readouterr().out
        assert "Backup created and verified" in out
        assert "1 monitors, 3 check runs, 2 saved page versions, 1 changes" in out

        assert backup_cli.run(["restore", str(target)], settings) == 1
        assert "Stop ChangeJo's backend first" in capsys.readouterr().err

    assert backup_cli.run(["verify", str(target)], settings) == 0
    assert "Backup is valid" in capsys.readouterr().out
    assert backup_cli.run(["restore", str(target)], settings) == 0
    out = capsys.readouterr().out
    assert "Database restored" in out and "previous database kept as" in out


def test_command_line_reports_errors_without_a_traceback(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert backup_cli.run(["verify", str(tmp_path / "nope.db")], settings) == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("Error: Backup file not found")
    assert "Traceback" not in captured.err
