import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

os.environ.setdefault("TOKEN", "123456:test-only")
os.environ.setdefault("ADMINS", "99")
os.environ.setdefault("PYTHON_DOTENV_DISABLED", "1")

import background
from database import database__init__ as database


@pytest.fixture
def reminder_db(monkeypatch):
    with TemporaryDirectory() as folder:
        path = Path(folder) / "reminders.sqlite3"
        monkeypatch.setattr(database, "DB_PATH", path)
        database.initialize_database()
        with database.db_connection() as db:
            db.execute(
                "INSERT INTO clients(user_id, username, full_name, registered_at) VALUES(1, '', 'Client', ?)",
                (datetime.now().isoformat(),),
            )
            db.execute(
                "INSERT INTO clients(user_id, username, full_name, registered_at) VALUES(-1, '', 'Offline', ?)",
                (datetime.now().isoformat(),),
            )
        yield path


def add_booking(
    client_id: int, *, date_value="2030-01-02", time_value="12:00", status="booked",
    reminder_sent=0, attempts=0,
):
    with database.db_connection() as db:
        cursor = db.execute(
            """
            INSERT INTO bookings(
                client_id, booking_date, booking_time, status, created_at,
                reminder_sent, reminder_attempts
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (client_id, date_value, time_value, status, datetime.now().isoformat(), reminder_sent, attempts),
        )
        return cursor.lastrowid


def run_cycle():
    background.process_bookings(datetime(2030, 1, 1, 12, 0))


def test_timezone_aware_background_cycle(reminder_db):
    add_booking(1)
    with patch.object(background.bot, "send_message") as mocked:
        background.process_bookings(datetime(2030, 1, 1, 12, 0, tzinfo=ZoneInfo("Europe/Chisinau")))
    mocked.assert_called_once()


@pytest.mark.parametrize(
    ("date_value", "current_time"),
    [
        ("2030-01-02", datetime(2030, 1, 1, 12, 0, tzinfo=ZoneInfo("Europe/Chisinau"))),
        ("2030-07-02", datetime(2030, 7, 1, 12, 0, tzinfo=ZoneInfo("Europe/Chisinau"))),
    ],
)
def test_winter_and_summer_salon_timezone(reminder_db, date_value, current_time):
    add_booking(1, date_value=date_value)
    with patch.object(background.bot, "send_message") as mocked:
        background.process_bookings(current_time)
    mocked.assert_called_once()


def test_cancel_during_first_send_skips_second_booking(reminder_db):
    first = add_booking(1)
    second = add_booking(1, time_value="12:30")

    def send(chat_id, _message):
        if chat_id == 1:
            with database.db_connection() as db:
                db.execute("UPDATE bookings SET status='canceled' WHERE id=?", (second,))

    with patch.object(background.bot, "send_message", side_effect=send) as mocked:
        run_cycle()

    assert mocked.call_count == 1
    with database.db_connection() as db:
        assert db.execute("SELECT reminder_sent FROM bookings WHERE id=?", (first,)).fetchone()[0] == 1
        assert db.execute("SELECT reminder_sent FROM bookings WHERE id=?", (second,)).fetchone()[0] == 0


def test_admin_cancellation_before_send_is_skipped(reminder_db):
    booking_id = add_booking(1)
    with database.db_connection() as db:
        db.execute("UPDATE bookings SET status='canceled' WHERE id=?", (booking_id,))

    with patch.object(background.bot, "send_message") as mocked:
        run_cycle()

    mocked.assert_not_called()


def test_active_client_receives_one_reminder(reminder_db):
    add_booking(1)
    with patch.object(background.bot, "send_message") as mocked:
        run_cycle()
        run_cycle()
    mocked.assert_called_once()


@pytest.mark.parametrize("status", ["done", "canceled"])
def test_inactive_booking_is_not_reminded(reminder_db, status):
    add_booking(1, status=status)
    with patch.object(background.bot, "send_message") as mocked:
        run_cycle()
    mocked.assert_not_called()


def test_offline_client_is_not_reminded(reminder_db):
    add_booking(-1)
    with patch.object(background.bot, "send_message") as mocked:
        run_cycle()
    mocked.assert_not_called()


def test_three_failed_attempts_stop_retrying(reminder_db):
    add_booking(1, attempts=2)
    with patch.object(background.bot, "send_message", side_effect=ConnectionError()):
        run_cycle()
    with database.db_connection() as db:
        assert db.execute("SELECT reminder_attempts FROM bookings").fetchone()[0] == 3

    with patch.object(background.bot, "send_message") as mocked:
        run_cycle()
    mocked.assert_not_called()


def test_temporary_telegram_error_retries_next_cycle(reminder_db):
    add_booking(1)
    with patch.object(background.bot, "send_message", side_effect=ConnectionError()):
        run_cycle()
    with database.db_connection() as db:
        assert db.execute("SELECT reminder_sent FROM bookings").fetchone()[0] == 0
        assert db.execute("SELECT reminder_attempts FROM bookings").fetchone()[0] == 1

    with patch.object(background.bot, "send_message") as mocked:
        run_cycle()
    mocked.assert_called_once()


def test_old_database_gets_reminder_attempts_migration(reminder_db):
    with database.db_connection() as db:
        db.execute("CREATE TABLE IF NOT EXISTS marker(value INTEGER)")
        db.execute("ALTER TABLE bookings RENAME TO old_bookings")
        db.execute(
            """
            CREATE TABLE bookings(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_id INTEGER NOT NULL,
                booking_date TEXT NOT NULL,
                booking_time TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                reminder_sent INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        db.execute(
            """
            INSERT INTO bookings(id, client_id, booking_date, booking_time, status, created_at, reminder_sent)
            SELECT id, client_id, booking_date, booking_time, status, created_at, reminder_sent
            FROM old_bookings
            """
        )
        db.execute("DROP TABLE old_bookings")
    database.initialize_database()
    with database.db_connection() as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(bookings)")}
        assert "reminder_attempts" in columns
