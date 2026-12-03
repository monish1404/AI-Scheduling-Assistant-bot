"""Calendar tools exposed to Claude, with their JSON schemas and implementations."""

import json
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, EmailStr, Field, ValidationError, model_validator

from app.services.google_calendar import (
    CalendarError,
    CalendarEvent,
    EventPatch,
    GoogleCalendarClient,
    NewEvent,
)
from app.services.scheduling import free_slots


class ToolError(Exception):
    """An error the model should see and can recover from."""


# ---- Input models (validated before anything touches the calendar) --------------------


class ListEventsInput(BaseModel):
    start: datetime
    end: datetime


class FindFreeSlotsInput(BaseModel):
    start: datetime
    end: datetime
    duration_minutes: int = Field(30, ge=5, le=480)


class CreateEventInput(BaseModel):
    summary: str = Field(min_length=1, max_length=200)
    start: datetime
    end: datetime
    attendees: list[EmailStr] = []
    description: str | None = None
    location: str | None = None

    @model_validator(mode="after")
    def _order(self):
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self


class UpdateEventInput(BaseModel):
    event_id: str
    summary: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    attendees: list[EmailStr] | None = None
    description: str | None = None
    location: str | None = None


class DeleteEventInput(BaseModel):
    event_id: str


_ISO = "ISO 8601 local date-time in the user's time zone, no offset, e.g. 2026-12-08T15:00:00"

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_events",
        "description": (
            "List events on the user's primary Google Calendar between two times, in start "
            "order. Use it to answer 'what's on my calendar', to check for conflicts, and to "
            "find the event_id of an event before updating or deleting it."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "start": {"type": "string", "description": f"Range start. {_ISO}"},
                "end": {"type": "string", "description": f"Range end. {_ISO}"},
            },
            "required": ["start", "end"],
            "additionalProperties": False,
        },
    },
    {
        "name": "find_free_slots",
        "description": (
            "Find open slots of a given length on the user's calendar within a date range, "
            "on weekdays during working hours (9 AM-6 PM). Returns up to 10 slots, at most "
            "3 per day, earliest first. Use it to suggest times or check a time is free."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "start": {"type": "string", "description": f"Search from. {_ISO}"},
                "end": {"type": "string", "description": f"Search until. {_ISO}"},
                "duration_minutes": {
                    "type": "integer",
                    "description": "Slot length in minutes. Default 30.",
                },
            },
            "required": ["start", "end"],
            "additionalProperties": False,
        },
    },
    {
        "name": "create_event",
        "description": (
            "Propose a new event on the user's primary calendar. Nothing is written yet: the "
            "app shows the user a confirmation card (with any conflicts) and creates the "
            "event, emailing invitations to attendees, only if they press Confirm. Call it "
            "as soon as you know the title, day and time."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "Event title."},
                "start": {"type": "string", "description": _ISO},
                "end": {"type": "string", "description": _ISO},
                "attendees": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Guest email addresses. Omit if none.",
                },
                "description": {"type": "string"},
                "location": {"type": "string"},
            },
            "required": ["summary", "start", "end"],
            "additionalProperties": False,
        },
    },
    {
        "name": "update_event",
        "description": (
            "Propose a change to an existing event: move it, rename it, or change its guests. "
            "Pass only the fields that change. The user confirms on a card before anything "
            "is written."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string", "description": "id from list_events."},
                "summary": {"type": "string"},
                "start": {"type": "string", "description": _ISO},
                "end": {"type": "string", "description": _ISO},
                "attendees": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Full new guest list (replaces the old one).",
                },
                "description": {"type": "string"},
                "location": {"type": "string"},
            },
            "required": ["event_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "delete_event",
        "description": (
            "Propose cancelling an event (guests are notified if the user confirms). The user "
            "confirms on a card before anything is deleted."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"event_id": {"type": "string", "description": "id from list_events."}},
            "required": ["event_id"],
            "additionalProperties": False,
        },
    },
]

WRITE_TOOLS = {"create_event", "update_event", "delete_event"}


