"""Slack Block Kit messages: confirmation cards, reminders and the connect prompt."""

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

TITLES = {
    "create_event": "New event",
    "update_event": "Change event",
    "delete_event": "Cancel event",
}
BUTTONS = {"create_event": "Book it", "update_event": "Save change", "delete_event": "Cancel event"}
AVAILABILITY = {"free": "free", "busy": "busy", "unknown": "calendar not shared"}
STATUS = {
    "confirmed": ":white_check_mark: Done",
    "cancelled": "Cancelled, nothing changed",
    "failed": ":x: Failed",
    "superseded": "Replaced by a newer draft",
    "running": ":hourglass_flowing_sand: Working on it",
}


def when(tz: str, start: str | None, end: str | None = None) -> str:
    """'Tue, Dec 8, 2:00 PM - 3:00 PM' in the user's time zone."""
    if not start:
        return ""
    zone = ZoneInfo(tz)
    s = datetime.fromisoformat(start).astimezone(zone)

    def clock(dt: datetime) -> str:
        return dt.strftime("%I:%M %p").lstrip("0")

    day = f"{s:%a}, {s:%b} {s.day}"
    if not end:
        return f"{day}, {clock(s)}"
    return f"{day}, {clock(s)} - {clock(datetime.fromisoformat(end).astimezone(zone))}"


def _conflicts(items: list[dict[str, Any]], tz: str) -> str:
    if not items:
        return "No conflicts on your calendar"
    joined = ", ".join(
        f"“{c['summary']}” ({when(tz, c.get('start'), c.get('end'))})" for c in items
    )
    return f":warning: Overlaps {joined}"


def _guests(availability: dict[str, str] | None) -> list[str]:
    return [f"{email}: {AVAILABILITY.get(s, s)}" for email, s in (availability or {}).items()]


def card_text(tool: str, preview: dict[str, Any], tz: str) -> str:
    """The card's body in Slack mrkdwn."""
    lines = [f"*{TITLES[tool]}*"]
    kind = preview.get("kind")
    if kind == "create":
        lines += [f"*{preview['summary']}*", when(tz, preview["start"], preview["end"])]
        if preview.get("attendees"):
            lines.append("Invites " + ", ".join(preview["attendees"]))
        if preview.get("location"):
            lines.append(preview["location"])
        lines.append(_conflicts(preview.get("conflicts", []), tz))
        lines += _guests(preview.get("availability"))
    elif kind == "update":
        cur, changes = preview["current"], preview["changes"]
        lines.append(f"*{changes.get('summary') or cur['summary']}*")
        if changes.get("start"):
            lines.append(f"~{when(tz, cur.get('start'), cur.get('end'))}~")
            lines.append(when(tz, changes["start"], changes.get("end")))
            lines.append(_conflicts(preview.get("conflicts", []), tz))
        else:
            lines.append(when(tz, cur.get("start"), cur.get("end")))
        if changes.get("summary"):
            lines.append(f"Renamed from “{cur['summary']}”")
        if "attendees" in changes:
            lines.append("Guests: " + (", ".join(changes["attendees"]) or "none"))
        lines += _guests(preview.get("availability"))
    else:
        lines.append(f"*{preview.get('summary', 'Event')}*")
        lines.append(
            preview.get("date", "")
            if preview.get("all_day")
            else when(tz, preview.get("start"), preview.get("end"))
        )
        if preview.get("attendees"):
            lines.append("Guests will be notified")
    return "\n".join(line for line in lines if line)


def action_blocks(action_id: int, tool: str, preview: dict[str, Any], tz: str) -> list[dict]:
    confirm = {
        "type": "button",
        "action_id": "confirm_action",
        "value": str(action_id),
        "text": {"type": "plain_text", "text": BUTTONS[tool]},
        "style": "danger" if tool == "delete_event" else "primary",
    }
    cancel = {
        "type": "button",
        "action_id": "cancel_action",
        "value": str(action_id),
        "text": {"type": "plain_text", "text": "Keep it" if tool == "delete_event" else "Cancel"},
    }
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": card_text(tool, preview, tz)}},
        {"type": "actions", "elements": [confirm, cancel]},
    ]


def resolved_blocks(
    tool: str, preview: dict[str, Any], tz: str, status: str, note: str
) -> list[dict]:
    label = STATUS.get(status, status)
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": card_text(tool, preview, tz)}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f"{label}. {note}"}]},
    ]


def connect_blocks(url: str) -> list[dict]:
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "Hi! To manage your calendar from Slack, first connect your Google "
                "account. The link works for 30 minutes.",
            },
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "action_id": "connect_google",
                    "url": url,
                    "style": "primary",
                    "text": {"type": "plain_text", "text": "Connect Google Calendar"},
                }
            ],
        },
    ]


def reminder_blocks(
    reminder_id: int, text: str, detail: str, icon: str = ":alarm_clock:"
) -> list[dict]:
    return [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"{icon} *{text}*\n{detail}"},
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "action_id": "dismiss_reminder",
                    "value": str(reminder_id),
                    "text": {"type": "plain_text", "text": "Dismiss"},
                }
            ],
        },
    ]
