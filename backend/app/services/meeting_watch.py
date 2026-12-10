"""Keep an eye on the user's upcoming meetings between chats.

Each pass compares the next two weeks of meetings with what the previous pass saw and
tells the user (as a reminder that pops up on the web and arrives as a Slack DM) when:

- a guest declines a meeting the user organized, with a few times everyone is free;
- guests still haven't replied to a meeting that starts within a day;
- someone else moves or cancels a meeting the user was invited to.

The first time a meeting is seen it is only recorded, so nobody is flooded with notices
about old replies when the feature is turned on.
"""

import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tools import CalendarTools, ToolError
from app.models import Reminder, User, WatchedEvent
from app.services.google_calendar import CalendarError, CalendarEvent, GoogleCalendarClient
from app.services.preferences import load_preferences

log = logging.getLogger(__name__)

WINDOW = timedelta(days=14)
# Nudge about missing replies once a meeting is this close.
NUDGE_BEFORE = timedelta(hours=24)
# Look this far ahead (from the meeting's day) for new times after a decline.
RESCHEDULE_SEARCH = timedelta(days=5)
# Don't suggest a time sooner than this; nobody can act on a slot that starts in minutes.
MIN_NOTICE = timedelta(hours=1)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _name(email: str) -> str:
    return email.split("@", 1)[0]


def _when(dt: datetime, tz: str) -> str:
    local = _aware(dt).astimezone(ZoneInfo(tz))
    return local.strftime("%a %b %-d, %-I:%M %p")


def _guest_replies(ev: CalendarEvent) -> dict[str, str]:
    me = (ev.my_email or "").lower()
    return {g: r for g, r in ev.responses.items() if g.lower() != me}


class MeetingWatcher:
    def __init__(
        self, session: AsyncSession, user: User, calendar: GoogleCalendarClient, now: datetime
    ) -> None:
        self.session = session
        self.user = user
        self.calendar = calendar
        self.now = now
        self.tz = user.timezone
        self.notices: list[str] = []

    async def run(self) -> list[str]:
        """One pass. Returns the notices it created (for logs and tests)."""
        events = [
            e
            for e in await self.calendar.list_events(self.now, self.now + WINDOW)
            if not e.all_day and e.start.date_time and e.end.date_time and _guest_replies(e)
        ]
        seen = {
            w.event_id: w
            for w in await self.session.scalars(
                select(WatchedEvent).where(WatchedEvent.user_id == self.user.id)
            )
        }
        current = {e.id: e for e in events}

        for event in events:
            before = seen.get(event.id)
            if before is None:
                self.session.add(self._snapshot(event))
                continue
            if event.organized_by_me:
                await self._declines(before, event)
                self._nudge(before, event)
            else:
                self._moved(before, event)
            self._update(before, event)

        for event_id, before in seen.items():
            if event_id not in current:
                await self._gone(before)

        for text in self.notices:
            self.session.add(
                Reminder(user_id=self.user.id, kind="notice", text=text[:300], remind_at=self.now)
            )
        await self.session.commit()
        return self.notices

    # ---- checks ------------------------------------------------------------------------

    async def _declines(self, before: WatchedEvent, event: CalendarEvent) -> None:
        now_declined = [
            g
            for g, r in _guest_replies(event).items()
            if r == "declined" and before.responses.get(g) != "declined"
        ]
        if not now_declined:
            return
        who = ", ".join(_name(g) for g in now_declined)
        text = f'{who} declined "{event.summary}" ({_when(event.start.date_time, self.tz)}).'
        others = [g for g, r in _guest_replies(event).items() if r != "declined"]
        slots = await self._alternatives(event, [*now_declined, *others])
        if slots:
            text += " Times you're all free: " + "; ".join(slots) + ". Ask me to move it."
        self.notices.append(text)

    def _nudge(self, before: WatchedEvent, event: CalendarEvent) -> None:
        if before.nudged_at or event.start.date_time - self.now > NUDGE_BEFORE:
            return
        waiting = [g for g, r in _guest_replies(event).items() if r == "needsAction"]
        if not waiting:
            return
        names = ", ".join(_name(g) for g in waiting)
        self.notices.append(
            f'{names} hasn\'t replied to "{event.summary}" '
            f"({_when(event.start.date_time, self.tz)})."
            if len(waiting) == 1
            else f'{names} haven\'t replied to "{event.summary}" '
            f"({_when(event.start.date_time, self.tz)})."
        )
        before.nudged_at = self.now

    def _moved(self, before: WatchedEvent, event: CalendarEvent) -> None:
        if _aware(before.start) == event.start.date_time:
            return
        who = _name(event.organizer) if event.organizer else "The organizer"
        self.notices.append(
            f'{who} moved "{event.summary}" from {_when(before.start, self.tz)} '
            f"to {_when(event.start.date_time, self.tz)}."
        )

    async def _gone(self, before: WatchedEvent) -> None:
        """A watched meeting left the window: it ended, moved far away, or was cancelled."""
        if _aware(before.end) <= self.now:
            await self.session.delete(before)
            return
        try:
            event = await self.calendar.get_event(before.event_id)
        except CalendarError as exc:
            if exc.status_code != 404:
                raise
            event = None
        if event is None or event.cancelled:
            if not before.organized_by_me:  # the user's own cancellations need no notice
                self.notices.append(
                    f'"{before.summary}" ({_when(before.start, self.tz)}) was cancelled.'
                )
        elif not before.organized_by_me and event.start.date_time:
            self._moved(before, event)
        await self.session.delete(before)

    async def _alternatives(self, event: CalendarEvent, guests: list[str]) -> list[str]:
        start = max(self.now + MIN_NOTICE, event.start.date_time - timedelta(days=1))
        minutes = int((event.end.date_time - event.start.date_time).total_seconds() // 60)
        tools = CalendarTools(
            self.calendar,
            self.tz,
            prefs=load_preferences(self.user),
            own_email=self.user.email,
        )
        try:
            out = await tools._find_free_slots(
                {
                    "start": start.isoformat(),
                    "end": (start + RESCHEDULE_SEARCH).isoformat(),
                    "duration_minutes": max(5, min(minutes, 480)),
                    "attendees": guests,
                }
            )
        except (ToolError, CalendarError) as exc:
            log.warning("no alternatives for %s: %s", event.id, exc)
            return []
        slots = [datetime.fromisoformat(s["start"]) for s in out.get("slots", [])]
        return [_when(s, self.tz) for s in slots if s != event.start.date_time][:3]

    # ---- snapshots ---------------------------------------------------------------------

    def _snapshot(self, event: CalendarEvent) -> WatchedEvent:
        return WatchedEvent(
            user_id=self.user.id,
            event_id=event.id,
            summary=event.summary[:300],
            start=event.start.date_time.astimezone(UTC),
            end=event.end.date_time.astimezone(UTC),
            organized_by_me=event.organized_by_me,
            responses=_guest_replies(event),
        )

    @staticmethod
    def _update(before: WatchedEvent, event: CalendarEvent) -> None:
        if _aware(before.start) != event.start.date_time:
            before.nudged_at = None  # a new time deserves a fresh nudge
        before.summary = event.summary[:300]
        before.start = event.start.date_time.astimezone(UTC)
        before.end = event.end.date_time.astimezone(UTC)
        before.organized_by_me = event.organized_by_me
        before.responses = _guest_replies(event)


async def watch_meetings(
    session: AsyncSession, user: User, calendar: GoogleCalendarClient, now: datetime
) -> list[str]:
    return await MeetingWatcher(session, user, calendar, now).run()
