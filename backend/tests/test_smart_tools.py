"""Smart scheduling tools: several calendars, preferences, reminders."""

import json
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.agent.agent import context_line
from app.agent.tools import CalendarTools, ToolError
from app.services.google_calendar import BusyBlock, CalendarError, FreeBusy
from app.services.preferences import PreferencesData

TZ = "America/New_York"


def busy(start: str, end: str) -> BusyBlock:
    return BusyBlock(start=datetime.fromisoformat(start), end=datetime.fromisoformat(end))


class Cal:
    def __init__(self, fb: FreeBusy | None = None, fail=False):
        self.fb = fb or FreeBusy()
        self.fail = fail
        self.asked: list[list[str]] = []

    async def free_busy(self, start, end, calendars):
        self.asked.append(calendars)
        if self.fail:
            raise CalendarError("boom")
        return FreeBusy(
            busy={c: self.fb.busy.get(c, []) for c in calendars if c not in self.fb.errors},
            errors={c: e for c, e in self.fb.errors.items() if c in calendars},
        )

    async def list_events(self, start, end):
        return []


class Store:
    def __init__(self):
        self.prefs = None
        self.reminders: list[tuple[str, datetime]] = []

    async def save_preferences(self, prefs):
        self.prefs = prefs

    async def add_reminder(self, text, remind_at):
        self.reminders.append((text, remind_at))
        return len(self.reminders)

    async def list_reminders(self):
        return [{"reminder_id": i + 1, "text": t} for i, (t, _) in enumerate(self.reminders)]

    async def cancel_reminder(self, reminder_id):
        return reminder_id <= len(self.reminders)


async def run(tools: CalendarTools, name: str, args: dict) -> dict:
    return json.loads(await tools.run(name, args))


async def test_find_slots_across_attendees_and_reports_hidden_calendars():
    cal = Cal(
        FreeBusy(
            busy={
                "primary": [busy("2026-12-08T10:00:00-05:00", "2026-12-08T11:00:00-05:00")],
                "bob@example.com": [busy("2026-12-08T11:00:00-05:00", "2026-12-08T12:30:00-05:00")],
            },
            errors={"carol@gmail.com": "notFound"},
        )
    )
    prefs = PreferencesData(work_start=time(10, 0), default_duration_minutes=60)
    tools = CalendarTools(cal, TZ, prefs=prefs, own_email="ada@example.com")

    out = await run(
        tools,
        "find_free_slots",
        {
            "start": "2026-12-08T00:00:00",
            "end": "2026-12-08T23:00:00",
            "attendees": ["bob@example.com", "carol@gmail.com", "ADA@example.com"],
        },
    )

    # The user's own address is not looked up as a guest.
    assert cal.asked == [["primary", "bob@example.com", "carol@gmail.com"]]
    assert out["duration_minutes"] == 60  # from preferences
    assert out["slots"][0]["start"] == "2026-12-08T12:30:00-05:00"
    assert out["attendees_checked"] == ["bob@example.com"]
    assert out["attendees_not_visible"] == ["carol@gmail.com"]
    assert "note" in out


async def test_find_slots_uses_buffer_and_work_days():
    cal = Cal(
        FreeBusy(busy={"primary": [busy("2026-12-12T10:00:00-05:00", "2026-12-12T11:00:00-05:00")]})
    )
    prefs = PreferencesData(work_days=[5], buffer_minutes=30)
    tools = CalendarTools(cal, TZ, prefs=prefs)
    out = await run(
        tools, "find_free_slots", {"start": "2026-12-11T00:00:00", "end": "2026-12-12T23:00:00"}
    )
    starts = [s["start"] for s in out["slots"]]
    assert starts == [
        "2026-12-12T09:00:00-05:00",
        "2026-12-12T11:30:00-05:00",
        "2026-12-12T12:00:00-05:00",
    ]


