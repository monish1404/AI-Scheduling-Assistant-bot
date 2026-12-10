"""The assistant in Slack: DMs go through the same agent as the web chat.

This module knows nothing about Bolt; `app.slack.wiring` connects it to Slack events.
`slack` is anything with Slack's `chat_postMessage` / `chat_update` (an AsyncWebClient,
or a fake in tests).
"""

import logging
import time
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.chat import ChatError, ChatIn, resolve_action, run_chat
from app.config import Settings
from app.models import OAuthToken, PendingAction, Reminder, SlackLink, User
from app.security import TokenCipher
from app.services.google_calendar import CalendarError, GoogleCalendarClient
from app.services.reminders import aware
from app.slack import format as fmt
from app.slack.links import SlackIdentity, link_url

log = logging.getLogger(__name__)

NEW_CONVERSATION = {"new", "reset", "start over", "new conversation"}
HELP = (
    "Ask me in plain English, for example:\n"
    "• What's on my calendar tomorrow?\n"
    "• Find 45 minutes with sam@example.com next week\n"
    "• Move my Friday standup to 10am\n"
    "• Remind me to send the deck at 4pm\n"
    "Changes wait for you to press the button on the card. Say *new* to start a fresh "
    "conversation."
)
# How often to refresh the Slack message while a reply streams in.
STREAM_UPDATE_SECONDS = 1.5


