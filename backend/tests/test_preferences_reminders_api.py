import json
from datetime import UTC, datetime, timedelta

import httpx
import respx

from app.config import get_settings
from app.db import SessionLocal
from app.deps import get_anthropic
from app.main import app
from app.security import get_cipher
from app.services.google_calendar import API
from app.services.reminders import run_sync_once
from tests.fake_claude import FakeClaude, text, tool_use
from tests.google_fakes import mock_google, sign_in


async def test_preferences_require_sign_in(client):
    assert (await client.get("/api/preferences")).status_code == 401


@respx.mock
async def test_preferences_default_then_save(client):
    mock_google(respx.mock)
    await sign_in(client)

    prefs = (await client.get("/api/preferences")).json()
    assert prefs == {
        "work_start": "09:00:00",
        "work_end": "18:00:00",
        "work_days": [0, 1, 2, 3, 4],
        "buffer_minutes": 0,
        "default_duration_minutes": 30,
        "reminder_minutes": 10,
    }

    new = {**prefs, "work_start": "10:00", "work_days": [4, 0, 2], "reminder_minutes": None}
    saved = await client.put("/api/preferences", json=new)
    assert saved.status_code == 200
    again = (await client.get("/api/preferences")).json()
    assert again["work_start"] == "10:00:00"
    assert again["work_days"] == [0, 2, 4]
    assert again["reminder_minutes"] is None

    bad = await client.put("/api/preferences", json={**prefs, "work_end": "08:00"})
    assert bad.status_code == 422


def gcal_event(id_: str, summary: str, start: datetime, minutes: int = 30) -> dict:
    return {
        "id": id_,
        "summary": summary,
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": (start + timedelta(minutes=minutes)).isoformat()},
    }


async def sync(now: datetime) -> int:
    async with httpx.AsyncClient() as http:
        return await run_sync_once(SessionLocal, http, get_settings(), get_cipher(), now)


@respx.mock
async def test_background_sync_creates_moves_and_dismisses_event_reminders(client):
    mock_google(respx.mock)
    await sign_in(client)
    now = datetime.now(UTC).replace(microsecond=0)
    soon = now + timedelta(minutes=5)  # inside the 10 min lead: due right away
    later = now + timedelta(minutes=25)  # reminder at now + 15 min
    events = respx.get(f"{API}/calendars/primary/events")
    events.mock(
        return_value=httpx.Response(
            200,
            json={
                "items": [
                    gcal_event("a", "Standup", soon),
                    gcal_event("b", "1:1 with Sam", later),
                    {"id": "h", "summary": "Holiday", "start": {"date": "2026-12-25"}},
                ]
            },
        )
    )

    assert await sync(now) == 2
    assert await sync(now) == 0  # no duplicates on the next pass

    listed = (await client.get("/api/reminders")).json()
    assert [(r["text"], r["kind"], r["due"]) for r in listed] == [
        ("Standup", "event", True),
        ("1:1 with Sam", "event", False),
    ]

    # Standup is dismissed; 1:1 moves 10 minutes later.
    assert (await client.post(f"/api/reminders/{listed[0]['id']}/dismiss")).status_code == 204
    moved = later + timedelta(minutes=10)
    events.mock(
        return_value=httpx.Response(
            200,
            json={"items": [gcal_event("a", "Standup", soon), gcal_event("b", "1:1", moved)]},
        )
    )
    assert await sync(now) == 1  # the moved one only; dismissed Standup stays dismissed
    listed = (await client.get("/api/reminders")).json()
    assert len(listed) == 1
    assert datetime.fromisoformat(listed[0]["event_start"]) == moved

    other = await client.post("/api/reminders/99999/dismiss")
    assert other.status_code == 404


@respx.mock
async def test_sync_skips_users_with_reminders_off_and_survives_google_errors(client):
    mock_google(respx.mock)
    await sign_in(client)
    respx.get(f"{API}/calendars/primary/events").mock(return_value=httpx.Response(500))
    assert await sync(datetime.now(UTC)) == 0  # logged and skipped

    prefs = (await client.get("/api/preferences")).json()
    await client.put("/api/preferences", json={**prefs, "reminder_minutes": None})
    assert await sync(datetime.now(UTC)) == 0


@respx.mock
async def test_free_busy_reads_several_calendars(client):
    mock_google(respx.mock)
    await sign_in(client)
    route = respx.post(f"{API}/freeBusy").mock(
        return_value=httpx.Response(
            200,
            json={
                "calendars": {
                    "primary": {"busy": []},
                    "bob@example.com": {
                        "busy": [{"start": "2026-12-08T14:00:00Z", "end": "2026-12-08T15:00:00Z"}]
                    },
                    "carol@gmail.com": {"errors": [{"domain": "global", "reason": "notFound"}]},
                }
            },
        )
    )
    fake = FakeClaude(
        (
            "tool_use",
            [
                tool_use(
                    "t1",
                    "find_free_slots",
                    {
                        "start": "2026-12-08T09:00:00",
                        "end": "2026-12-08T11:00:00",
                        "attendees": ["bob@example.com", "carol@gmail.com"],
                    },
                )
            ],
        ),
        ("end_turn", [text("9:00 or 10:00?")]),
    )
    app.dependency_overrides[get_anthropic] = lambda: fake
    try:
        r = await client.post("/api/chat", json={"message": "time with bob and carol tue am"})
        assert r.status_code == 200, r.text
    finally:
        app.dependency_overrides.pop(get_anthropic, None)

    sent = json.loads(route.calls[0].request.content)
    assert [i["id"] for i in sent["items"]] == ["primary", "bob@example.com", "carol@gmail.com"]
    result = json.loads(fake.calls[1]["messages"][-1]["content"][0]["content"])
    # Bob is busy 9-10 AM New York time, so the first shared slot is 10:00.
    assert result["slots"][0]["start"] == "2026-12-08T10:00:00-05:00"
    assert result["attendees_not_visible"] == ["carol@gmail.com"]
    # Every turn's context line now carries the preferences.
    assert (
        "Preferences: working hours Mon-Fri 09:00-18:00"
        in (fake.calls[0]["messages"][0]["content"][0]["text"])
    )


@respx.mock
async def test_chat_can_set_a_reminder_and_change_preferences(client):
    mock_google(respx.mock)
    await sign_in(client)
    at = (datetime.now(UTC) + timedelta(days=2)).astimezone().replace(tzinfo=None)
    fake = FakeClaude(
        (
            "tool_use",
            [
                tool_use("t1", "set_reminder", {"text": "Send deck", "remind_at": at.isoformat()}),
                tool_use("t2", "update_preferences", {"buffer_minutes": 15}),
            ],
        ),
        ("end_turn", [text("Done.")]),
    )
    app.dependency_overrides[get_anthropic] = lambda: fake
    try:
        r = await client.post("/api/chat", json={"message": "remind me; and 15 min gaps"})
        assert r.status_code == 200, r.text
        assert r.json()["calendar_changed"] is False
    finally:
        app.dependency_overrides.pop(get_anthropic, None)

    reminders = (await client.get("/api/reminders")).json()
    assert [(x["text"], x["kind"]) for x in reminders] == [("Send deck", "note")]
    assert (await client.get("/api/preferences")).json()["buffer_minutes"] == 15
