"""The Slack bot: connecting accounts, chatting in a DM, buttons and reminders."""

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import respx
from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import Reminder, SlackLink, User
from app.security import get_cipher
from app.services.google_calendar import API
from app.slack.bot import SlackBot
from app.slack.format import card_text, when
from app.slack.links import SlackIdentity, link_url, read_link_token
from tests.fake_claude import FakeClaude, text, tool_use
from tests.google_fakes import mock_google, sign_in

WHO = SlackIdentity("T1", "U1")


class FakeSlack:
    def __init__(self):
        self.posts: list[dict] = []
        self.updates: list[dict] = []

    async def chat_postMessage(self, **kw):
        self.posts.append(kw)
        return {"ts": f"{len(self.posts)}.000"}

    async def chat_update(self, **kw):
        self.updates.append(kw)
        return {"ok": True}


def make_bot(claude=None, slack=None, http=None):
    return SlackBot(
        get_settings(),
        SessionLocal,
        get_cipher(),
        claude,
        slack or FakeSlack(),
        http or httpx.AsyncClient(),
    )


async def link_user(conversation_id=None) -> int:
    async with SessionLocal() as s:
        user = await s.scalar(select(User))
        s.add(SlackLink(user_id=user.id, team_id="T1", slack_user_id="U1"))
        await s.commit()
        return user.id


# ---- connecting -------------------------------------------------------------------------


def test_link_tokens_round_trip_and_reject_tampering():
    url = link_url(get_settings(), WHO)
    token = parse_qs(urlparse(url).query)["t"][0]
    assert read_link_token(get_settings(), token) == WHO
    assert read_link_token(get_settings(), token[:-2] + "xx") is None


@respx.mock
async def test_connect_link_signs_in_with_google_then_links(client):
    mock_google(respx.mock)
    token = parse_qs(urlparse(link_url(get_settings(), WHO)).query)["t"][0]

    resp = await client.get("/api/slack/link", params={"t": token})
    assert resp.status_code == 307
    assert resp.headers["location"] == "/api/auth/google/login"

    login = await client.get("/api/auth/google/login")
    state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]
    cb = await client.get("/api/auth/google/callback", params={"code": "c", "state": state})
    assert cb.headers["location"].endswith("/?slack=connected")
    assert (await client.get("/api/auth/me")).status_code == 200  # signed in on the web too

    async with SessionLocal() as s:
        link = await s.scalar(select(SlackLink))
        assert (link.team_id, link.slack_user_id) == ("T1", "U1")


@respx.mock
async def test_connect_link_when_already_signed_in(client):
    mock_google(respx.mock)
    await sign_in(client)
    token = parse_qs(urlparse(link_url(get_settings(), WHO)).query)["t"][0]
    resp = await client.get("/api/slack/link", params={"t": token})
    assert resp.headers["location"].endswith("/?slack=connected")
    assert (await client.get("/api/slack/link", params={"t": "bad"})).status_code == 400


async def test_unconnected_user_gets_a_connect_button():
    slack = FakeSlack()
    await make_bot(slack=slack).on_message(WHO, "D1", "what's on tomorrow?")
    [post] = slack.posts
    button = post["blocks"][1]["elements"][0]
    assert button["text"]["text"] == "Connect Google Calendar"
    assert "/api/slack/link?t=" in button["url"]


async def test_events_endpoint_is_off_without_slack_settings(client):
    assert (await client.post("/api/slack/events", json={})).status_code == 404


# ---- chatting ---------------------------------------------------------------------------

CREATE = {
    "summary": "Sync with Priya",
    "start": "2026-12-08T15:00:00",
    "end": "2026-12-08T15:30:00",
}


@respx.mock
async def test_dm_runs_the_agent_and_buttons_confirm(client):
    mock_google(respx.mock)
    await sign_in(client)
    await link_user()
    respx.get(f"{API}/calendars/primary/events").mock(
        return_value=httpx.Response(200, json={"items": []})
    )
    slack = FakeSlack()
    claude = FakeClaude(
        ("tool_use", [tool_use("t1", "create_event", CREATE)]),
        ("end_turn", [text("Press Book it to add it.")]),
        ("end_turn", [text("Anything else?")]),
    )
    bot = make_bot(claude, slack)

    await bot.on_message(WHO, "D1", "book a sync with priya tomorrow at 3")
    assert slack.posts[0]["text"] == "Thinking…"
    assert slack.updates[-1] == {"channel": "D1", "ts": "1.000", "text": "Press Book it to add it."}
    card = slack.posts[1]
    assert "*Sync with Priya*" in card["blocks"][0]["text"]["text"]
    buttons = card["blocks"][1]["elements"]
    assert [b["text"]["text"] for b in buttons] == ["Book it", "Cancel"]

    created = respx.post(f"{API}/calendars/primary/events").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "e9",
                "summary": "Sync with Priya",
                "start": {"dateTime": "2026-12-08T15:00:00-05:00"},
                "end": {"dateTime": "2026-12-08T15:30:00-05:00"},
            },
        )
    )
    await bot.on_action(WHO, "D1", "2.000", "confirm_action", buttons[0]["value"])
    assert created.called
    done = slack.updates[-1]
    assert done["ts"] == "2.000" and done["text"] == 'Created "Sync with Priya".'
    assert "Done" in done["blocks"][1]["elements"][0]["text"]

    # Pressing again does nothing harmful.
    await bot.on_action(WHO, "D1", "2.000", "confirm_action", buttons[0]["value"])
    assert "already confirmed" in slack.updates[-1]["text"]

    # The next DM continues the same conversation, and Claude sees the outcome.
    await bot.on_message(WHO, "D1", "thanks")
    sent = claude.calls[-1]["messages"]
    assert any(
        b.get("text", "").startswith("[Action ") for m in sent for b in m["content"] if "text" in b
    )
    # The same chat shows up in the web app's history.
    convs = (await client.get("/api/conversations")).json()
    assert len(convs) == 1


