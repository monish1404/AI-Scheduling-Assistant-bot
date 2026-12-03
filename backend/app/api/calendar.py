from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from app.deps import CalendarDep
from app.services.google_calendar import CalendarError, CalendarEvent, NewEvent

router = APIRouter(prefix="/calendar", tags=["calendar"])


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@router.get("/events")
async def list_events(
    calendar: CalendarDep,
    start: Annotated[datetime | None, Query(description="Defaults to now")] = None,
    end: Annotated[datetime | None, Query(description="Defaults to start + 7 days")] = None,
) -> list[CalendarEvent]:
    start = _aware(start) if start else datetime.now(UTC)
    end = _aware(end) if end else start + timedelta(days=7)
    if end <= start:
        raise HTTPException(422, "end must be after start")
    try:
        return await calendar.list_events(start, end)
    except CalendarError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@router.post("/events", status_code=201)
async def create_event(calendar: CalendarDep, event: NewEvent) -> CalendarEvent:
    if event.end <= event.start:
        raise HTTPException(422, "end must be after start")
    try:
        return await calendar.create_event(event)
    except CalendarError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
