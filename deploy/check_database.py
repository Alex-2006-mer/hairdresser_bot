"""Read-only SQLite integrity and schema check."""

import argparse
import sqlite3
from pathlib import Path


def check_database(path: Path) -> None:
    connection = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"SQLite integrity check failed: {integrity}")
        foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
        if foreign_keys:
            raise RuntimeError(f"Foreign key violations found: {len(foreign_keys)}")
        duplicate = connection.execute(
            """
            SELECT booking_date, booking_time, COUNT(*)
            FROM bookings
            WHERE status = 'booked'
            GROUP BY booking_date, booking_time
            HAVING COUNT(*) > 1
            LIMIT 1
            """
        ).fetchone()
        if duplicate:
            raise RuntimeError(f"Duplicate active booking found: {duplicate[0]} {duplicate[1]}")
    finally:
        connection.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    arguments = parser.parse_args()
    check_database(arguments.database)
    print("SQLite integrity, foreign keys and active slots are valid")