def _local(dt: datetime, tz: str) -> datetime:
    """Treat naive times from the model as wall-clock time in the user's zone."""
    return dt.replace(tzinfo=ZoneInfo(tz)) if dt.tzinfo is None else dt


def _wall(dt: datetime, tz: str) -> datetime:
    """Naive wall-clock time in the user's zone (what the Calendar API pairs with timeZone)."""
    return _local(dt, tz).astimezone(ZoneInfo(tz)).replace(tzinfo=None)


def _event_summary(ev: CalendarEvent) -> dict[str, Any]:
    out: dict[str, Any] = {"event_id": ev.id, "summary": ev.summary}
    if ev.all_day:
        out["all_day"], out["date"] = True, ev.start.date
    else:
        out["start"] = ev.start.date_time.isoformat() if ev.start.date_time else None
        out["end"] = ev.end.date_time.isoformat() if ev.end.date_time else None
    if ev.attendees:
        out["attendees"] = ev.attendees
    if ev.location:
        out["location"] = ev.location
    return out


# Called with (tool name, validated input, preview, tool_use_id); returns the action id.
Proposer = Callable[[str, dict[str, Any], dict[str, Any], str], Awaitable[int]]


class CalendarTools:
    def __init__(
        self, calendar: GoogleCalendarClient, tz: str, proposer: Proposer | None = None
    ) -> None:
        self.calendar = calendar
        self.tz = tz
        # With a proposer, write tools only propose; without one they act immediately
        # (used when the user confirms a proposal).
        self.proposer = proposer

    async def run(self, name: str, raw_input: dict[str, Any], tool_use_id: str = "") -> str:
        """Run one tool; return its JSON result. Raises ToolError for model-visible errors."""
        if name not in {t["name"] for t in TOOL_DEFINITIONS}:
            raise ToolError(f"Unknown tool: {name}")
        if name in WRITE_TOOLS and self.proposer is not None:
            return json.dumps(
                await self._guard(self._propose(name, raw_input, tool_use_id)), default=str
            )
        return json.dumps(await self._guard(getattr(self, f"_{name}")(raw_input)), default=str)

    async def execute(self, name: str, raw_input: dict[str, Any]) -> dict[str, Any]:
        """Carry out a confirmed write. Raises ToolError on failure."""
        if name not in WRITE_TOOLS:
            raise ToolError(f"Not a write tool: {name}")
        return await self._guard(getattr(self, f"_{name}")(raw_input))

    async def _guard(self, coro: Awaitable[dict[str, Any]]) -> dict[str, Any]:
        try:
            return await coro
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(map(str, e['loc'])) or 'input'}: {e['msg']}" for e in exc.errors()
            )
            raise ToolError(f"Invalid input: {problems}") from exc
        except CalendarError as exc:
            raise ToolError(str(exc)) from exc

    # ---- proposals ---------------------------------------------------------------------

    async def _conflicts(self, start: datetime, end: datetime, skip_id: str | None = None):
        events = await self.calendar.list_events(start, end)
        return [
            _event_summary(e)
            for e in events
            if e.id != skip_id
            and not e.all_day
            and e.start.date_time
            and e.end.date_time
            and e.start.date_time < end
            and e.end.date_time > start
        ]

    async def _propose(self, name: str, raw: dict, tool_use_id: str) -> dict[str, Any]:
        assert self.proposer is not None
        if name == "create_event":
            args = CreateEventInput.model_validate(raw)
            start, end = _local(args.start, self.tz), _local(args.end, self.tz)
            preview: dict[str, Any] = {
                "kind": "create",
                "summary": args.summary,
                "start": start.astimezone(ZoneInfo(self.tz)).isoformat(),
                "end": end.astimezone(ZoneInfo(self.tz)).isoformat(),
                "attendees": [str(a) for a in args.attendees],
                "location": args.location,
                "conflicts": await self._conflicts(start, end),
            }
        elif name == "update_event":
            args = UpdateEventInput.model_validate(raw)
            if not any(v is not None for k, v in args.model_dump().items() if k != "event_id"):
                raise ToolError("Nothing to change: pass at least one field to update")
            current = await self.calendar.get_event(args.event_id)
            cur = _event_summary(current)
            start = _local(args.start, self.tz) if args.start else current.start.date_time
            end = _local(args.end, self.tz) if args.end else current.end.date_time
            if args.start and not args.end and current.start.date_time and current.end.date_time:
                end = start + (current.end.date_time - current.start.date_time)  # keep length
                raw = {**raw, "end": _wall(end, self.tz).isoformat()}
            if start and end and end <= start:
                raise ToolError("Invalid input: end must be after start")
            zone = ZoneInfo(self.tz)
            moved = bool(args.start or args.end)
            changes: dict[str, Any] = {}
            if args.summary is not None:
                changes["summary"] = args.summary
            if moved and start and end:
                changes["start"] = start.astimezone(zone).isoformat()
                changes["end"] = end.astimezone(zone).isoformat()
            if args.attendees is not None:
                changes["attendees"] = [str(a) for a in args.attendees]
            if args.location is not None:
                changes["location"] = args.location
            conflicts = []
            if moved and start and end:
                conflicts = await self._conflicts(start, end, skip_id=args.event_id)
            preview = {
                "kind": "update",
                "event_id": args.event_id,
                "current": cur,
                "changes": changes,
                "conflicts": conflicts,
            }
        else:
            args = DeleteEventInput.model_validate(raw)
            current = await self.calendar.get_event(args.event_id)
            preview = {"kind": "delete", "event_id": args.event_id, **_event_summary(current)}

        action_id = await self.proposer(name, raw, preview, tool_use_id)
        return {
            "status": "awaiting_user_confirmation",
            "action_id": action_id,
            "preview": preview,
            "note": "A confirmation card is now shown to the user. Nothing has changed yet.",
        }

    async def _list_events(self, raw: dict) -> dict:
        args = ListEventsInput.model_validate(raw)
        events = await self.calendar.list_events(
            _local(args.start, self.tz), _local(args.end, self.tz)
        )
        return {"time_zone": self.tz, "events": [_event_summary(e) for e in events]}

    async def _find_free_slots(self, raw: dict) -> dict:
        args = FindFreeSlotsInput.model_validate(raw)
        start, end = _local(args.start, self.tz), _local(args.end, self.tz)
        busy = await self.calendar.busy_blocks(start, end)
        slots = free_slots(busy, start, end, timedelta(minutes=args.duration_minutes), self.tz)
        return {
            "time_zone": self.tz,
            "duration_minutes": args.duration_minutes,
            "slots": [{"start": s.start.isoformat(), "end": s.end.isoformat()} for s in slots],
        }

    async def _create_event(self, raw: dict) -> dict:
        args = CreateEventInput.model_validate(raw)
        ev = await self.calendar.create_event(
            NewEvent(
                summary=args.summary,
                start=_wall(args.start, self.tz),
                end=_wall(args.end, self.tz),
                attendees=[str(a) for a in args.attendees],
                description=args.description,
                location=args.location,
                time_zone=self.tz,
            )
        )
        return {"created": _event_summary(ev), "link": ev.html_link}

    async def _update_event(self, raw: dict) -> dict:
        args = UpdateEventInput.model_validate(raw)
        patch = EventPatch(
            summary=args.summary,
            start=_wall(args.start, self.tz) if args.start else None,
            end=_wall(args.end, self.tz) if args.end else None,
            attendees=[str(a) for a in args.attendees] if args.attendees is not None else None,
            description=args.description,
            location=args.location,
            time_zone=self.tz,
        )
        ev = await self.calendar.update_event(args.event_id, patch)
        return {"updated": _event_summary(ev)}

    async def _delete_event(self, raw: dict) -> dict:
        args = DeleteEventInput.model_validate(raw)
        await self.calendar.delete_event(args.event_id)
        return {"deleted": args.event_id}