@respx.mock
async def test_new_starts_a_fresh_conversation_and_help(client):
    mock_google(respx.mock)
    await sign_in(client)
    await link_user()
    slack = FakeSlack()
    bot = make_bot(
        FakeClaude(("end_turn", [text("Hi!")]), ("end_turn", [text("Hello again")])), slack
    )
    await bot.on_message(WHO, "D1", "hi")
    await bot.on_message(WHO, "D1", "new")
    assert slack.posts[-1]["text"].startswith("Starting a new conversation")
    await bot.on_message(WHO, "D1", "hello")
    await bot.on_message(WHO, "D1", "help")
    assert "plain English" in slack.posts[-1]["text"]
    assert len((await client.get("/api/conversations")).json()) == 2


@respx.mock
async def test_claude_errors_become_a_friendly_reply(client):
    import anthropic

    mock_google(respx.mock)
    await sign_in(client)
    await link_user()

    class Broken:
        beta = None

    broken = Broken()
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")

    def stream(**kw):
        raise anthropic.AuthenticationError(
            "bad key", response=httpx.Response(401, request=request), body=None
        )

    from types import SimpleNamespace

    broken.beta = SimpleNamespace(messages=SimpleNamespace(stream=stream))
    slack = FakeSlack()
    await make_bot(broken, slack).on_message(WHO, "D1", "hi")
    assert "Claude API key is missing or invalid" in slack.updates[-1]["text"]


# ---- reminders --------------------------------------------------------------------------


@respx.mock
async def test_due_reminders_are_sent_once_and_can_be_dismissed(client):
    mock_google(respx.mock)
    await sign_in(client)
    user_id = await link_user()
    now = datetime.now(UTC)
    async with SessionLocal() as s:
        s.add(Reminder(user_id=user_id, kind="note", text="Send the deck", remind_at=now))
        s.add(
            Reminder(user_id=user_id, kind="note", text="Later", remind_at=now + timedelta(hours=1))
        )
        await s.commit()

    slack = FakeSlack()
    bot = make_bot(slack=slack)
    assert await bot.deliver_reminders(now) == 1
    assert await bot.deliver_reminders(now) == 0
    [post] = slack.posts
    assert post["channel"] == "U1" and post["text"] == "Reminder: Send the deck"

    rid = post["blocks"][1]["elements"][0]["value"]
    await bot.on_action(WHO, "U1", "1.000", "dismiss_reminder", rid)
    assert (await client.get("/api/reminders")).json()[0]["text"] == "Later"


# ---- formatting -------------------------------------------------------------------------


def test_card_text_and_times():
    tz = "America/New_York"
    assert when(tz, "2026-12-08T15:00:00-05:00", "2026-12-08T15:30:00-05:00") == (
        "Tue, Dec 8, 3:00 PM - 3:30 PM"
    )
    preview = {
        "kind": "create",
        "summary": "Plan",
        "start": "2026-12-08T15:00:00-05:00",
        "end": "2026-12-08T16:00:00-05:00",
        "attendees": ["bob@example.com"],
        "location": None,
        "conflicts": [
            {
                "summary": "Standup",
                "start": "2026-12-08T15:10:00-05:00",
                "end": "2026-12-08T15:20:00-05:00",
            }
        ],
        "availability": {"bob@example.com": "busy"},
    }
    body = card_text("create_event", preview, tz)
    assert "*Plan*" in body and "Invites bob@example.com" in body
    assert ":warning: Overlaps “Standup”" in body
    assert "bob@example.com: busy" in body


def test_bolt_app_builds_with_listeners():
    from slack_bolt.async_app import AsyncApp

    from app.slack import wiring

    settings = get_settings().model_copy(
        update={"slack_bot_token": "xoxb-test", "slack_app_token": "xapp-test"}
    )
    bolt_app, bot = wiring.build(settings, None, httpx.AsyncClient())
    assert isinstance(bolt_app, AsyncApp) and isinstance(bot, SlackBot)
    assert settings.slack_enabled


async def test_http_mode_checks_slack_signatures(client):
    import hashlib
    import hmac
    import json
    import time

    from slack_bolt.adapter.fastapi.async_handler import AsyncSlackRequestHandler

    from app.main import app
    from app.slack import wiring

    settings = get_settings().model_copy(
        update={"slack_bot_token": "xoxb-test", "slack_signing_secret": "shh"}
    )
    bolt_app, _ = wiring.build(settings, None, httpx.AsyncClient())
    app.state.slack_handler = AsyncSlackRequestHandler(bolt_app)
    try:
        body = json.dumps({"type": "url_verification", "challenge": "abc"})
        ts = str(int(time.time()))
        sig = "v0=" + hmac.new(b"shh", f"v0:{ts}:{body}".encode(), hashlib.sha256).hexdigest()
        headers = {
            "content-type": "application/json",
            "x-slack-request-timestamp": ts,
            "x-slack-signature": sig,
        }
        ok = await client.post("/api/slack/events", content=body, headers=headers)
        assert ok.status_code == 200 and ok.json() == {"challenge": "abc"}

        forged = await client.post(
            "/api/slack/events", content=body, headers={**headers, "x-slack-signature": "v0=00"}
        )
        assert forged.status_code == 401
    finally:
        del app.state.slack_handler
