"""In-app reminders: the assistant's store, and the background job that keeps a
reminder ready for every upcoming calendar event."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import OAuthToken, Reminder, User
from app.security import TokenCipher
from app.services.google_calendar import CalendarError, GoogleCalendarClient
from app.services.meeting_watch import watch_meetings
from app.services.preferences import PreferencesData, load_preferences, save_preferences

log = logging.getLogger(__name__)

# How far ahead (beyond the reminder lead time) the sync looks for events.
LOOKAHEAD = timedelta(minutes=30)
# Dismissed or past reminders are kept this long so the sync doesn't recreate them.
KEEP = timedelta(days=7)


def aware(dt: datetime) -> datetime:
    # SQLite drops tzinfo; Postgres keeps it.
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class DbAssistantStore:
    """Preferences and reminders for one user, as the agent's tools see them."""

    def __init__(self, session: AsyncSession, user: User) -> None:
        self.session = session
        self.user = user

    async def save_preferences(self, prefs: PreferencesData) -> None:
        await save_preferences(self.session, self.user, prefs)

    async def add_reminder(self, text: str, remind_at: datetime) -> int:
        reminder = Reminder(user_id=self.user.id, kind="note", text=text, remind_at=remind_at)
        self.session.add(reminder)
        await self.session.flush()
        return reminder.id

    async def list_reminders(self) -> list[dict[str, Any]]:
        zone = ZoneInfo(self.user.timezone)
        rows = await self.session.scalars(
            select(Reminder)
            .where(
                Reminder.user_id == self.user.id,
                Reminder.dismissed_at.is_(None),
                Reminder.remind_at >= datetime.now(UTC) - timedelta(hours=1),
            )
            .order_by(Reminder.remind_at)
            .limit(50)
        )
        return [
            {
                "reminder_id": r.id,
                "kind": r.kind,
                "text": r.text,
                "remind_at": aware(r.remind_at).astimezone(zone).isoformat(),
            }
            for r in rows
        ]

    async def cancel_reminder(self, reminder_id: int) -> bool:
        reminder = await self.session.get(Reminder, reminder_id)
        if reminder is None or reminder.user_id != self.user.id or reminder.dismissed_at:
            return False
        reminder.dismissed_at = datetime.now(UTC)
        await self.session.flush()
        return True


async def sync_event_reminders(
    session: AsyncSession, user: User, calendar: GoogleCalendarClient, now: datetime
) -> int:
    """Make sure each event starting soon has one reminder at the user's lead time.

    Moved or deleted events lose their stale, not-yet-dismissed reminder. Returns the
    number of reminders created.
    """
    prefs = load_preferences(user)
    if prefs.reminder_minutes is None:
        return 0
    lead = timedelta(minutes=prefs.reminder_minutes)
    window_end = now + lead + LOOKAHEAD
    events = [
        e
        for e in await calendar.list_events(now, window_end)
        if not e.all_day and e.start.date_time and now <= e.start.date_time <= window_end
    ]
    wanted = {(e.id, e.start.date_time.astimezone(UTC)): e for e in events}

    existing = list(
        await session.scalars(
            select(Reminder).where(
                Reminder.user_id == user.id,
                Reminder.kind == "event",
                Reminder.event_start >= now,
                Reminder.event_start <= window_end,
            )
        )
    )
    have = set()
    for r in existing:
        key = (r.event_id, aware(r.event_start).astimezone(UTC))
        if key in wanted:
            have.add(key)
        elif r.dismissed_at is None:
            await session.delete(r)  # the event moved or was cancelled

    created = 0
    for key, event in wanted.items():
        if key in have:
            continue
        start = key[1]
        session.add(
            Reminder(
                user_id=user.id,
                kind="event",
                text=event.summary,
                remind_at=max(start - lead, now),
                event_id=event.id,
                event_start=start,
            )
        )
        created += 1

    await session.execute(
        delete(Reminder)
        .where(Reminder.user_id == user.id, Reminder.remind_at < now - KEEP)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    return created


async def run_sync_once(
    session_factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    cipher: TokenCipher,
    now: datetime | None = None,
) -> int:
    """One pass over every user with a connected calendar: event reminders, then the
    meeting watch (declines, missing replies, moves). Errors skip that user."""
    now = now or datetime.now(UTC)
    created = 0
    async with session_factory() as session:
        user_ids = list(await session.scalars(select(OAuthToken.user_id)))
    for user_id in user_ids:
        # A session per user, so one failure can't spoil the others.
        async with session_factory() as session:
            user = await session.get(User, user_id)
            if user is None:
                continue
            calendar = GoogleCalendarClient(http, settings, cipher, session, user)
            try:
                created += await sync_event_reminders(session, user, calendar, now)
            except (CalendarError, httpx.HTTPError) as exc:
                log.warning("reminder sync failed for user %s: %s", user_id, exc)
                continue
            try:
                created += len(await watch_meetings(session, user, calendar, now))
            except (CalendarError, httpx.HTTPError) as exc:
                await session.rollback()
                log.warning("meeting watch failed for user %s: %s", user_id, exc)
    return created


async def reminder_loop(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    cipher: TokenCipher,
    interval: float,
) -> None:
    """Background task started with the app: sync reminders every `interval` seconds."""
    async with httpx.AsyncClient(timeout=15) as http:
        while True:
            try:
                await run_sync_once(session_factory, http, settings, cipher)
            except Exception:  # keep the loop alive whatever happens in one pass
                log.exception("reminder sync pass failed")
            await asyncio.sleep(interval)
