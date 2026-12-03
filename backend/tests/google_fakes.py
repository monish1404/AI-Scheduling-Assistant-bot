"""Helpers that fake Google's OAuth and Calendar endpoints with respx."""

from urllib.parse import parse_qs, urlparse

import httpx
import respx

from app.services.google_calendar import API
from app.services.google_oauth import TOKEN_URL, USERINFO_URL

PROFILE = {
    "sub": "google-123",
    "email": "ada@example.com",
    "name": "Ada Lovelace",
    "picture": "https://example.com/ada.png",
}


def mock_google(mock: respx.MockRouter, expires_in: int = 3600) -> None:
    mock.post(TOKEN_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "access-1",
                "refresh_token": "refresh-1",
                "expires_in": expires_in,
                "scope": "openid email",
            },
        )
    )
    mock.get(USERINFO_URL).mock(return_value=httpx.Response(200, json=PROFILE))
    mock.get(f"{API}/users/me/settings/timezone").mock(
        return_value=httpx.Response(200, json={"value": "America/New_York"})
    )


async def sign_in(client: httpx.AsyncClient) -> None:
    """Run the login + callback round trip as a browser would."""
    login = await client.get("/api/auth/google/login")
    assert login.status_code == 307
    state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]
    cb = await client.get("/api/auth/google/callback", params={"code": "abc", "state": state})
    assert cb.status_code == 307, cb.text
