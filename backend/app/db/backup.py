"""Back up, verify, and restore the SQLite database.

Why not just copy ``monitor.db``? The database runs in WAL mode: recent
changes live in ``monitor.db-wal`` until SQLite merges them into the main
file. Copying the main file while the app runs can miss those changes, or
catch a half-written page. Instead:

- **Backup** uses SQLite's online backup API, which copies a consistent
  snapshot (WAL included) even while the app is running and writing. The
  copy is converted to a single self-contained file and checked before it
  gets its final name, so a half-made backup never looks like a real one.
- **Verify** opens a backup read-only, runs ``PRAGMA integrity_check``,
  confirms it is a ChangeJo database from this or an older version, and
  counts what it contains.
- **Restore** refuses to run while the app has the database open (SQLite
  only lets a connection leave WAL mode when it is the only one), keeps the
  current database as ``*.before-restore-<time>``, and puts the backup in
  place. Older backups are upgraded by the normal migrations at startup.

A backup contains every monitor and all history (check runs, saved page
versions, changes). It does not contain settings or secrets: those live in
``.env``.
"""

import os
import shutil
import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

_BACKEND_DIR = Path(__file__).resolve().parents[2]

# What a backup is counted by, in the order shown to the user.
TABLES = ("monitors", "check_runs", "observations", "change_events")

# How long a backup waits for a writer to finish before giving up.
_BUSY_TIMEOUT_SECONDS = 30.0


class BackupError(Exception):
    """A backup, verification, or restore was refused or failed (message is user-facing)."""


@dataclass(frozen=True)
class BackupInfo:
    path: Path
    size_bytes: int
    schema_revision: str
    counts: dict[str, int]


@dataclass(frozen=True)
class RestoreResult:
    restored: BackupInfo
    # Where the database that was replaced was kept (None if there was none).
    previous_database: Path | None


def default_backup_path(database_path: Path, now: datetime | None = None) -> Path:
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%d-%H%M%S")
    return database_path.parent / "backups" / f"changejo-{stamp}.db"


def known_schema_revisions() -> set[str]:
    script = ScriptDirectory.from_config(Config(_BACKEND_DIR / "alembic.ini"))
    return {revision.revision for revision in script.walk_revisions()}


def _open_existing(
    path: Path, mode: str, timeout: float = _BUSY_TIMEOUT_SECONDS
) -> sqlite3.Connection:
    # A URI with mode=ro/rw never creates a missing file (plain connect would
    # silently create an empty database).
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode={mode}", uri=True, timeout=timeout)


def verify_backup(path: Path) -> BackupInfo:
    """Check that ``path`` is an intact ChangeJo database this version can use."""
    if not path.is_file():
        raise BackupError(f"Backup file not found: {path}")
    try:
        connection = _open_existing(path, "ro")
        try:
            result = [row[0] for row in connection.execute("PRAGMA integrity_check")]
            if result != ["ok"]:
                raise BackupError(f"Backup is damaged (integrity check failed): {path}")
            tables = {
                row[0]
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            missing = [t for t in (*TABLES, "alembic_version") if t not in tables]
            if missing:
                raise BackupError(f"Not a ChangeJo database (missing {', '.join(missing)}): {path}")
            revisions = [
                row[0] for row in connection.execute("SELECT version_num FROM alembic_version")
            ]
            counts = {
                table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608 (fixed names)
                for table in TABLES
            }
        finally:
            connection.close()
    except sqlite3.DatabaseError as exc:
        # "file is not a database", "database disk image is malformed", ...
        raise BackupError(f"Not a readable SQLite database ({exc}): {path}") from None
    if len(revisions) != 1:
        raise BackupError(f"Backup has no clear schema version: {path}")
    if revisions[0] not in known_schema_revisions():
        raise BackupError(
            f"Backup was made by a newer version of ChangeJo (schema {revisions[0]}); "
            "update ChangeJo before restoring it"
        )
    return BackupInfo(path, path.stat().st_size, revisions[0], counts)


def create_backup(database_path: Path, destination: Path | None = None) -> BackupInfo:
    """Copy a consistent snapshot of the database to ``destination`` and verify it.

    Safe while the app is running. Never overwrites an existing file.
    """
    if not database_path.is_file():
        raise BackupError(f"No database at {database_path}")
    target = destination or default_backup_path(database_path)
    if target.exists():
        raise BackupError(f"{target} already exists; choose another name")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    partial.unlink(missing_ok=True)
    try:
        source = _open_existing(database_path, "rw")
        try:
            copy = sqlite3.connect(partial)
            try:
                # All pages in one step: one consistent snapshot, while the
                # app keeps reading and writing (WAL lets it).
                source.backup(copy)
                # One self-contained file (no -wal/-shm needed next to it).
                copy.execute("PRAGMA journal_mode=DELETE")
            finally:
                copy.close()
        finally:
            source.close()
        info = verify_backup(partial)
        os.replace(partial, target)
    except sqlite3.DatabaseError as exc:
        partial.unlink(missing_ok=True)
        raise BackupError(f"Backup failed ({exc})") from None
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return replace(info, path=target)


def _make_sure_not_in_use(database_path: Path) -> None:
    """Refuse if another connection (the running app) has the database open.

    Leaving WAL mode needs exclusive access, so it fails while the app is
    running. When it succeeds, SQLite has also merged the -wal file into the
    main file, so the file moved aside is complete on its own.
    """
    try:
        connection = _open_existing(database_path, "rw", timeout=0)
        try:
            connection.execute("PRAGMA journal_mode=DELETE")
        finally:
            connection.close()
    except sqlite3.DatabaseError as exc:
        if exc.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise BackupError(
                "The database is in use. Stop ChangeJo's backend first, then restore."
            ) from None
        # Damaged or not a database: nothing can be using it as a database,
        # and replacing it is exactly what a restore is for.


def restore_backup(
    backup_path: Path, database_path: Path, now: datetime | None = None
) -> RestoreResult:
    """Replace the database with a verified backup. The app must be stopped."""
    verify_backup(backup_path)  # refuse a bad backup before touching anything
    if database_path.exists() and backup_path.resolve() == database_path.resolve():
        raise BackupError("That file is the live database itself; choose a backup file")
    database_path.parent.mkdir(parents=True, exist_ok=True)

    previous: Path | None = None
    if database_path.exists():
        _make_sure_not_in_use(database_path)
        stamp = (now or datetime.now(UTC)).strftime("%Y%m%d-%H%M%S")
        previous = database_path.with_name(f"{database_path.name}.before-restore-{stamp}")
        if previous.exists():
            raise BackupError(f"{previous} already exists; try again in a second")
        try:
            os.replace(database_path, previous)
        except OSError as exc:
            # On Windows a file another program has open can't be moved.
            raise BackupError(
                f"Could not move the current database aside ({type(exc).__name__}); "
                "is ChangeJo still running?"
            ) from None
    # Leftovers belong to no database now; SQLite would misread them.
    for suffix in ("-wal", "-shm", "-journal"):
        Path(f"{database_path}{suffix}").unlink(missing_ok=True)

    incoming = database_path.with_name(database_path.name + ".restoring")
    try:
        shutil.copyfile(backup_path, incoming)
        os.replace(incoming, database_path)
        restored = verify_backup(database_path)
    except BaseException:
        # Leave things as they were: no half-restored database.
        incoming.unlink(missing_ok=True)
        if previous is not None:
            os.replace(previous, database_path)
        raise
    return RestoreResult(restored=restored, previous_database=previous)
