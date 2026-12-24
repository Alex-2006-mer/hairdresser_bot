import hashlib
import hmac
import json
import logging
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import date as date_cls
from datetime import datetime, timedelta
from time import sleep
from urllib.parse import parse_qsl

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config.config import (
    ADMINS,
    BOOKING_CUTOFF_HOURS,
    BOOKING_WRITES_PER_MINUTE,
    DATE_PICK_DAYS_AHEAD,
    MAX_ACTIVE_BOOKINGS,
    SALON_TIMEZONE,
    TOKEN,
)
from database.database__init__ import db_connection, initialize_database, normalize_client_name
from schedule import overlaps, slots_for, validate_config

logger = logging.getLogger("uvicorn.error").getChild(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()
    yield


app = FastAPI(lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=[], allow_methods=["*"], allow_headers=["*"])
app.mount("/static", StaticFiles(directory="webapp"), name="static")


def telegram_user(request: Request) -> dict:
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    if not init_data:
        raise HTTPException(status_code=401, detail="Telegram authorization is required")
    values = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = values.pop("hash", "")
    data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    secret_key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    if not received_hash or not hmac.compare_digest(expected_hash, received_hash):
        raise HTTPException(status_code=401, detail="Invalid Telegram authorization")
    try:
        auth_date = int(values["auth_date"])
        user = json.loads(values["user"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=401, detail="Invalid Telegram authorization") from error
    age = time.time() - auth_date
    if (
        not -60 <= age <= 24 * 60 * 60
        or not isinstance(user, dict)
        or type(user.get("id")) is not int
    ):
        raise HTTPException(
            status_code=401, detail="Telegram authorization has expired or is invalid"
        )
    return user


def require_admin(request: Request) -> int:
    user_id = telegram_user(request)["id"]
    if user_id not in ADMINS:
        raise HTTPException(status_code=403, detail="Нет доступа")
    return user_id


WORK_START_HOUR = 9
WORK_END_HOUR = 18  # последний слот начинается в 18:00
SLOT_MINUTES = 30


def _build_slot_times() -> list[str]:
    current = datetime(2000, 1, 1, WORK_START_HOUR)
    end = datetime(2000, 1, 1, WORK_END_HOUR)
    times = []
    while current <= end:
        times.append(current.strftime("%H:%M"))
        current += timedelta(minutes=SLOT_MINUTES)
    return times


SLOT_TIMES = _build_slot_times()


def schedule_for(db, day):
    row = db.execute("SELECT * FROM work_schedule WHERE id=1").fetchone()
    override = db.execute(
        "SELECT * FROM date_schedules WHERE date=?", (day.isoformat(),)
    ).fetchone()
    if override:
        if not override[1]:
            return None
        return {
            "start": override[2],
            "end": override[3],
            "duration": override[4],
            "break_enabled": bool(override[5]),
            "break_start": override[6],
            "break_end": override[7],
        }
    if day.weekday() not in {int(x) for x in row[4].split(",") if x}:
        return None
    return {
        "start": row[1],
        "end": row[2],
        "duration": row[3],
        "break_enabled": bool(row[5]),
        "break_start": row[6],
        "break_end": row[7],
    }


def slot_times(db, day):
    config = schedule_for(db, day)
    return slots_for(config) if config else []


def now() -> datetime:
    # Booking dates and times are stored as salon wall time.
    return datetime.now(SALON_TIMEZONE).replace(tzinfo=None)


def parse_date(value: str) -> date_cls:
    try:
        day = date_cls.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError("Expected YYYY-MM-DD")
        return day
    except ValueError as error:
        raise HTTPException(status_code=422, detail="Некорректная дата") from error


def check_booking_horizon(day: date_cls, is_admin: bool) -> None:
    if not is_admin and day >= now().date() + timedelta(days=DATE_PICK_DAYS_AHEAD):
        raise HTTPException(status_code=422, detail="Дата выходит за пределы периода записи")


def count_booking_attempt(user_id: int) -> None:
    with db_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        minute, elapsed = divmod(int(time.time()), 60)
        db.execute("DELETE FROM booking_write_limits WHERE minute < ?", (minute,))
        updated = db.execute(
            """
            INSERT INTO booking_write_limits(minute, user_id, attempts) VALUES (?, ?, 1)
            ON CONFLICT(minute, user_id) DO UPDATE SET attempts = attempts + 1
            WHERE attempts < ?
            """,
            (minute, user_id, BOOKING_WRITES_PER_MINUTE),
        )
        if not updated.rowcount:
            raise HTTPException(
                status_code=429,
                detail="Слишком много попыток. Повторите позже.",
                headers={"Retry-After": str(60 - elapsed)},
            )


def send_notification(chat_id: int, message: str, event: str) -> None:
    from bot_in import bot

    for attempt in range(2):
        try:
            bot.send_message(chat_id, message)
            return
        except Exception as error:
            logger.warning(
                "Telegram notification failed (%s), attempt %d (%s)",
                event,
                attempt + 1,
                type(error).__name__,
            )
            if attempt == 0:
                sleep(0.2)


def earliest_booking_dt(is_admin: bool) -> datetime:
    """Клиент записывается не ближе чем через BOOKING_CUTOFF_HOURS.
    Админ может записать на любое время, которое ещё не началось."""
    return now() if is_admin else now() + timedelta(hours=BOOKING_CUTOFF_HOURS)


def day_is_off(db: sqlite3.Connection, day) -> bool:
    return (
        schedule_for(db, day) is None
        or (
            db.execute("SELECT 1 FROM weekday_offs WHERE weekday=?", (day.weekday(),)).fetchone()
            is not None
            or db.execute("SELECT 1 FROM day_offs WHERE date=?", (day.isoformat(),)).fetchone()
            is not None
        )
        or db.execute(
            "SELECT 1 FROM vacations WHERE start_date<=? AND end_date>=?",
            (day.isoformat(), day.isoformat()),
        ).fetchone()
        is not None
    )


def booked_times(db: sqlite3.Connection, date_value: str) -> set[str]:
    return {
        row[0]
        for row in db.execute(
            "SELECT booking_time FROM bookings WHERE booking_date=? AND status='booked'",
            (date_value,),
        ).fetchall()
    }


def free_slot_times(db: sqlite3.Connection, day, is_admin: bool) -> list[str]:
    """Единственное место, где решается, что слот свободен: день рабочий,
    время не занято и не прошло / не слишком близко. И счётчики, и список слотов берутся отсюда."""
    if day_is_off(db, day):
        return []
    earliest = earliest_booking_dt(is_admin)
    return [
        t
        for t in slot_times(db, day)
        if datetime.combine(day, datetime.strptime(t, "%H:%M").time()) >= earliest
        and slot_is_available(db, day, t)
    ]


def slot_is_available(
    db: sqlite3.Connection, day, time_value: str, ignore_same_start: bool = False
) -> bool:
    config = schedule_for(db, day)
    if not config:
        return False
    start = datetime.combine(day, datetime.strptime(time_value, "%H:%M").time())
    for row in db.execute(
        "SELECT booking_time, COALESCE(duration_minutes,30) FROM bookings WHERE booking_date=? AND status='booked'",
        (day.isoformat(),),
    ):
        existing = datetime.combine(day, datetime.strptime(row[0], "%H:%M").time())
        if ignore_same_start and existing == start:
            continue
        if overlaps(start, config["duration"], existing, row[1]):
            return False
    return True


def validate_booking_datetime(
    db: sqlite3.Connection, date_value: str, time_value: str, is_admin: bool = False
) -> datetime:
    day = parse_date(date_value)
    check_booking_horizon(day, is_admin)
    config = schedule_for(db, day)
    if not config or time_value not in slot_times(db, day):
        raise HTTPException(status_code=422, detail="Некорректное время записи")
    booking_dt = datetime.combine(day, datetime.strptime(time_value, "%H:%M").time())
    if booking_dt < earliest_booking_dt(is_admin):
        raise HTTPException(status_code=422, detail="На это время уже нельзя записаться")
    if day_is_off(db, day):
        raise HTTPException(status_code=422, detail="Салон не работает в этот день")
    end = booking_dt + timedelta(minutes=config["duration"])
    if (
        config.get("break_enabled")
        and booking_dt.time() < datetime.strptime(config["break_end"], "%H:%M").time()
        and end.time() > datetime.strptime(config["break_start"], "%H:%M").time()
    ):
        raise HTTPException(status_code=422, detail="Время попадает на обеденный перерыв")
    if not slot_is_available(db, day, time_value, ignore_same_start=True):
        raise HTTPException(status_code=409, detail="Время уже занято")
    return booking_dt


def ensure_webapp_client(db: sqlite3.Connection, user: dict) -> None:
    full_name = " ".join(filter(None, [user.get("first_name", ""), user.get("last_name", "")]))
    db.execute(
        """
        INSERT INTO clients(user_id, username, full_name, registered_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, full_name=excluded.full_name
        """,
        (user["id"], user.get("username", ""), full_name, datetime.now().isoformat()),
    )


@app.get("/")
def index():
    return FileResponse("webapp/index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/is_admin")
def is_admin(request: Request):
    return {"is_admin": telegram_user(request)["id"] in ADMINS}


@app.get("/api/salon")
def salon():
    return {"timezone": SALON_TIMEZONE.key, "booking_days": DATE_PICK_DAYS_AHEAD}


@app.get("/api/slots")
def get_slots(date: str, request: Request, admin: bool = False):
    user = telegram_user(request)
    if admin and user["id"] not in ADMINS:
        raise HTTPException(status_code=403, detail="Нет доступа")
    day = parse_date(date)
    check_booking_horizon(day, admin)
    with db_connection() as db:
        free = set(free_slot_times(db, day, is_admin=admin))
        times = slot_times(db, day)
    return {"date": day.isoformat(), "slots": [{"time": t, "free": t in free} for t in times]}


class BookRequest(BaseModel):
    user_id: int
    date: str
    time: str


@app.post("/api/book")
def book(req: BookRequest, request: Request):
    user = telegram_user(request)
    if req.user_id != user["id"]:
        raise HTTPException(status_code=403, detail="Нельзя записывать другого пользователя")
    count_booking_attempt(user["id"])
    with db_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        booking_dt = validate_booking_datetime(db, req.date, req.time)
        booking_date, booking_time = booking_dt.date().isoformat(), booking_dt.strftime("%H:%M")
        if booking_time in booked_times(db, booking_date):
            return {"ok": False, "error": "Слот уже занят"}
        current = now()
        active = db.execute(
            "SELECT COUNT(*) FROM bookings WHERE client_id = ? AND status = 'booked' AND (booking_date, booking_time) >= (?, ?)",
            (user["id"], current.date().isoformat(), current.strftime("%H:%M")),
        ).fetchone()[0]
        if active >= MAX_ACTIVE_BOOKINGS:
            raise HTTPException(status_code=409, detail="Достигнут лимит активных записей")
        ensure_webapp_client(db, user)
        db.execute(
            "INSERT INTO bookings(client_id, booking_date, booking_time, status, created_at, reminder_sent, duration_minutes) VALUES(?, ?, ?, 'booked', ?, 0, ?)",
            (
                user["id"],
                booking_date,
                booking_time,
                datetime.now().isoformat(),
                schedule_for(db, booking_dt.date())["duration"],
            ),
        )
    for admin_id in ADMINS:
        send_notification(
            admin_id,
            f"📝 Новая запись!\nДата: {booking_date}\nВремя: {booking_time}\nUser ID: {user['id']}",
            "admin_booking",
        )
    send_notification(
        user["id"],
        f"✅ Вы записаны!\n📅 Дата: {booking_date}\n⏰ Время: {booking_time}",
        "client_booking",
    )
    return {"ok": True}


@app.get("/api/my_bookings")
def my_bookings(user_id: int, request: Request):
    if user_id != telegram_user(request)["id"]:
        raise HTTPException(status_code=403, detail="Нет доступа")
    with db_connection() as db:
        rows = db.execute(
            "SELECT id, booking_date, booking_time FROM bookings WHERE client_id=? AND status='booked' ORDER BY booking_date, booking_time",
            (user_id,),
        ).fetchall()
    return {"bookings": [{"id": row[0], "date": row[1], "time": row[2]} for row in rows]}


class CancelRequest(BaseModel):
    booking_id: int
    user_id: int


@app.post("/api/cancel")
def cancel(req: CancelRequest, request: Request):
    if req.user_id != telegram_user(request)["id"]:
        raise HTTPException(status_code=403, detail="Нет доступа")
    count_booking_attempt(req.user_id)
    with db_connection() as db:
        row = db.execute(
            "SELECT booking_date, booking_time, status FROM bookings WHERE id=? AND client_id=?",
            (req.booking_id, req.user_id),
        ).fetchone()
        if not row or row[2] != "booked":
            raise HTTPException(status_code=409, detail="Активная запись не найдена")
        if (row[0], row[1]) <= (now().date().isoformat(), now().strftime("%H:%M")):
            raise HTTPException(status_code=409, detail="Нельзя отменить уже начавшееся посещение")
        result = db.execute(
            "UPDATE bookings SET status='canceled' WHERE id=? AND client_id=? AND status='booked'",
            (req.booking_id, req.user_id),
        )
        if not result.rowcount:
            raise HTTPException(status_code=409, detail="Активная запись не найдена")
    return {"ok": True}


@app.get("/api/admin/bookings")
def admin_bookings(user_id: int, request: Request, date: str | None = None):
    if user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    day = parse_date(date) if date else now().date()
    date_value = day.isoformat()
    with db_connection() as db:
        rows = db.execute(
            """
            SELECT b.id, b.booking_time, c.full_name FROM bookings b
            JOIN clients c ON b.client_id = c.user_id
            WHERE b.booking_date=? AND b.status='booked' ORDER BY b.booking_time
            """,
            (date_value,),
        ).fetchall()
        day_off = day_is_off(db, day)
        free = free_slot_times(db, day, is_admin=True)
        total_slots = len(slot_times(db, day))
    return {
        "date": date_value,
        "bookings": [{"id": row[0], "time": row[1], "name": row[2]} for row in rows],
        "free": free,
        "day_off": day_off,
        "total_slots": total_slots,
    }


class DeleteBookingRequest(BaseModel):
    user_id: int
    booking_id: int


@app.post("/api/admin/delete_booking")
def admin_delete_booking(req: DeleteBookingRequest, request: Request):
    if req.user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    with db_connection() as db:
        row = db.execute(
            "SELECT client_id, booking_date, booking_time, status FROM bookings WHERE id=?",
            (req.booking_id,),
        ).fetchone()
        if not row:
            return {"ok": False, "error": "Запись не найдена"}
        if row[3] != "booked":
            return {"ok": False, "error": "Запись уже завершена или отменена"}
        db.execute("UPDATE bookings SET status='canceled' WHERE id=?", (req.booking_id,))
    if row[0] > 0:
        send_notification(
            row[0],
            f"❌ Ваша запись на {row[1]} в {row[2]} была отменена администратором.",
            "admin_cancellation",
        )
    return {"ok": True}


@app.get("/api/admin/clients")
def admin_clients(
    user_id: int,
    request: Request,
    source: str = Query("all", pattern="^(all|telegram|manual)$"),
    search: str = Query("", max_length=100),
):
    if user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    search = search.strip().lstrip("@").strip()
    with db_connection() as db:
        rows = db.execute(
            """
            SELECT user_id, username, full_name, registered_at
            FROM clients
            WHERE (? = 'all' OR (? = 'telegram' AND user_id > 0) OR (? = 'manual' AND user_id < 0))
              AND (? = '' OR instr(CASEFOLD(COALESCE(full_name, '') || ' ' || COALESCE(username, '')), CASEFOLD(?)) > 0)
            ORDER BY registered_at DESC
            """,
            (source, source, source, search, search),
        ).fetchall()
        count_rows = db.execute(
            """
            SELECT
                COUNT(*) AS all_count,
                SUM(CASE WHEN user_id > 0 THEN 1 ELSE 0 END) AS telegram_count,
                SUM(CASE WHEN user_id < 0 THEN 1 ELSE 0 END) AS manual_count
            FROM clients
            """
        ).fetchone()
    return {
        "clients": [
            {
                "id": row[0],
                "username": row[1] or "",
                "name": row[2],
                "registered_at": row[3],
                "source": "telegram" if row[0] > 0 else "manual",
            }
            for row in rows
        ],
        "counts": {
            "all": count_rows[0],
            "telegram": count_rows[1] or 0,
            "manual": count_rows[2] or 0,
        },
    }


@app.get("/api/admin/clients/{client_id}/history")
def admin_client_history(
    client_id: int,
    request: Request,
    limit: int = Query(10, ge=1, le=50),
    offset: int = Query(0, ge=0),
):
    require_admin(request)
    now = datetime.now(SALON_TIMEZONE)
    today, current_clock = now.date().isoformat(), now.strftime("%H:%M")
    with db_connection() as db:
        client = db.execute(
            "SELECT user_id, username, full_name, registered_at FROM clients WHERE user_id = ?",
            (client_id,),
        ).fetchone()
        if client is None:
            raise HTTPException(status_code=404, detail="Клиент не найден")

        stats = db.execute(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN status = 'booked' AND (booking_date, booking_time) > (?, ?) THEN 1 ELSE 0 END) AS upcoming,
                   SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END) AS completed,
                   SUM(CASE WHEN status = 'canceled' THEN 1 ELSE 0 END) AS canceled,
                   SUM(CASE WHEN status = 'booked' AND (booking_date, booking_time) <= (?, ?) THEN 1 ELSE 0 END) AS past
            FROM bookings WHERE client_id = ?
            """,
            (today, current_clock, today, current_clock, client_id),
        ).fetchone()
        next_booking = db.execute(
            """
            SELECT booking_date, booking_time FROM bookings
            WHERE client_id = ? AND status = 'booked'
              AND (booking_date, booking_time) > (?, ?)
            ORDER BY booking_date, booking_time LIMIT 1
            """,
            (client_id, today, current_clock),
        ).fetchone()
        upcoming_rows = db.execute(
            """
            SELECT id, booking_date, booking_time, status FROM bookings
            WHERE client_id = ? AND status = 'booked'
              AND (booking_date, booking_time) > (?, ?)
            ORDER BY booking_date, booking_time
            """,
            (client_id, today, current_clock),
        ).fetchall()
        history_rows = db.execute(
            """
            SELECT id, booking_date, booking_time, status FROM bookings
            WHERE client_id = ? AND (status != 'booked' OR (booking_date, booking_time) <= (?, ?))
            ORDER BY booking_date DESC, booking_time DESC LIMIT ? OFFSET ?
            """,
            (client_id, today, current_clock, limit + 1, offset),
        ).fetchall()
    has_more = len(history_rows) > limit
    history_rows = history_rows[:limit]

    def booking_item(row):
        return {"id": row[0], "date": row[1], "time": row[2], "status": row[3]}

    return {
        "client": {
            "name": client[2],
            "username": client[1] or "",
            "source": "telegram" if client[0] > 0 else "manual",
            "registered_at": client[3],
        },
        "statistics": {
            "total": stats[0],
            "upcoming": stats[1] or 0,
            "completed": stats[2] or 0,
            "canceled": stats[3] or 0,
            "past": stats[4] or 0,
        },
        "next_booking": {"date": next_booking[0], "time": next_booking[1]}
        if next_booking
        else None,
        "upcoming_bookings": [booking_item(row) for row in upcoming_rows],
        "history": [booking_item(row) for row in history_rows],
        "pagination": {"limit": limit, "offset": offset, "has_more": has_more},
    }


class AddClientRequest(BaseModel):
    user_id: int
    name: str
    date: str
    time: str


@app.post("/api/admin/add_client")
def admin_add_client(req: AddClientRequest, request: Request):
    if require_admin(request) != req.user_id:
        raise HTTPException(status_code=403, detail="Нет доступа")
    name = req.name.strip()
    if not name or len(name) > 100:
        raise HTTPException(status_code=422, detail="Введите имя клиента (до 100 символов)")
    with db_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        normalized_name = normalize_client_name(name)
        duplicate = db.execute(
            "SELECT user_id FROM clients WHERE NORMALIZE_NAME(full_name) = ? LIMIT 1",
            (normalized_name,),
        ).fetchone()
        if duplicate:
            raise HTTPException(
                status_code=409,
                detail="Клиент с таким именем уже существует. Выберите его из списка или уточните имя нового клиента.",
            )
        booking_dt = validate_booking_datetime(db, req.date, req.time, is_admin=True)
        booking_date, booking_time = booking_dt.date().isoformat(), booking_dt.strftime("%H:%M")
        if booking_time in booked_times(db, booking_date):
            return {"ok": False, "error": "Слот уже занят"}
        row = db.execute("SELECT MIN(user_id) FROM clients WHERE user_id < 0").fetchone()
        fake_id = (row[0] - 1) if row and row[0] else -1
        db.execute(
            "INSERT INTO clients(user_id, username, full_name, registered_at) VALUES(?, ?, ?, ?)",
            (fake_id, "", name, datetime.now().isoformat()),
        )
        db.execute(
            "INSERT INTO bookings(client_id, booking_date, booking_time, status, created_at, reminder_sent, duration_minutes) VALUES(?, ?, ?, 'booked', ?, 0, ?)",
            (
                fake_id,
                booking_date,
                booking_time,
                datetime.now().isoformat(),
                schedule_for(db, booking_dt.date())["duration"],
            ),
        )
    return {"ok": True}


class ExistingClientBookingRequest(BaseModel):
    user_id: int
    date: str
    time: str


@app.post("/api/admin/clients/{client_id}/bookings")
def admin_book_existing_client(client_id: int, req: ExistingClientBookingRequest, request: Request):
    if require_admin(request) != req.user_id:
        raise HTTPException(status_code=403, detail="Нет доступа")
    with db_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        client = db.execute(
            "SELECT user_id FROM clients WHERE user_id = ?", (client_id,)
        ).fetchone()
        if client is None:
            raise HTTPException(status_code=404, detail="Клиент не найден")
        booking_dt = validate_booking_datetime(db, req.date, req.time, is_admin=True)
        booking_date, booking_time = booking_dt.date().isoformat(), booking_dt.strftime("%H:%M")
        if booking_time in booked_times(db, booking_date):
            raise HTTPException(status_code=409, detail="Слот уже занят")
        db.execute(
            "INSERT INTO bookings(client_id, booking_date, booking_time, status, created_at, reminder_sent, duration_minutes) VALUES(?, ?, ?, 'booked', ?, 0, ?)",
            (
                client_id,
                booking_date,
                booking_time,
                datetime.now().isoformat(),
                schedule_for(db, booking_dt.date())["duration"],
            ),
        )
    if client_id > 0:
        send_notification(
            client_id,
            f"✅ Администратор записал вас на посещение.\n\n📅 Дата: {booking_date}\n⏰ Время: {booking_time}\n\nПосмотреть запись можно в разделе «Мои записи».",
            "admin_rebooking",
        )
    return {"ok": True}


class DayoffRequest(BaseModel):
    user_id: int
    date: str


@app.get("/api/admin/dayoffs")
def get_dayoffs(user_id: int, request: Request):
    if user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    with db_connection() as db:
        rows = db.execute("SELECT date FROM day_offs ORDER BY date").fetchall()
    return {"dayoffs": [row[0] for row in rows]}


@app.post("/api/admin/dayoff/add")
def add_dayoff(req: DayoffRequest, request: Request):
    if req.user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    day = parse_date(req.date).isoformat()
    with db_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        active_count = sum(
            visit_is_unfinished(date_cls.fromisoformat(day), row[0], row[1])
            for row in db.execute(
                "SELECT booking_time,COALESCE(duration_minutes,30) FROM bookings WHERE booking_date=? AND status='booked'",
                (day,),
            ).fetchall()
        )
        if active_count:
            raise HTTPException(
                status_code=409, detail=f"На этот день есть активные записи: {active_count}"
            )
        db.execute("INSERT OR IGNORE INTO day_offs(date) VALUES(?)", (day,))
    return {"ok": True}


@app.post("/api/admin/dayoff/remove")
def remove_dayoff(req: DayoffRequest, request: Request):
    if req.user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    with db_connection() as db:
        db.execute("DELETE FROM day_offs WHERE date=?", (parse_date(req.date).isoformat(),))
    return {"ok": True}


class ScheduleRequest(BaseModel):
    user_id: int
    start: str
    end: str
    duration: int
    weekdays: list[int]
    break_enabled: bool = False
    break_start: str | None = None
    break_end: str | None = None
    revision: int | None = None


class DateScheduleRequest(BaseModel):
    user_id: int
    date: str
    is_working: bool
    start: str | None = None
    end: str | None = None
    duration: int | None = None
    break_enabled: bool = False
    break_start: str | None = None
    break_end: str | None = None


class VacationRequest(BaseModel):
    user_id: int
    start_date: str
    end_date: str


def schedule_payload(row):
    return {
        "start": row[1],
        "end": row[2],
        "duration": row[3],
        "weekdays": [int(x) for x in row[4].split(",") if x],
        "break_enabled": bool(row[5]),
        "break_start": row[6],
        "break_end": row[7],
        "revision": row[8],
    }


def schedule_conflicts_for_base(db, request: ScheduleRequest) -> list[sqlite3.Row]:
    """Find active future visits invalidated by a candidate base schedule."""
    rows = db.execute(
        "SELECT b.booking_date,b.booking_time,b.duration_minutes,c.full_name "
        "FROM bookings b JOIN clients c ON c.user_id=b.client_id "
        "WHERE b.status='booked' "
        "ORDER BY b.booking_date,b.booking_time",
        (),
    ).fetchall()
    conflicts = []
    for row in rows:
        day = date_cls.fromisoformat(row[0])
        booking_start = datetime.combine(day, datetime.strptime(row[1], "%H:%M").time())
        if booking_start + timedelta(minutes=row[2] or 30) <= now():
            continue
        if db.execute(
            "SELECT 1 FROM vacations WHERE start_date<=? AND end_date>=?", (row[0], row[0])
        ).fetchone():
            conflicts.append(row)
            continue
        if db.execute("SELECT 1 FROM day_offs WHERE date=?", (row[0],)).fetchone():
            conflicts.append(row)
            continue
        override = db.execute(
            "SELECT is_working FROM date_schedules WHERE date=?", (row[0],)
        ).fetchone()
        if override:
            if not override[0]:
                conflicts.append(row)
            continue
        if day.weekday() not in request.weekdays:
            conflicts.append(row)
            continue
        start = datetime.combine(day, datetime.strptime(row[1], "%H:%M").time())
        end = start + timedelta(minutes=row[2] or 30)
        work_start = datetime.combine(day, datetime.strptime(request.start, "%H:%M").time())
        work_end = datetime.combine(day, datetime.strptime(request.end, "%H:%M").time())
        if start < work_start or end > work_end:
            conflicts.append(row)
            continue
        if request.break_enabled:
            break_start = datetime.combine(
                day, datetime.strptime(request.break_start, "%H:%M").time()
            )
            break_end = datetime.combine(day, datetime.strptime(request.break_end, "%H:%M").time())
            if start < break_end and end > break_start:
                conflicts.append(row)
    return conflicts


def visit_is_unfinished(day, time_value: str, duration_minutes: int | None) -> bool:
    visit_start = datetime.combine(day, datetime.strptime(time_value, "%H:%M").time())
    return visit_start + timedelta(minutes=duration_minutes or 30) > now()


def booking_conflicts_for_config(db, day, config: dict | None) -> list[sqlite3.Row]:
    rows = db.execute(
        "SELECT b.booking_time,b.duration_minutes,c.full_name FROM bookings b "
        "JOIN clients c ON c.user_id=b.client_id WHERE b.booking_date=? AND b.status='booked'",
        (day.isoformat(),),
    ).fetchall()
    rows = [row for row in rows if visit_is_unfinished(day, row[0], row[1])]
    if not config:
        return rows
    start_limit = datetime.combine(day, datetime.strptime(config["start"], "%H:%M").time())
    end_limit = datetime.combine(day, datetime.strptime(config["end"], "%H:%M").time())
    break_start = break_end = None
    if config.get("break_enabled"):
        break_start = datetime.combine(
            day, datetime.strptime(config["break_start"], "%H:%M").time()
        )
        break_end = datetime.combine(day, datetime.strptime(config["break_end"], "%H:%M").time())
    conflicts = []
    for row in rows:
        visit_start = datetime.combine(day, datetime.strptime(row[0], "%H:%M").time())
        visit_end = visit_start + timedelta(minutes=row[1] or 30)
        if visit_end <= now():
            continue
        if (
            visit_start < start_limit
            or visit_end > end_limit
            or (break_start and visit_start < break_end and visit_end > break_start)
        ):
            conflicts.append(row)
    return conflicts


@app.get("/api/admin/work-schedule")
def get_work_schedule(user_id: int, request: Request):
    if user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    with db_connection() as db:
        return schedule_payload(db.execute("SELECT * FROM work_schedule WHERE id=1").fetchone())


@app.put("/api/admin/work-schedule")
def save_work_schedule(req: ScheduleRequest, request: Request):
    if req.user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    try:
        validate_config(
            req.start,
            req.end,
            req.duration,
            req.weekdays,
            req.break_enabled,
            req.break_start,
            req.break_end,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with db_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT revision FROM work_schedule WHERE id=1").fetchone()[0]
        if req.revision is not None and req.revision != current:
            raise HTTPException(
                status_code=409, detail="Настройки уже изменены другим администратором"
            )
        candidate_conflicts = schedule_conflicts_for_base(db, req)
        if candidate_conflicts:
            summary = ", ".join(f"{row[0]} {row[1]}" for row in candidate_conflicts[:5])
            raise HTTPException(
                status_code=409,
                detail=f"Невозможно сохранить график. Конфликтующих записей: {len(candidate_conflicts)} ({summary})",
            )
        db.execute(
            "UPDATE work_schedule SET start_time=?,end_time=?,duration_minutes=?,weekdays=?,break_enabled=?,break_start=?,break_end=?,revision=revision+1 WHERE id=1",
            (
                req.start,
                req.end,
                req.duration,
                ",".join(map(str, sorted(req.weekdays))),
                int(req.break_enabled),
                req.break_start,
                req.break_end,
            ),
        )
        return {"ok": True, "revision": current + 1}


@app.get("/api/admin/vacations")
def get_vacations(user_id: int, request: Request):
    if user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    with db_connection() as db:
        return {
            "vacations": [
                dict(row)
                for row in db.execute(
                    "SELECT id,start_date,end_date FROM vacations ORDER BY start_date"
                )
            ]
        }


@app.get("/api/admin/date-schedules")
def get_date_schedules(user_id: int, request: Request):
    if user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    with db_connection() as db:
        return {
            "schedules": [
                dict(row) for row in db.execute("SELECT * FROM date_schedules ORDER BY date")
            ]
        }


@app.post("/api/admin/date-schedules")
def save_date_schedule(req: DateScheduleRequest, request: Request):
    if req.user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    day = parse_date(req.date)
    if req.is_working:
        try:
            validate_config(
                req.start,
                req.end,
                req.duration,
                [day.weekday()],
                req.break_enabled,
                req.break_start,
                req.break_end,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    with db_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        proposed = (
            None
            if not req.is_working
            else {
                "start": req.start,
                "end": req.end,
                "break_enabled": req.break_enabled,
                "break_start": req.break_start,
                "break_end": req.break_end,
            }
        )
        active = len(booking_conflicts_for_config(db, day, proposed))
        if active:
            raise HTTPException(
                status_code=409,
                detail=f"Невозможно сохранить график. На это время уже есть {active} записи",
            )
        db.execute(
            "INSERT INTO date_schedules(date,is_working,start_time,end_time,duration_minutes,break_enabled,break_start,break_end) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(date) DO UPDATE SET is_working=excluded.is_working,start_time=excluded.start_time,end_time=excluded.end_time,duration_minutes=excluded.duration_minutes,break_enabled=excluded.break_enabled,break_start=excluded.break_start,break_end=excluded.break_end",
            (
                day.isoformat(),
                int(req.is_working),
                req.start,
                req.end,
                req.duration,
                int(req.break_enabled),
                req.break_start,
                req.break_end,
            ),
        )
    return {"ok": True}


@app.delete("/api/admin/date-schedules/{date}")
def delete_date_schedule(date: str, user_id: int, request: Request):
    if user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    day = parse_date(date)
    with db_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        base = db.execute(
            "SELECT start_time,end_time,duration_minutes,weekdays,break_enabled,break_start,break_end FROM work_schedule WHERE id=1"
        ).fetchone()
        active = db.execute(
            "SELECT booking_time,COALESCE(duration_minutes,30) FROM bookings WHERE booking_date=? AND status='booked'",
            (day.isoformat(),),
        ).fetchall()
        active = [
            row
            for row in active
            if datetime.combine(day, datetime.strptime(row[0], "%H:%M").time())
            + timedelta(minutes=row[1])
            > now()
        ]
        if active:
            if day.weekday() not in {int(value) for value in base[3].split(",") if value}:
                raise HTTPException(
                    status_code=409,
                    detail=f"Невозможно удалить настройку. Конфликтующих записей: {len(active)}",
                )
            work_start = datetime.combine(day, datetime.strptime(base[0], "%H:%M").time())
            work_end = datetime.combine(day, datetime.strptime(base[1], "%H:%M").time())
            for booking_time, duration in active:
                start = datetime.combine(day, datetime.strptime(booking_time, "%H:%M").time())
                end = start + timedelta(minutes=duration)
                if start < work_start or end > work_end:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Невозможно удалить настройку. Конфликтующих записей: {len(active)}",
                    )
        if active and base[4]:
            break_start = datetime.combine(day, datetime.strptime(base[5], "%H:%M").time())
            break_end = datetime.combine(day, datetime.strptime(base[6], "%H:%M").time())
            for booking_time, duration in active:
                start = datetime.combine(day, datetime.strptime(booking_time, "%H:%M").time())
                if start < break_end and start + timedelta(minutes=duration) > break_start:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Невозможно удалить настройку. Конфликтующих записей: {len(active)}",
                    )
        db.execute("DELETE FROM date_schedules WHERE date=?", (day.isoformat(),))
    return {"ok": True}


@app.post("/api/admin/vacations")
def add_vacation(req: VacationRequest, request: Request):
    if req.user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    start, end = parse_date(req.start_date), parse_date(req.end_date)
    if end < start:
        raise HTTPException(status_code=422, detail="Окончание отпуска раньше начала")
    with db_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute(
            "SELECT 1 FROM vacations WHERE start_date<=? AND end_date>=?",
            (end.isoformat(), start.isoformat()),
        ).fetchone():
            raise HTTPException(
                status_code=409, detail="Период отпуска пересекается с существующим"
            )
        conflict = db.execute(
            "SELECT booking_date,booking_time,COALESCE(duration_minutes,30) FROM bookings WHERE status='booked' AND booking_date BETWEEN ? AND ?",
            (start.isoformat(), end.isoformat()),
        ).fetchall()
        conflict = [
            row
            for row in conflict
            if visit_is_unfinished(date_cls.fromisoformat(row[0]), row[1], row[2])
        ]
        if conflict:
            raise HTTPException(
                status_code=409,
                detail=f"Невозможно добавить отпуск. Конфликтующих записей: {len(conflict)}",
            )
        db.execute(
            "INSERT INTO vacations(start_date,end_date) VALUES(?,?)",
            (start.isoformat(), end.isoformat()),
        )
    return {"ok": True}


@app.delete("/api/admin/vacations/{vacation_id}")
def delete_vacation(vacation_id: int, user_id: int, request: Request):
    if user_id != require_admin(request):
        raise HTTPException(status_code=403, detail="Нет доступа")
    with db_connection() as db:
        db.execute("DELETE FROM vacations WHERE id=?", (vacation_id,))
    return {"ok": True}
