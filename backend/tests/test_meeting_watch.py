"""The background meeting watch: declines, missing replies, moves and cancellations."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import respx

from app.config import get_settings
from app.db import SessionLocal
from app.security import get_cipher
from app.services.google_calendar import API
from app.services.reminders import run_sync_once
from tests.google_fakes import mock_google, sign_in

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 14, 10, 0, tzinfo=NY)  # a Monday morning
ME = "ada@example.com"


def meeting(id_, start, *, guests=None, organizer=ME, summary="Planning", status=None):
    """A Google event; guests maps email -> responseStatus."""
    attendees = [{"email": ME, "self": True, "responseStatus": "accepted"}]
    attendees += [{"email": g, "responseStatus": r} for g, r in (guests or {}).items()]
    raw = {
        "id": id_,
        "summary": summary,
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": (start + timedelta(minutes=30)).isoformat()},
        "organizer": {"email": organizer, **({"self": True} if organizer == ME else {})},
        "attendees": attendees,
    }
    if status:
        raw["status"] = status
    return raw


async def run(now=NOW):
    async with httpx.AsyncClient() as http:
        return await run_sync_once(SessionLocal, http, get_settings(), get_cipher(), now)


async def notices(client):
    return [r["text"] for r in (await client.get("/api/reminders")).json() if r["kind"] == "notice"]


def setup(items):
    events = respx.get(f"{API}/calendars/primary/events")
    events.mock(return_value=httpx.Response(200, json={"items": items}))
    respx.post(f"{API}/freeBusy").mock(
        return_value=httpx.Response(
            200,
            json={
                "calendars": {
                    "primary": {"busy": []},
                    "sam@example.com": {
                        # Sam is busy all of Tuesday morning.
                        "busy": [
                            {
                                "start": datetime(2026, 12, 15, 9, tzinfo=NY).isoformat(),
                                "end": datetime(2026, 12, 15, 12, tzinfo=NY).isoformat(),
                            }
                        ]
                    },
                }
            },
        )
    )
    return events


async def signed_in(client):
    mock_google(respx.mock)
    await sign_in(client)
    prefs = (await client.get("/api/preferences")).json()
    # Keep event reminders out of the way; this file is about notices.
    await client.put("/api/preferences", json={**prefs, "reminder_minutes": None})


@respx.mock
async def test_a_decline_is_reported_with_times_everyone_is_free(client):
    await signed_in(client)
    tue_3pm = datetime(2026, 12, 15, 15, tzinfo=NY)
    events = setup([meeting("m1", tue_3pm, guests={"sam@example.com": "needsAction"})])

    await run()  # first sight: recorded quietly
    assert await notices(client) == []

    events.mock(
        return_value=httpx.Response(
            200, json={"items": [meeting("m1", tue_3pm, guests={"sam@example.com": "declined"})]}
        )
    )
    await run()
    [text] = await notices(client)
    assert text.startswith('sam declined "Planning" (Tue Dec 15, 3:00 PM).')
    # Searched from a day before the meeting, inside working hours.
    assert "Times you're all free: Mon Dec 14, 3:00 PM; Mon Dec 14, 3:30 PM;" in text
    assert "Tue Dec 15, 9:" not in text  # Sam is busy then
    assert text.endswith("Ask me to move it.")

    await run()  # the same decline isn't reported twice
    assert len(await notices(client)) == 1


@respx.mock
async def test_suggested_times_are_at_least_an_hour_away(client):
    await signed_in(client)
    soon = NOW + timedelta(minutes=90)  # today 11:30 AM
    events = setup([meeting("m1", soon, guests={"sam@example.com": "needsAction"})])
    await run()
    events.mock(
        return_value=httpx.Response(
            200, json={"items": [meeting("m1", soon, guests={"sam@example.com": "declined"})]}
        )
    )
    await run()
    [text] = await notices(client)
    assert "Times you're all free: Mon Dec 14, 11:00 AM;" in text
    assert "10:00 AM;" not in text and "10:30 AM;" not in text


@respx.mock
async def test_missing_replies_get_one_nudge_a_day_ahead(client):
    await signed_in(client)
    tomorrow = NOW + timedelta(hours=20)
    setup(
        [
            meeting(
                "m1", tomorrow, guests={"sam@example.com": "needsAction", "kai@x.com": "accepted"}
            )
        ]
    )

    await run()  # recorded
    await run()
    await run()
    assert await notices(client) == ['sam hasn\'t replied to "Planning" (Tue Dec 15, 6:00 AM).']


@respx.mock
async def test_no_nudge_for_meetings_more_than_a_day_away(client):
    await signed_in(client)
    setup([meeting("m1", NOW + timedelta(days=3), guests={"sam@example.com": "needsAction"})])
    await run()
    await run()
    assert await notices(client) == []


@respx.mock
async def test_someone_else_moving_or_cancelling_an_invite_is_reported(client):
    await signed_in(client)
    wed = datetime(2026, 12, 16, 11, tzinfo=NY)
    invite = dict(guests={"bo@example.com": "accepted"}, organizer="bo@example.com")
    events = setup(
        [
            meeting("i1", wed, **invite),
            meeting("i2", wed + timedelta(hours=3), **invite, summary="Retro"),
        ]
    )
    await run()

    # Bo moves the first one an hour later and cancels the second.
    events.mock(
        return_value=httpx.Response(
            200, json={"items": [meeting("i1", wed + timedelta(hours=1), **invite)]}
        )
    )
    respx.get(f"{API}/calendars/primary/events/i2").mock(
        return_value=httpx.Response(
            200,
            json=meeting(
                "i2", wed + timedelta(hours=3), **invite, summary="Retro", status="cancelled"
            ),
        )
    )
    await run()
    assert sorted(await notices(client)) == [
        '"Retro" (Wed Dec 16, 2:00 PM) was cancelled.',
        'bo moved "Planning" from Wed Dec 16, 11:00 AM to Wed Dec 16, 12:00 PM.',
    ]


@respx.mock
async def test_own_moves_and_cancellations_are_not_reported(client):
    await signed_in(client)
    wed = datetime(2026, 12, 16, 11, tzinfo=NY)
    events = setup(
        [
            meeting("m1", wed, guests={"sam@example.com": "accepted"}),
            meeting("m2", wed, guests={"sam@example.com": "accepted"}),
        ]
    )
    await run()
    events.mock(
        return_value=httpx.Response(
            200,
            json={
                "items": [
                    meeting("m1", wed + timedelta(hours=2), guests={"sam@example.com": "accepted"})
                ]
            },
        )
    )
    respx.get(f"{API}/calendars/primary/events/m2").mock(return_value=httpx.Response(404))
    await run()
    assert await notices(client) == []


@respx.mock
async def test_meetings_without_guests_are_ignored_and_past_ones_forgotten(client):
    await signed_in(client)
    solo = {
        "id": "s",
        "summary": "Focus",
        "start": {"dateTime": NOW.isoformat()},
        "end": {"dateTime": (NOW + timedelta(hours=1)).isoformat()},
    }
    events = setup(
        [solo, meeting("m1", NOW + timedelta(hours=2), guests={"sam@example.com": "accepted"})]
    )
    await run()
    events.mock(return_value=httpx.Response(200, json={"items": []}))
    await run(NOW + timedelta(hours=3))  # m1 ended: dropped without asking Google
    assert await notices(client) == []
