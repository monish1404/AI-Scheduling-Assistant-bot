"""Calendar tools exposed to Claude, with their JSON schemas and implementations."""

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, time, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, EmailStr, Field, ValidationError, model_validator

from app.services.google_calendar import (
    CalendarError,
    CalendarEvent,
    EventPatch,
    GoogleCalendarClient,
    NewEvent,
)
from app.services.preferences import PreferencesData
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
    duration_minutes: int | None = Field(None, ge=5, le=480)
    attendees: list[EmailStr] = Field([], max_length=20)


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


class UpdatePreferencesInput(BaseModel):
    work_start: time | None = None
    work_end: time | None = None
    work_days: list[int] | None = None
    buffer_minutes: int | None = None
    default_duration_minutes: int | None = None
    event_reminders: bool | None = None
    reminder_minutes: int | None = None


class SetReminderInput(BaseModel):
    text: str = Field(min_length=1, max_length=300)
    remind_at: datetime


class CancelReminderInput(BaseModel):
    reminder_id: int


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
            "Find open slots of a given length within a date range, on the user's working "
            "days and hours, keeping their buffer between meetings. With attendees, a slot "
            "must also be free on each attendee's calendar (only calendars shared with the "
            "user can be checked; the result lists any that could not). Returns up to 10 "
            "slots, at most 3 per day, earliest first. Use it to suggest times, find a time "
            "that suits several people, or check a time is free."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "start": {"type": "string", "description": f"Search from. {_ISO}"},
                "end": {"type": "string", "description": f"Search until. {_ISO}"},
                "duration_minutes": {
                    "type": "integer",
                    "description": "Slot length in minutes. Defaults to the user's preference.",
                },
                "attendees": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Email addresses of other people who must be free too.",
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
            "event, emailing invitations to attendees, only if they press 'Book it'. Call it "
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
    {
        "name": "update_preferences",
        "description": (
            "Change the user's scheduling preferences when they state one (\"I don't take "
            'meetings before 10", "leave 15 minutes between meetings", "remind me 5 '
            'minutes before events"). Pass only what changes. Applied immediately; it does '
            "not touch the calendar."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "work_start": {"type": "string", "description": "HH:MM, 24-hour."},
                "work_end": {"type": "string", "description": "HH:MM, 24-hour."},
                "work_days": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Working weekdays, Monday=0 ... Sunday=6.",
                },
                "buffer_minutes": {
                    "type": "integer",
                    "description": "Free minutes to keep before and after meetings (0-120).",
                },
                "default_duration_minutes": {"type": "integer"},
                "event_reminders": {
                    "type": "boolean",
                    "description": "Turn in-app reminders before events on or off.",
                },
                "reminder_minutes": {
                    "type": "integer",
                    "description": "How many minutes before an event to remind (0-1440).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "set_reminder",
        "description": (
            'Set an in-app reminder for the user at a given time ("remind me to send the '
            'deck at 4"). Applied immediately. Event reminders are automatic, so use this '
            "only for reminders the user asks for."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "What to remind them of."},
                "remind_at": {"type": "string", "description": f"When. {_ISO}"},
            },
            "required": ["text", "remind_at"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_reminders",
        "description": "List the user's upcoming reminders, with their ids.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "cancel_reminder",
        "description": "Cancel one of the user's reminders. Get the id from list_reminders.",
        "input_schema": {
            "type": "object",
            "properties": {"reminder_id": {"type": "integer"}},
            "required": ["reminder_id"],
            "additionalProperties": False,
        },
    },
]

WRITE_TOOLS = {"create_event", "update_event", "delete_event"}
# Tools that change the app's own data (not the calendar), applied without a card.
STORE_TOOLS = {"update_preferences", "set_reminder", "list_reminders", "cancel_reminder"}


class AssistantStore(Protocol):
    """The app data the assistant can change directly: preferences and reminders."""

    async def save_preferences(self, prefs: PreferencesData) -> None: ...
    async def add_reminder(self, text: str, remind_at: datetime) -> int: ...
    async def list_reminders(self) -> list[dict[str, Any]]: ...
    async def cancel_reminder(self, reminder_id: int) -> bool: ...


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
    if not ev.organized_by_me and ev.organizer:
        # Someone else's invite: say so, or a title like "Meeting with Saiko"
        # reads as if Saiko booked it with themselves.
        out["organizer"] = ev.organizer
        out["you_are"] = "invited guest"
    me = (ev.my_email or "").lower()
    guests = [a for a in ev.attendees if a.lower() != me]
    if guests:
        out["attendees"] = guests
        replies = {g: ev.responses[g] for g in guests if g in ev.responses}
        if replies:
            out["guest_replies"] = replies
    if me and me in {k.lower() for k in ev.responses}:
        mine = next(v for k, v in ev.responses.items() if k.lower() == me)
        if not ev.organized_by_me:
            out["your_reply"] = mine
    if ev.location:
        out["location"] = ev.location
    return out


# Called with (tool name, validated input, preview, tool_use_id); returns the action id.
Proposer = Callable[[str, dict[str, Any], dict[str, Any], str], Awaitable[int]]


