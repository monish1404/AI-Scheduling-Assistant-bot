"""Scheduling preferences: validation, defaults and a one-line summary for Claude."""

from datetime import time

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Preferences, User

DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


class PreferencesData(BaseModel):
    work_start: time = time(9, 0)
    work_end: time = time(18, 0)
    work_days: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])
    buffer_minutes: int = Field(0, ge=0, le=120)
    default_duration_minutes: int = Field(30, ge=5, le=480)
    reminder_minutes: int | None = Field(10, ge=0, le=1440)

    @field_validator("work_days")
    @classmethod
    def _days(cls, days: list[int]) -> list[int]:
        cleaned = sorted(set(days))
        if not cleaned or any(d < 0 or d > 6 for d in cleaned):
            raise ValueError("work_days must be 1-7 weekday numbers, Monday=0 to Sunday=6")
        return cleaned

    @model_validator(mode="after")
    def _hours(self):
        if self.work_end <= self.work_start:
            raise ValueError("work_end must be after work_start")
        return self

    def describe(self) -> str:
        """Plain summary, e.g. 'working hours Mon-Fri 09:00-18:00, default meeting 30 min'."""
        parts = [
            f"working hours {_days_text(self.work_days)} "
            f"{self.work_start:%H:%M}-{self.work_end:%H:%M}",
            f"default meeting {self.default_duration_minutes} min",
            f"{self.buffer_minutes} min buffer between meetings"
            if self.buffer_minutes
            else "no buffer between meetings",
            f"reminders {self.reminder_minutes} min before events"
            if self.reminder_minutes is not None
            else "event reminders off",
        ]
        return ", ".join(parts)


def _days_text(days: list[int]) -> str:
    if days == list(range(days[0], days[-1] + 1)) and len(days) > 2:
        return f"{DAY_NAMES[days[0]]}-{DAY_NAMES[days[-1]]}"
    return ", ".join(DAY_NAMES[d] for d in days)


_FIELDS = list(PreferencesData.model_fields)


def load_preferences(user: User) -> PreferencesData:
    row = user.preferences
    if row is None:
        return PreferencesData()
    return PreferencesData.model_validate({f: getattr(row, f) for f in _FIELDS})


async def save_preferences(session: AsyncSession, user: User, data: PreferencesData) -> None:
    row = user.preferences
    if row is None:
        row = Preferences(user_id=user.id)
        session.add(row)
        user.preferences = row
    for f in _FIELDS:
        setattr(row, f, getattr(data, f))
    await session.flush()
