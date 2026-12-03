"""Run the real scheduling agent against a fake calendar and record what it did.

Everything except Claude is simulated: a fixed "now", an in-memory calendar, and
recorders for proposals, preference changes and reminders. That makes each case
repeatable and safe (nothing touches a real calendar).
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.agent.agent import SchedulingAgent
from app.agent.tools import CalendarTools
from app.services.google_calendar import (
    BusyBlock,
    CalendarError,
    CalendarEvent,
    EventTime,
    FreeBusy,
)
from app.services.preferences import PreferencesData

TZ = "America/New_York"
ZONE = ZoneInfo(TZ)
# Monday 7 December 2026, 10:00 in New York. Cases are written relative to this.
NOW = datetime(2026, 12, 7, 10, 0, tzinfo=ZONE)


def local(iso: str) -> datetime:
    """'2026-12-08T15:00' -> aware datetime in the eval time zone."""
    return datetime.fromisoformat(iso).replace(tzinfo=ZONE)


def event(id_: str, summary: str, start: str, minutes: int = 30, attendees=()) -> CalendarEvent:
    s = local(start)
    return CalendarEvent(
        id=id_,
        summary=summary,
        start=EventTime(date_time=s),
        end=EventTime(date_time=s + timedelta(minutes=minutes)),
        attendees=list(attendees),
    )


class FakeCalendar:
    """In-memory stand-in for GoogleCalendarClient (read side only: writes are proposed)."""

    def __init__(self, events: list[CalendarEvent], others: dict[str, list[BusyBlock]]) -> None:
        self.events = events
        self.others = others  # other people's busy times; anyone missing is "not shared"

    async def list_events(self, start: datetime, end: datetime) -> list[CalendarEvent]:
        found = [e for e in self.events if e.start.date_time < end and e.end.date_time > start]
        return sorted(found, key=lambda e: e.start.date_time)

    async def get_event(self, event_id: str) -> CalendarEvent:
        for e in self.events:
            if e.id == event_id:
                return e
        raise CalendarError("Event not found", status_code=404)

    async def free_busy(self, start: datetime, end: datetime, calendars: list[str]) -> FreeBusy:
        result = FreeBusy()
        for cal in calendars:
            if cal == "primary":
                result.busy[cal] = [
                    BusyBlock(start=e.start.date_time, end=e.end.date_time)
                    for e in await self.list_events(start, end)
                ]
            elif cal in self.others:
                result.busy[cal] = [b for b in self.others[cal] if b.start < end and b.end > start]
            else:
                result.errors[cal] = "notFound"
        return result


@dataclass
class Proposal:
    tool: str
    input: dict[str, Any]
    preview: dict[str, Any]


@dataclass
class Transcript:
    """What the agent did over all turns of a case."""

    replies: list[str] = field(default_factory=list)
    tool_calls: list[tuple[str, dict[str, Any], bool]] = field(default_factory=list)
    proposals: list[Proposal] = field(default_factory=list)
    saved_prefs: PreferencesData | None = None
    reminders: list[tuple[str, datetime]] = field(default_factory=list)

    @property
    def reply(self) -> str:
        return self.replies[-1] if self.replies else ""

    def calls(self, name: str) -> list[dict[str, Any]]:
        return [args for n, args, _ in self.tool_calls if n == name]

    def proposed(self, tool: str) -> list[Proposal]:
        return [p for p in self.proposals if p.tool == tool]


class _Store:
    def __init__(self, t: Transcript) -> None:
        self.t = t

    async def save_preferences(self, prefs: PreferencesData) -> None:
        self.t.saved_prefs = prefs

    async def add_reminder(self, text: str, remind_at: datetime) -> int:
        self.t.reminders.append((text, remind_at))
        return len(self.t.reminders)

    async def list_reminders(self) -> list[dict[str, Any]]:
        return [
            {"reminder_id": i + 1, "text": text, "remind_at": at.isoformat()}
            for i, (text, at) in enumerate(self.t.reminders)
        ]

    async def cancel_reminder(self, reminder_id: int) -> bool:
        return 0 < reminder_id <= len(self.t.reminders)


async def run_case(
    client: Any,
    model: str,
    effort: str,
    turns: list[str],
    events: list[CalendarEvent] | None = None,
    others: dict[str, list[BusyBlock]] | None = None,
    prefs: PreferencesData | None = None,
) -> Transcript:
    t = Transcript()
    calendar = FakeCalendar(events or [], others or {})

    async def propose(tool: str, args: dict, preview: dict, tool_use_id: str) -> int:
        t.proposals.append(Proposal(tool, args, preview))
        return len(t.proposals)

    tools = CalendarTools(
        calendar,  # type: ignore[arg-type]
        TZ,
        proposer=propose,
        prefs=prefs,
        store=_Store(t),
        own_email="ada@example.com",
        clock=lambda: NOW,
    )
    agent = SchedulingAgent(client, tools, model=model, effort=effort, max_steps=8)
    history: list[dict[str, Any]] = []
    for i, text in enumerate(turns):
        result = await agent.respond(history, text, NOW + timedelta(minutes=i))
        history += result.new_messages
        t.replies.append(result.reply)
        t.tool_calls += [(c.name, c.input, c.ok) for c in result.tool_calls]
    return t
