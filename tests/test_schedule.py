from datetime import datetime

import pytest

from schedule import SLOT_DURATIONS, overlaps, slots_for, validate_config


def test_all_supported_durations_and_last_slot():
    for duration in SLOT_DURATIONS:
        validate_config("09:00", "18:00", duration, [0])
        assert slots_for({"start": "09:00", "end": "18:00", "duration": duration})[-1]


def test_break_uses_half_open_intervals():
    config = {
        "start": "09:00",
        "end": "15:00",
        "duration": 45,
        "break_enabled": True,
        "break_start": "13:00",
        "break_end": "14:00",
    }
    slots = slots_for(config)
    assert "12:00" in slots
    assert "12:30" not in slots
    assert "14:00" in slots


def test_validation_rejects_invalid_config():
    with pytest.raises(ValueError):
        validate_config("10:00", "09:00", 30, [0])
    with pytest.raises(ValueError):
        validate_config("09:00", "10:00", 30, [])
    with pytest.raises(ValueError):
        validate_config("09:00", "10:00", 25, [0])


def test_interval_overlap_and_adjacent_intervals():
    start = datetime(2030, 1, 1, 10)
    assert overlaps(start, 60, datetime(2030, 1, 1, 10, 30), 30)
    assert not overlaps(start, 30, datetime(2030, 1, 1, 10, 30), 30)
