"""Thin async client for the Google Calendar v3 REST API."""

import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import User
from app.security import TokenCipher
from app.services import google_oauth

log = logging.getLogger(__name__)

API = "https://www.googleapis.com/calendar/v3"
# Refresh a little early so a token never expires mid-request.
REFRESH_MARGIN = timedelta(seconds=60)


class CalendarError(Exception):
    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


class EventTime(BaseModel):
    date_time: datetime | None = None
    date: str | None = None  # all-day events use a date, not a datetime
    time_zone: str | None = None


class CalendarEvent(BaseModel):
    id: str
    summary: str
    description: str | None = None
    location: str | None = None
    start: EventTime
    end: EventTime
    attendees: list[str] = []
    html_link: str | None = None
    all_day: bool = False
    # Who created the event, and whether that is the signed-in user. An invite
    # from someone else sits on the user's calendar with the same title.
    organizer: str | None = None
    organized_by_me: bool = True
    # The user's own entry in attendees, when they are on the guest list.
    my_email: str | None = None
    # Each guest's RSVP: needsAction (no reply yet), accepted, declined, tentative.
    responses: dict[str, str] = {}
    # Google keeps cancelled events readable by id, with status "cancelled".
    cancelled: bool = False


class BusyBlock(BaseModel):
    start: datetime
    end: datetime


class FreeBusy(BaseModel):
    """Busy times per calendar id, plus the calendars Google could not read."""

    busy: dict[str, list[BusyBlock]] = {}
    errors: dict[str, str] = {}


class EventPatch(BaseModel):
    summary: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    description: str | None = None
    location: str | None = None
    attendees: list[str] | None = None
    time_zone: str | None = None


class NewEvent(BaseModel):
    summary: str
    start: datetime
    end: datetime
    description: str | None = None
    location: str | None = None
    attendees: list[str] = []
    time_zone: str | None = None


def _parse_time(raw: dict) -> EventTime:
    return EventTime(
        date_time=datetime.fromisoformat(raw["dateTime"]) if "dateTime" in raw else None,
        date=raw.get("date"),
        time_zone=raw.get("timeZone"),
    )


def parse_event(raw: dict) -> CalendarEvent:
    start = _parse_time(raw.get("start", {}))
    organizer = raw.get("organizer", {})
    return CalendarEvent(
        id=raw["id"],
        summary=raw.get("summary", "(no title)"),
        description=raw.get("description"),
        location=raw.get("location"),
        start=start,
        end=_parse_time(raw.get("end", {})),
        attendees=[a["email"] for a in raw.get("attendees", []) if "email" in a],
        html_link=raw.get("htmlLink"),
        all_day=start.date is not None,
        organizer=organizer.get("email"),
        organized_by_me=bool(organizer.get("self", not organizer)),
        my_email=next((a.get("email") for a in raw.get("attendees", []) if a.get("self")), None),
        cancelled=raw.get("status") == "cancelled",
        responses={
            a["email"]: a.get("responseStatus", "needsAction")
            for a in raw.get("attendees", [])
            if "email" in a
        },
    )


class GoogleCalendarClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        settings: Settings,
        cipher: TokenCipher,
        session: AsyncSession,
        user: User,
    ) -> None:
        self.http = http
        self.settings = settings
        self.cipher = cipher
        self.session = session
        self.user = user

    async def _access_token(self) -> str:
        token = self.user.token
        if token is None:
            raise CalendarError("Google Calendar is not connected", status_code=409)
        if token.expires_at_utc() - REFRESH_MARGIN > datetime.now(UTC):
            return self.cipher.decrypt(token.access_token_enc)
        if not token.refresh_token_enc:
            raise CalendarError("Google session expired; sign in again", status_code=401)
        try:
            fresh = await google_oauth.refresh(
                self.http, self.settings, self.cipher.decrypt(token.refresh_token_enc)
            )
        except google_oauth.OAuthError as exc:
            raise CalendarError("Google session expired; sign in again", status_code=401) from exc
        token.access_token_enc = self.cipher.encrypt(fresh.access_token)
        if fresh.refresh_token:
            token.refresh_token_enc = self.cipher.encrypt(fresh.refresh_token)
        token.expires_at = fresh.expires_at
        await self.session.commit()
        return fresh.access_token

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        headers = {"Authorization": f"Bearer {await self._access_token()}"}
        resp = await self.http.request(method, f"{API}{path}", headers=headers, **kwargs)
        if resp.status_code in (404, 410):
            raise CalendarError("Event not found", status_code=404)
        if resp.status_code == 401:
            raise CalendarError("Google rejected the access token; sign in again", 401)
        if resp.status_code >= 400:
            raise CalendarError(f"Google Calendar error ({resp.status_code})")
        return resp.json() if resp.content else {}

    async def list_events(
        self, time_min: datetime, time_max: datetime, max_results: int = 50
    ) -> list[CalendarEvent]:
        data = await self._request(
            "GET",
            "/calendars/primary/events",
            params={
                "timeMin": time_min.isoformat(),
                "timeMax": time_max.isoformat(),
                "singleEvents": "true",
                "orderBy": "startTime",
                "maxResults": max_results,
            },
        )
        return [parse_event(item) for item in data.get("items", [])]

    async def create_event(self, event: NewEvent) -> CalendarEvent:
        tz = event.time_zone or self.user.timezone
        body = {
            "summary": event.summary,
            "description": event.description,
            "location": event.location,
            "start": {"dateTime": event.start.isoformat(), "timeZone": tz},
            "end": {"dateTime": event.end.isoformat(), "timeZone": tz},
            "attendees": [{"email": e} for e in event.attendees],
        }
        body = {k: v for k, v in body.items() if v not in (None, [])}
        data = await self._request(
            "POST", "/calendars/primary/events", json=body, params={"sendUpdates": "all"}
        )
        return parse_event(data)

    async def get_timezone(self) -> str | None:
        """The user's calendar time zone, e.g. "America/New_York".

        The settings endpoint needs the calendar.readonly scope, which Google's
        consent screen lets people untick. The primary calendar's event list
        also reports its time zone and only needs calendar.events, so fall
        back to that.
        """
        try:
            data = await self._request("GET", "/users/me/settings/timezone")
            if data.get("value"):
                return data["value"]
        except CalendarError as exc:
            log.warning("calendar settings time zone unavailable: %s", exc)
        data = await self._request("GET", "/calendars/primary/events", params={"maxResults": 1})
        return data.get("timeZone")

    async def update_event(self, event_id: str, patch: EventPatch) -> CalendarEvent:
        tz = patch.time_zone or self.user.timezone
        body: dict = {}
        for field in ("summary", "description", "location"):
            value = getattr(patch, field)
            if value is not None:
                body[field] = value
        if patch.start is not None:
            body["start"] = {"dateTime": patch.start.isoformat(), "timeZone": tz}
        if patch.end is not None:
            body["end"] = {"dateTime": patch.end.isoformat(), "timeZone": tz}
        if patch.attendees is not None:
            body["attendees"] = [{"email": e} for e in patch.attendees]
        data = await self._request(
            "PATCH",
            f"/calendars/primary/events/{quote(event_id, safe='')}",
            json=body,
            params={"sendUpdates": "all"},
        )
        return parse_event(data)

    async def get_event(self, event_id: str) -> CalendarEvent:
        data = await self._request("GET", f"/calendars/primary/events/{quote(event_id, safe='')}")
        return parse_event(data)

    async def delete_event(self, event_id: str) -> None:
        await self._request(
            "DELETE",
            f"/calendars/primary/events/{quote(event_id, safe='')}",
            params={"sendUpdates": "all"},
        )

    async def busy_blocks(self, time_min: datetime, time_max: datetime) -> list[BusyBlock]:
        """Busy intervals on the user's primary calendar (Google free/busy API)."""
        result = await self.free_busy(time_min, time_max, ["primary"])
        return result.busy.get("primary", [])

    async def free_busy(
        self, time_min: datetime, time_max: datetime, calendars: list[str]
    ) -> FreeBusy:
        """Free/busy for several calendars at once ("primary" or people's email addresses).

        Google only shares another person's free/busy when their calendar is visible to
        the user (same Workspace domain, or shared with them). Others come back in
        `errors`, e.g. {"bob@gmail.com": "notFound"}.
        """
        data = await self._request(
            "POST",
            "/freeBusy",
            json={
                "timeMin": time_min.isoformat(),
                "timeMax": time_max.isoformat(),
                "items": [{"id": c} for c in calendars[:50]],
            },
        )
        result = FreeBusy()
        for cal_id, info in data.get("calendars", {}).items():
            if info.get("errors"):
                result.errors[cal_id] = info["errors"][0].get("reason", "unknown")
            else:
                result.busy[cal_id] = [
                    BusyBlock(start=b["start"], end=b["end"]) for b in info.get("busy", [])
                ]
        return result