class SlackBot:
    def __init__(
        self,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        cipher: TokenCipher,
        claude: Any,
        slack: Any,
        http: httpx.AsyncClient,
    ) -> None:
        self.settings = settings
        self.sessions = session_factory
        self.cipher = cipher
        self.claude = claude
        self.slack = slack
        self.http = http

    async def _link(self, session: AsyncSession, who: SlackIdentity) -> SlackLink | None:
        return await session.scalar(
            select(SlackLink).where(
                SlackLink.team_id == who.team_id, SlackLink.slack_user_id == who.slack_user_id
            )
        )

    def _calendar(self, session: AsyncSession, user: User) -> GoogleCalendarClient:
        return GoogleCalendarClient(self.http, self.settings, self.cipher, session, user)

    async def _ask_to_connect(self, channel: str, who: SlackIdentity) -> None:
        await self.slack.chat_postMessage(
            channel=channel,
            text="Connect your Google Calendar to get started.",
            blocks=fmt.connect_blocks(link_url(self.settings, who)),
        )

    # ---- messages ------------------------------------------------------------------------

    async def on_message(self, who: SlackIdentity, channel: str, text: str) -> None:
        text = text.strip()
        if not text:
            return
        async with self.sessions() as session:
            link = await self._link(session, who)
            user = await session.get(User, link.user_id) if link else None
            if link is None or user is None or user.token is None:
                await self._ask_to_connect(channel, who)
                return
            if text.lower() in NEW_CONVERSATION:
                link.conversation_id = None
                await session.commit()
                await self.slack.chat_postMessage(
                    channel=channel, text="Starting a new conversation. What do you need?"
                )
                return
            if text.lower() in {"help", "?"}:
                await self.slack.chat_postMessage(channel=channel, text=HELP)
                return

            placeholder = await self.slack.chat_postMessage(channel=channel, text="Thinking…")
            ts = placeholder["ts"]
            body = ChatIn(message=text[:4000], conversation_id=link.conversation_id)
            reply, actions = await self._run(session, user, link, body, channel, ts)
            await self.slack.chat_update(channel=channel, ts=ts, text=reply or "Done.")
            for action in actions:
                await self.slack.chat_postMessage(
                    channel=channel,
                    text=f"{fmt.TITLES[action.tool]}: confirm or cancel",
                    blocks=fmt.action_blocks(action.id, action.tool, action.preview, user.timezone),
                )

    async def _run(self, session, user, link, body, channel, ts) -> tuple[str, list]:
        streamed, last_update = "", time.monotonic()
        try:
            async for event in run_chat(
                body, user, session, self._calendar(session, user), self.settings, self.claude
            ):
                if event["type"] == "text":
                    streamed += event["text"]
                    if time.monotonic() - last_update > STREAM_UPDATE_SECONDS:
                        await self.slack.chat_update(channel=channel, ts=ts, text=streamed + " …")
                        last_update = time.monotonic()
                elif event["type"] == "tool":
                    streamed = ""  # text before a tool call was thinking aloud
                elif event["type"] == "done":
                    out = event["result"]
                    if link.conversation_id != out.conversation_id:
                        link.conversation_id = out.conversation_id
                        await session.commit()
                    return out.reply, out.actions
        except ChatError as exc:
            return f"Sorry, I couldn't answer that: {exc.detail}", []
        except HTTPException as exc:  # e.g. the saved conversation was deleted
            link.conversation_id = None
            await session.commit()
            return f"Sorry, something went wrong ({exc.detail}). Please try again.", []
        except CalendarError as exc:
            return f"I couldn't reach your Google Calendar ({exc}). Try signing in again.", []
        return "Sorry, I didn't get a reply. Please try again.", []

    # ---- buttons -------------------------------------------------------------------------

    async def on_action(
        self, who: SlackIdentity, channel: str, ts: str, name: str, value: str
    ) -> None:
        async with self.sessions() as session:
            link = await self._link(session, who)
            user = await session.get(User, link.user_id) if link else None
            if user is None:
                await self._ask_to_connect(channel, who)
                return
            if name == "dismiss_reminder":
                await self._dismiss(session, user, channel, ts, int(value))
                return
            action = await session.get(PendingAction, int(value))
            if action is None or action.user_id != user.id:
                return
            try:
                result = await resolve_action(
                    session,
                    user,
                    self._calendar(session, user),
                    action.id,
                    confirm=name == "confirm_action",
                )
                status, note = result.action.status, result.message
            except ChatError as exc:
                status, note = action.status, exc.detail
            await self.slack.chat_update(
                channel=channel,
                ts=ts,
                text=note,
                blocks=fmt.resolved_blocks(
                    action.tool, action.preview, user.timezone, status, note
                ),
            )

    async def _dismiss(self, session, user, channel, ts, reminder_id: int) -> None:
        reminder = await session.get(Reminder, reminder_id)
        if reminder is None or reminder.user_id != user.id:
            return
        reminder.dismissed_at = reminder.dismissed_at or datetime.now(UTC)
        await session.commit()
        await self.slack.chat_update(
            channel=channel, ts=ts, text=f"Dismissed: {reminder.text}", blocks=[]
        )

    # ---- reminders -----------------------------------------------------------------------

    async def deliver_reminders(self, now: datetime | None = None) -> int:
        """DM each connected user their due reminders, once. Returns how many were sent."""
        now = now or datetime.now(UTC)
        sent = 0
        async with self.sessions() as session:
            rows = await session.execute(
                select(Reminder, SlackLink, User)
                .join(SlackLink, SlackLink.user_id == Reminder.user_id)
                .join(User, User.id == Reminder.user_id)
                .join(OAuthToken, OAuthToken.user_id == User.id)
                .where(
                    Reminder.remind_at <= now,
                    Reminder.dismissed_at.is_(None),
                    Reminder.slack_sent_at.is_(None),
                )
                .order_by(Reminder.remind_at)
                .limit(200)
            )
            for reminder, link, user in rows.all():
                if reminder.slack_sent_at is not None:  # a user linked from two workspaces
                    continue
                try:
                    await self.slack.chat_postMessage(
                        channel=link.slack_user_id,
                        text=(
                            reminder.text
                            if reminder.kind == "notice"
                            else f"Reminder: {reminder.text}"
                        ),
                        blocks=fmt.reminder_blocks(
                            reminder.id,
                            reminder.text,
                            _reminder_detail(reminder, user, now),
                            icon=":date:" if reminder.kind == "notice" else ":alarm_clock:",
                        ),
                    )
                except Exception as exc:  # one bad DM shouldn't stop the rest
                    log.warning("slack reminder %s failed: %s", reminder.id, exc)
                    continue
                reminder.slack_sent_at = now
                sent += 1
            await session.commit()
        return sent


def _reminder_detail(reminder: Reminder, user: User, now: datetime) -> str:
    zone = ZoneInfo(user.timezone)
    if reminder.kind == "event" and reminder.event_start:
        start = aware(reminder.event_start)
        minutes = round((start - now).total_seconds() / 60)
        clock = start.astimezone(zone).strftime("%I:%M %p").lstrip("0")
        return f"Starts in {minutes} min ({clock})" if minutes > 0 else f"Started at {clock}"
    if reminder.kind == "notice":
        return "Calendar update"
    at = aware(reminder.remind_at).astimezone(zone).strftime("%I:%M %p").lstrip("0")
    return f"Reminder for {at}"