class CalendarTools:
    def __init__(
        self,
        calendar: GoogleCalendarClient,
        tz: str,
        proposer: Proposer | None = None,
        prefs: PreferencesData | None = None,
        store: AssistantStore | None = None,
        own_email: str | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.calendar = calendar
        self.tz = tz
        # With a proposer, write tools only propose; without one they act immediately
        # (used when the user confirms a proposal).
        self.proposer = proposer
        self.prefs = prefs or PreferencesData()
        self.store = store
        self.own_email = (own_email or "").lower()
        self.clock = clock  # evals pin "now" to a fixed date

    async def run(self, name: str, raw_input: dict[str, Any], tool_use_id: str = "") -> str:
        """Run one tool; return its JSON result. Raises ToolError for model-visible errors."""
        if name not in {t["name"] for t in TOOL_DEFINITIONS}:
            raise ToolError(f"Unknown tool: {name}")
        if name in STORE_TOOLS and self.store is None:
            raise ToolError(f"{name} is not available here")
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

    async def _availability(
        self, emails: list[str], start: datetime, end: datetime
    ) -> dict[str, str]:
        """free / busy / unknown for each guest at that time (unknown: not shared)."""
        guests = [e for e in dict.fromkeys(emails) if e.lower() != self.own_email]
        if not guests:
            return {}
        try:
            fb = await self.calendar.free_busy(start, end, guests)
        except CalendarError:
            return {e: "unknown" for e in guests}
        busy = {k.lower(): v for k, v in fb.busy.items()}
        out = {}
        for e in guests:
            blocks = busy.get(e.lower())
            if blocks is None:
                out[e] = "unknown"
            else:
                out[e] = "busy" if any(b.start < end and b.end > start for b in blocks) else "free"
        return out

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
                "availability": await self._availability(
                    [str(a) for a in args.attendees], start, end
                ),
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
            conflicts: list[dict[str, Any]] = []
            availability: dict[str, str] = {}
            if start and end and (moved or args.attendees is not None):
                guests = [str(a) for a in args.attendees or []] or current.attendees
                availability = await self._availability(guests, start, end)
            if moved and start and end:
                conflicts = await self._conflicts(start, end, skip_id=args.event_id)
            preview = {
                "kind": "update",
                "event_id": args.event_id,
                "current": cur,
                "changes": changes,
                "conflicts": conflicts,
                "availability": availability,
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
        duration = args.duration_minutes or self.prefs.default_duration_minutes
        guests = [str(a) for a in dict.fromkeys(args.attendees) if a.lower() != self.own_email]
        fb = await self.calendar.free_busy(start, end, ["primary", *guests])
        if "primary" in fb.errors:
            raise ToolError(f"Couldn't read your calendar ({fb.errors['primary']})")
        busy = [b for blocks in fb.busy.values() for b in blocks]
        checked = {k.lower() for k in fb.busy}
        slots = free_slots(
            busy,
            start,
            end,
            timedelta(minutes=duration),
            self.tz,
            day_start=self.prefs.work_start,
            day_end=self.prefs.work_end,
            work_days=self.prefs.work_days,
            buffer=timedelta(minutes=self.prefs.buffer_minutes),
        )
        out: dict[str, Any] = {
            "time_zone": self.tz,
            "duration_minutes": duration,
            "slots": [{"start": s.start.isoformat(), "end": s.end.isoformat()} for s in slots],
        }
        if guests:
            out["attendees_checked"] = [g for g in guests if g.lower() in checked]
            hidden = [g for g in guests if g.lower() not in checked]
            if hidden:
                out["attendees_not_visible"] = hidden
                out["note"] = (
                    "These people's calendars aren't shared with the user, so the slots "
                    "don't account for them."
                )
        return out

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

    # ---- preferences and reminders (app data, applied directly) ------------------------

    async def _update_preferences(self, raw: dict) -> dict:
        args = UpdatePreferencesInput.model_validate(raw)
        changes = args.model_dump(exclude_none=True)
        if not changes:
            raise ToolError("Nothing to change: pass at least one preference")
        merged = self.prefs.model_dump()
        reminders_on = changes.pop("event_reminders", None)
        merged.update(changes)
        if reminders_on is False:
            merged["reminder_minutes"] = None
        elif reminders_on and merged["reminder_minutes"] is None:
            merged["reminder_minutes"] = 10
        prefs = PreferencesData.model_validate(merged)
        assert self.store is not None
        await self.store.save_preferences(prefs)
        self.prefs = prefs
        return {"saved": True, "preferences": prefs.describe()}

    async def _set_reminder(self, raw: dict) -> dict:
        args = SetReminderInput.model_validate(raw)
        at = _local(args.remind_at, self.tz)
        if at <= self.clock():
            raise ToolError("That time has already passed")
        assert self.store is not None
        reminder_id = await self.store.add_reminder(args.text, at)
        return {
            "reminder_id": reminder_id,
            "text": args.text,
            "remind_at": at.astimezone(ZoneInfo(self.tz)).isoformat(),
        }

    async def _list_reminders(self, raw: dict) -> dict:
        assert self.store is not None
        return {"time_zone": self.tz, "reminders": await self.store.list_reminders()}

    async def _cancel_reminder(self, raw: dict) -> dict:
        args = CancelReminderInput.model_validate(raw)
        assert self.store is not None
        if not await self.store.cancel_reminder(args.reminder_id):
            raise ToolError(f"No upcoming reminder with id {args.reminder_id}")
        return {"cancelled": args.reminder_id}
