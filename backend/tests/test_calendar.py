import json
from datetime import UTC, datetime, timedelta

import httpx
import respx
from sqlalchemy import select

from app.db import SessionLocal
from app.models import OAuthToken
from app.services.google_calendar import API
from app.services.google_oauth import TOKEN_URL
from tests.google_fakes import mock_google, sign_in

EVENTS = {
    "items": [
        {
            "id": "e1",
            "summary": "Standup",
            "start": {"dateTime": "2026-12-07T09:00:00-05:00"},
            "end": {"dateTime": "2026-12-07T09:15:00-05:00"},
            "attendees": [{"email": "bo@example.com"}],
        },
        {
            "id": "e2",
            "summary": "Holiday",
            "start": {"date": "2026-12-25"},
            "end": {"date": "2026-12-26"},
        },
    ]
}


async def test_events_require_sign_in(client):
    assert (await client.get("/api/calendar/events")).status_code == 401


@respx.mock
async def test_list_events(client):
    mock_google(respx.mock)
    route = respx.get(f"{API}/calendars/primary/events").mock(
        return_value=httpx.Response(200, json=EVENTS)
    )
    await sign_in(client)

    resp = await client.get("/api/calendar/events")
    assert resp.status_code == 200
    events = resp.json()
    assert [e["summary"] for e in events] == ["Standup", "Holiday"]
    assert events[0]["attendees"] == ["bo@example.com"]
    assert events[1]["all_day"] is True
    sent = route.calls.last.request
    assert sent.headers["authorization"] == "Bearer access-1"
    assert sent.url.params["singleEvents"] == "true"


@respx.mock
async def test_expired_token_is_refreshed_and_saved(client):
    mock_google(respx.mock)
    await sign_in(client)
    async with SessionLocal() as s:
        token = await s.scalar(select(OAuthToken))
        token.expires_at = datetime.now(UTC) - timedelta(minutes=5)
        await s.commit()

    refresh = respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(200, json={"access_token": "access-2", "expires_in": 3600})
    )
    events = respx.get(f"{API}/calendars/primary/events").mock(
        return_value=httpx.Response(200, json={"items": []})
    )
    assert (await client.get("/api/calendar/events")).status_code == 200
    assert b"grant_type=refresh_token" in refresh.calls.last.request.content
    assert events.calls.last.request.headers["authorization"] == "Bearer access-2"

    async with SessionLocal() as s:
        token = await s.scalar(select(OAuthToken))
    assert token.refresh_token_enc  # kept even though Google omitted it on refresh


@respx.mock
async def test_create_event_uses_user_timezone(client):
    mock_google(respx.mock)
    route = respx.post(f"{API}/calendars/primary/events").mock(
        return_value=httpx.Response(200, json=EVENTS["items"][0])
    )
    await sign_in(client)

    resp = await client.post(
        "/api/calendar/events",
        json={
            "summary": "Standup",
            "start": "2026-12-07T09:00:00",
            "end": "2026-12-07T09:15:00",
            "attendees": ["bo@example.com"],
        },
    )
    assert resp.status_code == 201
    body = json.loads(route.calls.last.request.content)
    assert body["start"] == {"dateTime": "2026-12-07T09:00:00", "timeZone": "America/New_York"}
    assert body["attendees"] == [{"email": "bo@example.com"}]
    assert route.calls.last.request.url.params["sendUpdates"] == "all"


@respx.mock
async def test_create_event_rejects_end_before_start(client):
    mock_google(respx.mock)
    await sign_in(client)
    resp = await client.post(
        "/api/calendar/events",
        json={"summary": "x", "start": "2026-12-07T10:00:00", "end": "2026-12-07T09:00:00"},
    )
    assert resp.status_code == 422


@respx.mock
async def test_google_401_maps_to_401(client):
    mock_google(respx.mock)
    respx.get(f"{API}/calendars/primary/events").mock(return_value=httpx.Response(401))
    await sign_in(client)
    assert (await client.get("/api/calendar/events")).status_code == 401
