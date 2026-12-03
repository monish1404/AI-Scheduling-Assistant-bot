from collections.abc import AsyncIterator
from typing import Annotated

import httpx
from fastapi import Depends, HTTPException, Request

from app.config import Settings, get_settings
from app.db import SessionDep
from app.models import User
from app.security import TokenCipher, get_cipher
from app.services.google_calendar import GoogleCalendarClient


async def get_http_client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(timeout=15) as client:
        yield client


SettingsDep = Annotated[Settings, Depends(get_settings)]
HttpDep = Annotated[httpx.AsyncClient, Depends(get_http_client)]
CipherDep = Annotated[TokenCipher, Depends(get_cipher)]


async def get_current_user(request: Request, session: SessionDep) -> User:
    user_id = request.session.get("user_id")
    user = await session.get(User, user_id) if user_id else None
    if user is None:
        raise HTTPException(status_code=401, detail="Not signed in")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def get_calendar(
    http: HttpDep, settings: SettingsDep, cipher: CipherDep, session: SessionDep, user: CurrentUser
) -> GoogleCalendarClient:
    return GoogleCalendarClient(http, settings, cipher, session, user)


CalendarDep = Annotated[GoogleCalendarClient, Depends(get_calendar)]


_anthropic_client = None


def get_anthropic(settings: SettingsDep):
    """One shared AsyncAnthropic client per process (it pools connections)."""
    global _anthropic_client
    if _anthropic_client is None:
        from app.agent.agent import make_client

        _anthropic_client = make_client(settings.anthropic_api_key)
    return _anthropic_client
