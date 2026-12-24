import logging
import time
from datetime import datetime, timedelta

from bot_in import bot
from config.config import REMINDER_CHECK_INTERVAL, REMINDER_HOURS_BEFORE, SALON_TIMEZONE
from database.database__init__ import db_connection

logger = logging.getLogger(__name__)


def booking_key(value: datetime) -> tuple[str, str]:
    return value.date().isoformat(), value.strftime("%H:%M")


def process_bookings(current_time: datetime) -> None:
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=SALON_TIMEZONE)
    else:
        current_time = current_time.astimezone(SALON_TIMEZONE)
    due_until = current_time + timedelta(hours=REMINDER_HOURS_BEFORE)
    with db_connection() as db:
        reminders = db.execute(
            """
            SELECT id
            FROM bookings
            WHERE status = 'booked' AND reminder_sent = 0 AND client_id > 0 AND reminder_attempts < 3
              AND (booking_date, booking_time) > (?, ?)
              AND (booking_date, booking_time) <= (?, ?)
            """,
            (*booking_key(current_time), *booking_key(due_until)),
        ).fetchall()

    for reminder in reminders:
        with db_connection() as db:
            booking = db.execute(
                """
                SELECT id, client_id, booking_date, booking_time
                FROM bookings
                WHERE id = ? AND status = 'booked' AND reminder_sent = 0
                  AND reminder_attempts < 3 AND client_id > 0
                """,
                (reminder["id"],),
            ).fetchone()
        if booking is None:
            continue

        booking_time = datetime.fromisoformat(
            f"{booking['booking_date']}T{booking['booking_time']}"
        ).replace(tzinfo=SALON_TIMEZONE)
        if booking_time <= current_time:
            continue

        try:
            bot.send_message(
                booking["client_id"],
                f"Напоминание о записи на {booking['booking_date']} в {booking['booking_time']}.",
            )
        except Exception as error:
            logger.warning(
                "Reminder for booking %s failed (%s, code %s); will retry",
                booking["id"],
                type(error).__name__,
                getattr(error, "error_code", None),
            )
            with db_connection() as db:
                db.execute(
                    """
                    UPDATE bookings SET reminder_attempts = reminder_attempts + 1
                    WHERE id = ? AND status = 'booked' AND reminder_sent = 0
                      AND booking_date = ? AND booking_time = ?
                      AND reminder_attempts < 3
                    """,
                    (booking["id"], booking["booking_date"], booking["booking_time"]),
                )
            continue

        with db_connection() as db:
            db.execute(
                """
                UPDATE bookings SET reminder_sent = 1
                WHERE id = ? AND status = 'booked' AND reminder_sent = 0
                  AND booking_date = ? AND booking_time = ?
                  AND reminder_attempts < 3
                """,
                (booking["id"], booking["booking_date"], booking["booking_time"]),
            )

    with db_connection() as db:
        db.execute(
            """
            UPDATE bookings SET status = 'done'
            WHERE status = 'booked' AND (booking_date, booking_time) < (?, ?)
            """,
            booking_key(current_time - timedelta(hours=1)),
        )


def reminder_and_cleanup_loop() -> None:
    while True:
        try:
            process_bookings(datetime.now(SALON_TIMEZONE))
        except Exception:
            logger.exception("Booking maintenance failed")
        time.sleep(REMINDER_CHECK_INTERVAL)
