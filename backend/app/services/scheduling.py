"""Pure scheduling helpers: turn busy intervals into ranked free slots."""

from collections.abc import Iterable
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from app.services.google_calendar import BusyBlock


class Slot(BaseModel):
    start: datetime
    end: datetime


def free_slots(
    busy: list[BusyBlock],
    window_start: datetime,
    window_end: datetime,
    duration: timedelta,
    tz: str,
    day_start: time = time(9, 0),
    day_end: time = time(18, 0),
    step: timedelta = timedelta(minutes=30),
    max_per_day: int = 3,
    limit: int = 10,
    work_days: Iterable[int] = range(5),
    buffer: timedelta = timedelta(0),
) -> list[Slot]:
    """Free slots of `duration` inside working hours, earliest first.

    Mirrors the reference bot's behaviour: at most `max_per_day` options per day and
    `limit` overall, so the user gets a short spread of choices, not a wall of times.
    Slots start on `step` boundaries (e.g. :00 and :30) and only fall on `work_days`
    (Monday=0). `buffer` keeps that much free time either side of every busy block.
    `busy` may merge several people's calendars: a slot must be free for all of them.
    """
    zone = ZoneInfo(tz)
    days = set(work_days)
    busy_sorted = sorted(
        (BusyBlock(start=b.start - buffer, end=b.end + buffer) for b in busy),
        key=lambda b: b.start,
    )
    results: list[Slot] = []

    day = window_start.astimezone(zone).date()
    last_day = window_end.astimezone(zone).date()
    while day <= last_day and len(results) < limit:
        if day.weekday() in days:
            opens = datetime.combine(day, day_start, zone)
            closes = datetime.combine(day, day_end, zone)
            cursor = max(opens, _ceil_to_step(window_start.astimezone(zone), step))
            per_day = 0
            while cursor + duration <= min(closes, window_end) and per_day < max_per_day:
                end = cursor + duration
                clash = next((b for b in busy_sorted if b.start < end and b.end > cursor), None)
                if clash is None:
                    results.append(Slot(start=cursor, end=end))
                    per_day += 1
                    if len(results) >= limit:
                        break
                    cursor = end
                else:
                    cursor = _ceil_to_step(clash.end.astimezone(zone), step)
        day += timedelta(days=1)
    return results


def _ceil_to_step(dt: datetime, step: timedelta) -> datetime:
    minutes = int(step.total_seconds() // 60)
    base = dt.replace(second=0, microsecond=0)
    if base < dt:
        base += timedelta(minutes=1)
    remainder = base.minute % minutes
    return base if remainder == 0 else base + timedelta(minutes=minutes - remainder)