async def test_create_proposal_shows_guest_availability():
    cal = Cal(
        FreeBusy(
            busy={
                "bob@example.com": [busy("2026-12-08T15:00:00-05:00", "2026-12-08T16:00:00-05:00")]
            },
            errors={"carol@gmail.com": "notFound"},
        )
    )
    cal.fb.busy["dan@example.com"] = []

    async def proposer(tool, args, preview, tool_use_id):
        return 1

    tools = CalendarTools(cal, TZ, proposer=proposer, own_email="ada@example.com")
    out = await run(
        tools,
        "create_event",
        {
            "summary": "Plan",
            "start": "2026-12-08T15:30:00",
            "end": "2026-12-08T16:00:00",
            "attendees": [
                "bob@example.com",
                "carol@gmail.com",
                "dan@example.com",
                "ada@example.com",
            ],
        },
    )
    assert out["preview"]["availability"] == {
        "bob@example.com": "busy",
        "carol@gmail.com": "unknown",
        "dan@example.com": "free",
    }


async def test_availability_failure_does_not_block_the_proposal():
    async def proposer(*_):
        return 1

    tools = CalendarTools(Cal(fail=True), TZ, proposer=proposer)
    out = await run(
        tools,
        "create_event",
        {
            "summary": "Plan",
            "start": "2026-12-08T15:30:00",
            "end": "2026-12-08T16:00:00",
            "attendees": ["bob@example.com"],
        },
    )
    assert out["preview"]["availability"] == {"bob@example.com": "unknown"}


async def test_update_preferences_merges_and_saves():
    store = Store()
    tools = CalendarTools(Cal(), TZ, store=store)
    out = await run(
        tools,
        "update_preferences",
        {"work_start": "10:00", "buffer_minutes": 15, "event_reminders": False},
    )
    assert store.prefs.work_start == time(10, 0)
    assert store.prefs.work_end == time(18, 0)  # unchanged
    assert store.prefs.reminder_minutes is None
    assert tools.prefs is store.prefs  # later tools in the turn see the change
    assert "15 min buffer" in out["preferences"]
    assert "event reminders off" in out["preferences"]


async def test_update_preferences_rejects_bad_hours():
    tools = CalendarTools(Cal(), TZ, store=Store())
    with pytest.raises(ToolError, match="work_end must be after work_start"):
        await tools.run("update_preferences", {"work_start": "19:00"})
    with pytest.raises(ToolError, match="Nothing to change"):
        await tools.run("update_preferences", {})


async def test_set_reminder_in_the_future_only():
    store = Store()
    tools = CalendarTools(Cal(), TZ, store=store)
    soon = datetime.now(UTC).astimezone(ZoneInfo(TZ)) + timedelta(hours=1)
    out = await run(
        tools,
        "set_reminder",
        {"text": "Send the deck", "remind_at": soon.replace(tzinfo=None).isoformat()},
    )
    assert out["reminder_id"] == 1
    assert store.reminders[0][0] == "Send the deck"
    assert store.reminders[0][1].tzinfo is not None
    with pytest.raises(ToolError, match="already passed"):
        await tools.run("set_reminder", {"text": "x", "remind_at": "2020-01-01T09:00:00"})


async def test_reminder_tools_need_a_store():
    tools = CalendarTools(Cal(), TZ)
    with pytest.raises(ToolError, match="not available"):
        await tools.run("list_reminders", {})


async def test_cancel_unknown_reminder():
    tools = CalendarTools(Cal(), TZ, store=Store())
    with pytest.raises(ToolError, match="No upcoming reminder"):
        await tools.run("cancel_reminder", {"reminder_id": 9})


def test_context_line_carries_preferences():
    prefs = PreferencesData(work_start=time(10, 0), buffer_minutes=10)
    line = context_line(datetime(2026, 12, 7, 15, tzinfo=UTC), TZ, prefs)
    assert line.startswith("[Context: it is Monday 2026-12-07 10:00")
    assert "working hours Mon-Fri 10:00-18:00" in line
    assert "10 min buffer between meetings" in line
