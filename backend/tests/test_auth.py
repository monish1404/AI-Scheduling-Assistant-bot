from urllib.parse import parse_qs, urlparse

import httpx
import respx
from sqlalchemy import select

from app.db import SessionLocal
from app.models import OAuthToken
from app.services.google_calendar import API
from tests.google_fakes import mock_google, sign_in


async def test_login_redirects_to_google_with_offline_access(client):
    resp = await client.get("/api/auth/google/login")
    assert resp.status_code == 307
    url = urlparse(resp.headers["location"])
    assert url.netloc == "accounts.google.com"
    q = parse_qs(url.query)
    assert q["client_id"] == ["test-client-id"]
    assert q["redirect_uri"] == ["http://testserver/api/auth/google/callback"]
    assert q["access_type"] == ["offline"]
    assert "https://www.googleapis.com/auth/calendar.events" in q["scope"][0]


async def test_callback_rejects_bad_state(client):
    await client.get("/api/auth/google/login")
    resp = await client.get("/api/auth/google/callback", params={"code": "x", "state": "forged"})
    assert resp.status_code == 400


async def test_me_requires_sign_in(client):
    assert (await client.get("/api/auth/me")).status_code == 401


@respx.mock
async def test_full_sign_in_creates_user_and_encrypts_tokens(client):
    mock_google(respx.mock)
    await sign_in(client)

    me = (await client.get("/api/auth/me")).json()
    assert me["email"] == "ada@example.com"
    assert me["timezone"] == "America/New_York"
    assert me["calendar_connected"] is True

    async with SessionLocal() as s:
        token = await s.scalar(select(OAuthToken))
    assert token.access_token_enc != "access-1"  # stored encrypted
    assert token.refresh_token_enc and "refresh-1" not in token.refresh_token_enc


@respx.mock
async def test_time_zone_falls_back_to_calendar_when_settings_are_denied(client):
    # Google's consent screen lets people untick calendar.readonly, which the
    # settings endpoint needs. The primary calendar still reports its zone.
    mock_google(respx.mock)
    respx.mock.get(f"{API}/users/me/settings/timezone").mock(
        return_value=httpx.Response(403, json={"error": {"code": 403}})
    )
    respx.mock.get(f"{API}/calendars/primary/events").mock(
        return_value=httpx.Response(200, json={"timeZone": "Asia/Kolkata", "items": []})
    )
    await sign_in(client)
    assert (await client.get("/api/auth/me")).json()["timezone"] == "Asia/Kolkata"


@respx.mock
async def test_signing_in_twice_reuses_user(client):
    mock_google(respx.mock)
    await sign_in(client)
    first = (await client.get("/api/auth/me")).json()["id"]
    await sign_in(client)
    assert (await client.get("/api/auth/me")).json()["id"] == first


@respx.mock
async def test_logout_clears_session(client):
    mock_google(respx.mock)
    await sign_in(client)
    assert (await client.post("/api/auth/logout")).status_code == 204
    assert (await client.get("/api/auth/me")).status_code == 401
