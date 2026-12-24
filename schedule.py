"""Persistent salon schedule resolution and interval helpers."""

from datetime import date, datetime, time, timedelta

SLOT_DURATIONS = (15, 20, 30, 45, 60, 90, 120)


def hhmm(value: str) -> time:
    try:
        parsed = datetime.strptime(value, "%H:%M").time()
    except (TypeError, ValueError) as exc:
        raise ValueError("Время должно быть в формате HH:MM") from exc
    return parsed


def validate_config(
    start: str,
    end: str,
    duration: int,
    weekdays: list[int],
    break_enabled=False,
    break_start=None,
    break_end=None,
):
    start_t, end_t = hhmm(start), hhmm(end)
    if start_t >= end_t:
        raise ValueError("Начало должно быть раньше окончания")
    if duration not in SLOT_DURATIONS:
        raise ValueError("Недопустимая длительность записи")
    if not weekdays or any(day not in range(7) for day in weekdays):
        raise ValueError("Выберите хотя бы один рабочий день")
    if (end_t.hour * 60 + end_t.minute - start_t.hour * 60 - start_t.minute) < duration:
        raise ValueError("Рабочий день короче записи")
    if break_enabled:
        bs, be = hhmm(break_start), hhmm(break_end)
        if not (start_t < bs < be < end_t):
            raise ValueError("Перерыв должен быть внутри рабочего дня")
        config = {
            "start": start,
            "end": end,
            "duration": duration,
            "break_enabled": True,
            "break_start": break_start,
            "break_end": break_end,
        }
        if not slots_for(config):
            raise ValueError("После применения перерыва не остаётся доступного слота")


def slots_for(config: dict) -> list[str]:
    start = hhmm(config["start"])
    end = hhmm(config["end"])
    duration = config["duration"]
    cursor = start
    result = []
    while datetime.combine(date.min, cursor) + timedelta(minutes=duration) <= datetime.combine(
        date.min, end
    ):
        nxt = (datetime.combine(date.min, cursor) + timedelta(minutes=duration)).time()
        if not config.get("break_enabled") or not (
            cursor < hhmm(config["break_end"]) and nxt > hhmm(config["break_start"])
        ):
            result.append(cursor.strftime("%H:%M"))
        cursor = nxt
        if (
            config.get("break_enabled")
            and cursor < hhmm(config["break_end"])
            and cursor >= hhmm(config["break_start"])
        ):
            cursor = hhmm(config["break_end"])
    return result


def overlaps(start: datetime, duration: int, other_start: datetime, other_duration: int) -> bool:
    return (
        start < other_start + timedelta(minutes=other_duration)
        and start + timedelta(minutes=duration) > other_start
    )
