import secrets

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select

from app.api.slack import save_link
from app.db import SessionDep
from app.deps import CipherDep, CurrentUser, HttpDep, SettingsDep
from app.models import OAuthToken, User
from app.services import google_oauth
from app.services.google_calendar import CalendarError, GoogleCalendarClient
from app.slack.links import SlackIdentity

router = APIRouter(prefix="/auth", tags=["auth"])


class UserOut(BaseModel):
    id: int
    email: str
    name: str | None
    picture_url: str | None
    timezone: str
    calendar_connected: bool


def to_user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        name=user.name,
        picture_url=user.picture_url,
        timezone=user.timezone,
        calendar_connected=user.token is not None,
    )


@router.get("/google/login")
async def google_login(request: Request, settings: SettingsDep) -> RedirectResponse:
    if not settings.google_client_id or not settings.google_client_secret:
        raise HTTPException(503, "Google OAuth is not configured (GOOGLE_CLIENT_ID/SECRET)")
    state = secrets.token_urlsafe(24)
    request.session["oauth_state"] = state
    return RedirectResponse(google_oauth.build_auth_url(settings, state))


@router.get("/google/callback")
async def google_callback(
    request: Request,
    settings: SettingsDep,
    http: HttpDep,
    cipher: CipherDep,
    session: SessionDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    home = settings.public_url.rstrip("/")
    expected = request.session.pop("oauth_state", None)
    if error:
        return RedirectResponse(f"{home}/?auth_error={error}")
    if not code or not state or not expected or not secrets.compare_digest(state, expected):
        raise HTTPException(400, "Invalid OAuth state")

    try:
        tokens = await google_oauth.exchange_code(http, settings, code)
        profile = await google_oauth.fetch_profile(http, tokens.access_token)
    except google_oauth.OAuthError as exc:
        raise HTTPException(502, str(exc)) from exc

    user = await session.scalar(select(User).where(User.google_sub == profile.sub))
    if user is None:
        user = User(google_sub=profile.sub, email=profile.email)
        session.add(user)
    user.email, user.name, user.picture_url = profile.email, profile.name, profile.picture

    if user.token is None:
        user.token = OAuthToken(access_token_enc="", expires_at=tokens.expires_at)
    user.token.access_token_enc = cipher.encrypt(tokens.access_token)
    if tokens.refresh_token:
        user.token.refresh_token_enc = cipher.encrypt(tokens.refresh_token)
    user.token.expires_at = tokens.expires_at
    user.token.scope = tokens.scope
    await session.commit()

    # Use the calendar's own time zone so "3pm" means the user's 3pm.
    try:
        tz = await GoogleCalendarClient(http, settings, cipher, session, user).get_timezone()
    except CalendarError:
        tz = None
    if tz:
        user.timezone = tz
        await session.commit()

    slack_link = request.session.get("slack_link")
    request.session.clear()
    request.session["user_id"] = user.id
    if slack_link:
        # Signed in from the "Connect Google Calendar" button in Slack.
        await save_link(session, user, SlackIdentity(*slack_link))
        return RedirectResponse(f"{home}/?slack=connected")
    return RedirectResponse(f"{home}/")


@router.get("/me")
async def me(user: CurrentUser) -> UserOut:
    return to_user_out(user)


@router.post("/logout", status_code=204)
async def logout(request: Request) -> None:
    request.session.clear()
