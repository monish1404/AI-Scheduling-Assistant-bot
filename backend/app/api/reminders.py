from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from app.db import SessionDep
from app.deps import CurrentUser
from app.models import Reminder
from app.services.reminders import aware

router = APIRouter(prefix="/reminders", tags=["reminders"])


class ReminderOut(BaseModel):
    id: int
    kind: str
    text: str
    remind_at: datetime
    event_start: datetime | None
    due: bool


@router.get("")
async def list_reminders(user: CurrentUser, session: SessionDep) -> list[ReminderOut]:
    """Reminders not yet dismissed, from the last day onwards. `due` ones should show now."""
    now = datetime.now(UTC)
    rows = await session.scalars(
        select(Reminder)
        .where(
            Reminder.user_id == user.id,
            Reminder.dismissed_at.is_(None),
            Reminder.remind_at >= now - timedelta(days=1),
        )
        .order_by(Reminder.remind_at)
        .limit(100)
    )
    return [
        ReminderOut(
            id=r.id,
            kind=r.kind,
            text=r.text,
            remind_at=aware(r.remind_at),
            event_start=aware(r.event_start) if r.event_start else None,
            due=aware(r.remind_at) <= now,
        )
        for r in rows
    ]


@router.post("/{reminder_id}/dismiss", status_code=204)
async def dismiss_reminder(reminder_id: int, user: CurrentUser, session: SessionDep) -> None:
    reminder = await session.get(Reminder, reminder_id)
    if reminder is None or reminder.user_id != user.id:
        raise HTTPException(404, "Reminder not found")
    reminder.dismissed_at = reminder.dismissed_at or datetime.now(UTC)
    await session.commit()
