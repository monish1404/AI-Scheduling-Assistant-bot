import json
from datetime import UTC, datetime

import httpx
import respx

from app.agent.agent import FALLBACK_BETA, THINKING_BINDING_BETA, SchedulingAgent
from app.agent.tools import CalendarTools
from app.services.google_calendar import API
from tests.fake_claude import FakeClaude, text, tool_use

NOW = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)  # Mon 10:00 AM in New York


class StubCalendar:
    """Records calls; mimics GoogleCalendarClient's async methods."""

    def __init__(self):
        self.created = []

    async def free_busy(self, start, end, calendars):
        from app.services.google_calendar import FreeBusy

        return FreeBusy(busy={c: [] for c in calendars})

    async def list_events(self, start, end):
        return []

    async def create_event(self, event):
        from app.services.google_calendar import CalendarEvent, EventTime

        self.created.append(event)
        return CalendarEvent(
            id="new1",
            summary=event.summary,
            start=EventTime(date_time=event.start),
            end=EventTime(date_time=event.end),
            html_link="https://calendar.google.com/x",
        )


def agent(fake, cal=None):
    return SchedulingAgent(fake, CalendarTools(cal or StubCalendar(), "America/New_York"), "m")


async def test_plain_reply_and_request_shape():
    fake = FakeClaude(("end_turn", [text("Who should I invite?")]))
    result = await agent(fake).respond([], "Book a meeting tomorrow", NOW)

    assert result.reply == "Who should I invite?"
    assert result.tool_calls == [] and not result.calendar_changed
    call = fake.calls[0]
    assert call["betas"] == [FALLBACK_BETA, THINKING_BINDING_BETA]
    assert call["fallbacks"] == "default"
    # Saved chats outlive prompt changes: stale thinking is dropped, not a 400.
    assert call["thinking"]["block_binding"] == {"prefix_mismatch_behavior": "drop_block"}
    assert {t["name"] for t in call["tools"]} >= {"list_events", "create_event"}
    first = call["messages"][0]["content"]
    assert first[0]["text"].startswith("[Context: it is Monday 2026-12-07 10:00")
    assert first[1]["text"] == "Book a meeting tomorrow"
    # Persisted turns: the user message plus the assistant reply.
    assert [m["role"] for m in result.new_messages] == ["user", "assistant"]


async def test_tool_loop_creates_event_in_user_timezone():
    cal = StubCalendar()
    fake = FakeClaude(
        (
            "tool_use",
            [
                text("Booking it."),
                tool_use(
                    "t1",
                    "create_event",
                    {
                        "summary": "Sync with Priya",
                        "start": "2026-12-08T15:00:00",
                        "end": "2026-12-08T15:30:00",
                        "attendees": ["priya@example.com"],
                    },
                ),
            ],
        ),
        ("end_turn", [text("Done: Tue Dec 8, 3:00-3:30 PM.")]),
    )
    result = await agent(fake, cal).respond([], "yes, book it", NOW)

    assert result.reply == "Done: Tue Dec 8, 3:00-3:30 PM."
    assert result.calendar_changed
    ev = cal.created[0]
    assert ev.start == datetime(2026, 12, 8, 15, 0) and ev.time_zone == "America/New_York"
    assert ev.attendees == ["priya@example.com"]

    # The second call carried the tool result back, paired with the tool_use id.
    sent = fake.calls[1]["messages"]
    assert sent[1]["role"] == "assistant"
    tool_result = sent[2]["content"][0]
    assert tool_result["type"] == "tool_result" and tool_result["tool_use_id"] == "t1"
    assert json.loads(tool_result["content"])["created"]["event_id"] == "new1"
    assert [m["role"] for m in result.new_messages] == ["user", "assistant", "user", "assistant"]


async def test_offset_times_are_converted_to_local_wall_clock():
    cal = StubCalendar()
    fake = FakeClaude(
        (
            "tool_use",
            [
                tool_use(
                    "t1",
                    "create_event",
                    {
                        "summary": "x",
                        "start": "2026-12-08T20:00:00Z",
                        "end": "2026-12-08T20:30:00Z",
                    },
                )
            ],
        ),
        ("end_turn", [text("ok")]),
    )
    await agent(fake, cal).respond([], "go", NOW)
    assert cal.created[0].start == datetime(2026, 12, 8, 15, 0)  # 20:00 UTC = 3 PM New York


