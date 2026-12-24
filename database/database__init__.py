import os
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from telebot import types

DB_PATH = (
    Path(os.getenv("SALON_DB_PATH", Path(__file__).resolve().parents[1] / "hair_salon_bot.sqlite3"))
    .expanduser()
    .resolve()
)


def normalize_client_name(value: str) -> str:
    normalized = unicodedata.normalize("NFC", value or "")
    return " ".join(normalized.strip().split()).casefold()


@contextmanager
def db_connection():
    """Отдельное соединение на каждую операцию.

    Общий глобальный cursor нельзя использовать из нескольких потоков
    (telebot обрабатывает сообщения в пуле потоков + работает поток напоминаний),
    иначе: sqlite3.ProgrammingError: Recursive use of cursors not allowed.
    """
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        connection.create_function("CASEFOLD", 1, lambda value: (value or "").casefold())
        connection.create_function("NORMALIZE_NAME", 1, normalize_client_name)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_database():
    with db_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        for statement in SCHEMA:
            db.execute(statement)
        db.execute("INSERT OR IGNORE INTO work_schedule(id) VALUES(1)")
        columns = {row[1] for row in db.execute("PRAGMA table_info(bookings)")}
        if "duration_minutes" not in columns:
            db.execute("ALTER TABLE bookings ADD COLUMN duration_minutes INTEGER NOT NULL DEFAULT 30")
        if "reminder_attempts" not in columns:
            db.execute(
                "ALTER TABLE bookings ADD COLUMN reminder_attempts INTEGER NOT NULL DEFAULT 0"
            )
        duplicate = db.execute("""
            SELECT booking_date, booking_time FROM bookings
            WHERE status = 'booked'
            GROUP BY booking_date, booking_time HAVING COUNT(*) > 1
            LIMIT 1
        """).fetchone()
        if duplicate:
            raise RuntimeError(
                f"Duplicate active bookings at {duplicate[0]} {duplicate[1]}. "
                "Resolve duplicates before starting the application."
            )
        db.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS bookings_unique_active_slot
            ON bookings (booking_date, booking_time) WHERE status = 'booked'
        """)
        db.execute(
            "CREATE INDEX IF NOT EXISTS bookings_client_status_idx ON bookings(client_id, status)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS bookings_date_status_idx ON bookings(booking_date, status)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS bookings_reminder_idx ON bookings(status, reminder_sent, booking_date, booking_time)"
        )


SCHEMA = (
    """
        CREATE TABLE IF NOT EXISTS clients (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            full_name TEXT,
            registered_at TEXT NOT NULL
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER NOT NULL,
            booking_date TEXT NOT NULL,  -- YYYY-MM-DD
            booking_time TEXT NOT NULL,  -- HH:MM
            status TEXT NOT NULL DEFAULT 'booked',  -- booked | canceled | done
            created_at TEXT NOT NULL,
            reminder_sent INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(client_id) REFERENCES clients(user_id)
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS day_offs (
            date TEXT PRIMARY KEY -- YYYY-MM-DD manual day off
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS weekday_offs (
            weekday INTEGER PRIMARY KEY -- 0=Monday ... 6=Sunday
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS booking_write_limits (
            minute INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            attempts INTEGER NOT NULL,
            PRIMARY KEY (minute, user_id)
        )
    """,
    """CREATE TABLE IF NOT EXISTS work_schedule (
        id INTEGER PRIMARY KEY CHECK (id=1), start_time TEXT NOT NULL DEFAULT '09:00',
        end_time TEXT NOT NULL DEFAULT '18:30', duration_minutes INTEGER NOT NULL DEFAULT 30,
        weekdays TEXT NOT NULL DEFAULT '0,1,2,3,4,5,6', break_enabled INTEGER NOT NULL DEFAULT 0,
        break_start TEXT, break_end TEXT, revision INTEGER NOT NULL DEFAULT 1)""",
    """CREATE TABLE IF NOT EXISTS date_schedules (
        date TEXT PRIMARY KEY, is_working INTEGER NOT NULL, start_time TEXT, end_time TEXT,
        duration_minutes INTEGER, break_enabled INTEGER, break_start TEXT, break_end TEXT)""",
    """CREATE TABLE IF NOT EXISTS vacations (
        id INTEGER PRIMARY KEY AUTOINCREMENT, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
        UNIQUE(start_date, end_date))""",
)


def ensure_client(user: types.User | int, username: str = "", full_name: str = ""):
    """
    Ensure client exists. `user` may be telegram user object or integer (user_id).
    If user is int and negative, it's an offline client.
    """
    uid = user.id if hasattr(user, "id") else user
    if not username:
        username = getattr(user, "username", None) or ""
    if not full_name:
        # last_name у Telegram-пользователя часто None -> не вставляем слово "None"
        full_name = " ".join(
            filter(None, [getattr(user, "first_name", None), getattr(user, "last_name", None)])
        )
    with db_connection() as db:
        db.execute(
            "INSERT INTO clients(user_id, username, full_name, registered_at) VALUES(?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, full_name=excluded.full_name",
            (uid, username, full_name, datetime.now().isoformat()),
        )
