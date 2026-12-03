"""Google OAuth 2.0 (authorization code flow) using plain HTTPS calls."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx

from app.config import Settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

SCOPES = [
    "openid",
    "email",
    "profile",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.readonly",
]


class OAuthError(Exception):
    pass


@dataclass
class TokenSet:
    access_token: str
    refresh_token: str | None
    expires_at: datetime
    scope: str


@dataclass
class GoogleProfile:
    sub: str
    email: str
    name: str | None
    picture: str | None


def build_auth_url(settings: Settings, state: str) -> str:
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "state": state,
        # offline + consent so Google returns a refresh token we can use later.
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    return f"{AUTH_URL}?{urlencode(params)}"


def _token_set(data: dict, previous_refresh: str | None = None) -> TokenSet:
    return TokenSet(
        access_token=data["access_token"],
        # Refresh responses usually omit refresh_token; keep the one we had.
        refresh_token=data.get("refresh_token") or previous_refresh,
        expires_at=datetime.now(UTC) + timedelta(seconds=int(data.get("expires_in", 3600))),
        scope=data.get("scope", ""),
    )


async def exchange_code(client: httpx.AsyncClient, settings: Settings, code: str) -> TokenSet:
    resp = await client.post(
        TOKEN_URL,
        data={
            "code": code,
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "redirect_uri": settings.google_redirect_uri,
            "grant_type": "authorization_code",
        },
    )
    if resp.status_code != 200:
        raise OAuthError(f"Token exchange failed ({resp.status_code})")
    return _token_set(resp.json())


async def refresh(client: httpx.AsyncClient, settings: Settings, refresh_token: str) -> TokenSet:
    resp = await client.post(
        TOKEN_URL,
        data={
            "refresh_token": refresh_token,
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "grant_type": "refresh_token",
        },
    )
    if resp.status_code != 200:
        raise OAuthError(f"Token refresh failed ({resp.status_code})")
    return _token_set(resp.json(), previous_refresh=refresh_token)


async def fetch_profile(client: httpx.AsyncClient, access_token: str) -> GoogleProfile:
    resp = await client.get(USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"})
    if resp.status_code != 200:
        raise OAuthError(f"Userinfo request failed ({resp.status_code})")
    data = resp.json()
    return GoogleProfile(
        sub=data["sub"], email=data["email"], name=data.get("name"), picture=data.get("picture")
    )
