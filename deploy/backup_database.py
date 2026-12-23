"""Create and verify a consistent SQLite backup, even while the bot is running."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile


def backup_database(source: Path, destination: Path):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        with (
            closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original,
            closing(sqlite3.connect(temporary_path)) as copy,
        ):
            original.backup(copy)
            if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError("SQLite backup failed its integrity check")
        # Publishing with a hard link refuses to overwrite an existing backup.
        destination.hardlink_to(temporary_path)
    finally:
        temporary_path.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    backup_database(args.source, args.destination)
