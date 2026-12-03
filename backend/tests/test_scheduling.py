from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.google_calendar import BusyBlock
from app.services.scheduling import free_slots

NY = ZoneInfo("America/New_York")


def at(day: int, h: int, m: int = 0) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=NY)  # Dec 7 2026 is a Monday


def test_skips_busy_time_and_caps_per_day():
    busy = [BusyBlock(start=at(7, 9), end=at(7, 10, 15))]
    slots = free_slots(busy, at(7, 0), at(7, 23), timedelta(minutes=30), "America/New_York")
    assert [s.start for s in slots] == [at(7, 10, 30), at(7, 11), at(7, 11, 30)]


def test_respects_working_hours_and_weekends():
    # Fri 5:45 PM to Mon: only Monday morning slots qualify.
    slots = free_slots([], at(11, 17, 45), at(14, 10), timedelta(minutes=30), "America/New_York")
    assert [s.start for s in slots] == [at(14, 9), at(14, 9, 30)]


def test_long_meeting_needs_contiguous_gap():
    busy = [BusyBlock(start=at(7, 10), end=at(7, 11)), BusyBlock(start=at(7, 12), end=at(7, 18))]
    slots = free_slots(busy, at(7, 9), at(7, 18), timedelta(minutes=90), "America/New_York")
    assert slots == []


def test_limit_overall():
    slots = free_slots([], at(7, 9), at(18, 18), timedelta(minutes=30), "America/New_York")
    assert len(slots) == 10