async def test_invalid_tool_input_is_returned_as_error_and_model_recovers():
    fake = FakeClaude(
        (
            "tool_use",
            [
                tool_use(
                    "t1",
                    "create_event",
                    {"summary": "x", "start": "2026-12-08T15:00:00", "end": "2026-12-08T14:00:00"},
                )
            ],
        ),
        ("end_turn", [text("That end time is before the start. What time should it end?")]),
    )
    result = await agent(fake).respond([], "book it", NOW)
    err = fake.calls[1]["messages"][2]["content"][0]
    assert err["is_error"] is True and "end must be after start" in err["content"]
    assert not result.calendar_changed
    assert result.reply.startswith("That end time")


async def test_unknown_tool_is_an_error_not_a_crash():
    fake = FakeClaude(
        ("tool_use", [tool_use("t1", "send_email", {})]),
        ("end_turn", [text("I can't send email.")]),
    )
    await agent(fake).respond([], "email bob", NOW)
    assert fake.calls[1]["messages"][2]["content"][0]["is_error"] is True


async def test_parallel_tool_calls_return_in_one_message():
    fake = FakeClaude(
        (
            "tool_use",
            [
                tool_use(
                    "a",
                    "list_events",
                    {"start": "2026-12-08T00:00:00", "end": "2026-12-09T00:00:00"},
                ),
                tool_use(
                    "b",
                    "find_free_slots",
                    {"start": "2026-12-08T09:00:00", "end": "2026-12-08T18:00:00"},
                ),
            ],
        ),
        ("end_turn", [text("You're free all day.")]),
    )
    await agent(fake).respond([], "am I free tomorrow?", NOW)
    results = fake.calls[1]["messages"][2]["content"]
    assert [r["tool_use_id"] for r in results] == ["a", "b"]
    slots = json.loads(results[1]["content"])["slots"]
    assert slots[0]["start"] == "2026-12-08T09:00:00-05:00"


async def test_history_is_replayed_unchanged():
    history = [
        {"role": "user", "content": [text("[Context: ...]"), text("hi")]},
        {
            "role": "assistant",
            "content": [{"type": "thinking", "thinking": "", "signature": "s"}, text("Hello!")],
        },
    ]
    fake = FakeClaude(("end_turn", [text("Sure.")]))
    await agent(fake).respond(history, "next", NOW)
    assert fake.calls[0]["messages"][:2] == history


async def test_refusal_gives_friendly_reply():
    fake = FakeClaude(("refusal", []))
    result = await agent(fake).respond([], "something off-topic", NOW)
    assert "calendar" in result.reply


async def test_step_limit_stops_runaway_loops():
    loop = (
        "tool_use",
        [
            tool_use(
                "t", "list_events", {"start": "2026-12-08T00:00:00", "end": "2026-12-09T00:00:00"}
            )
        ],
    )
    fake = FakeClaude(*[loop] * 3)
    a = SchedulingAgent(fake, CalendarTools(StubCalendar(), "America/New_York"), "m", max_steps=3)
    result = await a.respond([], "loop", NOW)
    assert "stuck" in result.reply and len(fake.calls) == 3


@respx.mock
async def test_free_slots_tool_uses_google_freebusy():
    from types import SimpleNamespace

    from app.services.google_calendar import GoogleCalendarClient

    respx.post(f"{API}/freeBusy").mock(
        return_value=httpx.Response(
            200,
            json={
                "calendars": {
                    "primary": {
                        "busy": [{"start": "2026-12-08T14:00:00Z", "end": "2026-12-08T16:00:00Z"}]
                    }
                }
            },
        )
    )
    client = GoogleCalendarClient(
        httpx.AsyncClient(), None, None, None, SimpleNamespace(token=None)
    )

    async def token():
        return "tok"

    client._access_token = token
    out = json.loads(
        await CalendarTools(client, "America/New_York").run(
            "find_free_slots",
            {"start": "2026-12-08T09:00:00", "end": "2026-12-08T18:00:00", "duration_minutes": 60},
        )
    )
    # 9-11 AM New York is busy (14:00-16:00 UTC).
    assert out["slots"][0]["start"] == "2026-12-08T11:00:00-05:00"
