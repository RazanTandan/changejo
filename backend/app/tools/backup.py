"""Back up, verify, and restore ChangeJo's database from the command line.

    uv run python -m app.tools.backup create [FILE]   # safe while the app runs
    uv run python -m app.tools.backup verify FILE
    uv run python -m app.tools.backup restore FILE    # stop the backend first

Without FILE, ``create`` writes ``backups/changejo-<UTC time>.db`` next to the
database (``data/backups/`` by default). The database location comes from the
same settings as the app (``APP_DATABASE_PATH``). See ``app/db/backup.py`` for
how each step stays safe.
"""

import argparse
import sys
from pathlib import Path

from app.core.config import Settings, get_settings
from app.db.backup import BackupError, BackupInfo, create_backup, restore_backup, verify_backup

_LABELS = {
    "monitors": "monitors",
    "check_runs": "check runs",
    "observations": "saved page versions",
    "change_events": "changes",
}


def _describe(info: BackupInfo) -> str:
    contents = ", ".join(f"{info.counts[table]} {label}" for table, label in _LABELS.items())
    return (
        f"  file     : {info.path}\n"
        f"  size     : {info.size_bytes:,} bytes\n"
        f"  checked  : integrity OK, schema version {info.schema_revision}\n"
        f"  contains : {contents}"
    )


def run(argv: list[str], settings: Settings | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.tools.backup", description=__doc__.split("\n\n")[0]
    )
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="make a backup (safe while the app runs)")
    create.add_argument("file", nargs="?", type=Path, help="where to write it (must not exist)")
    verify = commands.add_parser("verify", help="check a backup and show what it contains")
    verify.add_argument("file", type=Path)
    restore = commands.add_parser("restore", help="replace the database with a backup")
    restore.add_argument("file", type=Path)
    args = parser.parse_args(argv)

    database = (settings or get_settings()).database_path
    try:
        if args.command == "create":
            info = create_backup(database, args.file)
            print("Backup created and verified:")
            print(_describe(info))
        elif args.command == "verify":
            info = verify_backup(args.file)
            print("Backup is valid:")
            print(_describe(info))
        else:
            result = restore_backup(args.file, database)
            print(f"Database restored to {database}:")
            print(_describe(result.restored))
            if result.previous_database is not None:
                print(f"  previous database kept as {result.previous_database}")
            print("Start the backend again to use it.")
    except BackupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


def main() -> None:
    sys.exit(run(sys.argv[1:]))


if __name__ == "__main__":
    main()
