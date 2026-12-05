from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from app.db import SessionDep
from app.deps import SettingsDep
from app.models import SlackLink, User
from app.slack.links import SlackIdentity, read_link_token

router = APIRouter(prefix="/slack", tags=["slack"])


async def save_link(session, user: User, who: SlackIdentity) -> None:
    link = await session.scalar(
        select(SlackLink).where(
            SlackLink.team_id == who.team_id, SlackLink.slack_user_id == who.slack_user_id
        )
    )
    if link is None:
        session.add(
            SlackLink(user_id=user.id, team_id=who.team_id, slack_user_id=who.slack_user_id)
        )
    elif link.user_id != user.id:
        link.user_id, link.conversation_id = user.id, None
    await session.commit()


@router.get("/link")
async def link_slack(
    t: str, request: Request, session: SessionDep, settings: SettingsDep
) -> RedirectResponse:
    """Opened from the 'Connect Google Calendar' button in Slack."""
    who = read_link_token(settings, t)
    if who is None:
        raise HTTPException(
            400, "This link has expired. Send the bot a new message for a fresh one."
        )
    home = settings.public_url.rstrip("/")
    user_id = request.session.get("user_id")
    user = await session.get(User, user_id) if user_id else None
    if user is not None and user.token is not None:
        await save_link(session, user, who)
        return RedirectResponse(f"{home}/?slack=connected")
    # Not signed in: remember who to link, then sign in with Google first.
    request.session["slack_link"] = [who.team_id, who.slack_user_id]
    return RedirectResponse("/api/auth/google/login")


@router.post("/events", include_in_schema=False)
async def slack_events(request: Request):
    """Slack's Events API and interactivity endpoint (HTTP mode only)."""
    handler = getattr(request.app.state, "slack_handler", None)
    if handler is None:
        raise HTTPException(404, "Slack HTTP mode is not configured")
    return await handler.handle(request)
