"""Write tools propose; nothing reaches the calendar until the user confirms."""

import json
from datetime import UTC, datetime

from app.agent.agent import SchedulingAgent
from app.agent.tools import CalendarTools
from app.services.google_calendar import CalendarEvent, EventTime
from tests.fake_claude import FakeClaude, text, tool_use

NOW = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
TZ = "America/New_York"


def ev(id_, summary, start, end):
    return CalendarEvent(
        id=id_,
        summary=summary,
        start=EventTime(date_time=datetime.fromisoformat(start)),
        end=EventTime(date_time=datetime.fromisoformat(end)),
    )


class Cal:
    def __init__(self, events=()):
        self.events = list(events)
        self.writes = []

    async def list_events(self, start, end):
        return [e for e in self.events if e.start.date_time < end and e.end.date_time > start]

    async def get_event(self, event_id):
        return next(e for e in self.events if e.id == event_id)

    async def create_event(self, event):
        self.writes.append(("create", event))
        return ev("new", event.summary, "2026-12-08T15:00:00-05:00", "2026-12-08T15:30:00-05:00")


class Recorder:
    def __init__(self):
        self.proposals = []

    async def __call__(self, tool, args, preview, tool_use_id):
        self.proposals.append((tool, args, preview, tool_use_id))
        return len(self.proposals)


STANDUP = ev("s1", "Standup", "2026-12-08T15:10:00-05:00", "2026-12-08T15:20:00-05:00")


async def test_create_is_proposed_not_written_and_reports_conflicts():
    cal, rec = Cal([STANDUP]), Recorder()
    fake = FakeClaude(
        (
            "tool_use",
            [
                tool_use(
                    "t1",
                    "create_event",
                    {
                        "summary": "Sync",
                        "start": "2026-12-08T15:00:00",
                        "end": "2026-12-08T15:30:00",
                    },
                )
            ],
        ),
        ("end_turn", [text("Here's the draft; it overlaps your standup.")]),
    )
    agent = SchedulingAgent(fake, CalendarTools(cal, TZ, proposer=rec), "m")
    result = await agent.respond([], "book a sync tomorrow 3pm", NOW)

    assert cal.writes == []  # nothing written
    assert not result.calendar_changed
    tool, _, preview, tool_use_id = rec.proposals[0]
    assert (tool, tool_use_id) == ("create_event", "t1")
    assert preview["start"] == "2026-12-08T15:00:00-05:00"
    assert [c["summary"] for c in preview["conflicts"]] == ["Standup"]
    sent = json.loads(fake.calls[1]["messages"][2]["content"][0]["content"])
    assert sent["status"] == "awaiting_user_confirmation" and sent["action_id"] == 1


async def test_moving_an_event_keeps_its_length():
    cal, rec = Cal([STANDUP]), Recorder()
    tools = CalendarTools(cal, TZ, proposer=rec)
    await tools.run("update_event", {"event_id": "s1", "start": "2026-12-09T10:00:00"}, "t1")
    _, args, preview, _ = rec.proposals[0]
    assert args["end"] == "2026-12-09T10:10:00"  # 10-minute standup stays 10 minutes
    assert preview["changes"]["end"] == "2026-12-09T10:10:00-05:00"
    assert preview["current"]["summary"] == "Standup"


async def test_update_with_nothing_to_change_is_an_error():
    tools = CalendarTools(Cal([STANDUP]), TZ, proposer=Recorder())
    out = None
    try:
        out = await tools.run("update_event", {"event_id": "s1"}, "t1")
    except Exception as exc:  # noqa: BLE001
        out = str(exc)
    assert "Nothing to change" in out


async def test_delete_preview_names_the_event():
    rec = Recorder()
    await CalendarTools(Cal([STANDUP]), TZ, proposer=rec).run(
        "delete_event", {"event_id": "s1"}, "t9"
    )
    assert rec.proposals[0][2]["summary"] == "Standup"


async def test_execute_runs_the_write():
    cal = Cal()
    out = await CalendarTools(cal, TZ).execute(
        "create_event",
        {"summary": "Sync", "start": "2026-12-08T15:00:00", "end": "2026-12-08T15:30:00"},
    )
    assert out["created"]["event_id"] == "new" and cal.writes
