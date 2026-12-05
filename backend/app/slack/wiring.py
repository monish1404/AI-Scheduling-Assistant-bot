"""Connects SlackBot to Slack with Bolt: Socket Mode (no public URL) or HTTP events."""

import asyncio
import logging
from typing import Any

import httpx
from slack_bolt.async_app import AsyncApp

from app.config import Settings
from app.db import SessionLocal
from app.security import get_cipher
from app.slack.bot import SlackBot
from app.slack.links import SlackIdentity

log = logging.getLogger(__name__)

REMINDER_SECONDS = 30


def build(settings: Settings, claude: Any, http: httpx.AsyncClient) -> tuple[AsyncApp, SlackBot]:
    app = AsyncApp(
        token=settings.slack_bot_token,
        # Socket Mode needs no signing secret; HTTP mode verifies every request with it.
        signing_secret=settings.slack_signing_secret or "unused-in-socket-mode",
    )
    bot = SlackBot(settings, SessionLocal, get_cipher(), claude, app.client, http)

    @app.event("message")
    async def on_message(event: dict, context: Any) -> None:
        # Only plain messages in a DM with the bot; skip edits, joins and bot posts.
        if event.get("channel_type") != "im" or event.get("subtype") or event.get("bot_id"):
            return
        who = SlackIdentity(context.team_id or event.get("team", ""), event["user"])
        await bot.on_message(who, event["channel"], event.get("text", ""))

    @app.event("app_mention")
    async def on_mention(event: dict, say: Any) -> None:
        await say(
            text="I keep calendar details private, so send me a direct message instead.",
            thread_ts=event.get("ts"),
        )

    @app.action("confirm_action")
    @app.action("cancel_action")
    @app.action("dismiss_reminder")
    async def on_button(ack: Any, body: dict, action: dict) -> None:
        await ack()
        who = SlackIdentity(body["team"]["id"], body["user"]["id"])
        await bot.on_action(
            who,
            body["container"]["channel_id"],
            body["container"]["message_ts"],
            action["action_id"],
            action["value"],
        )

    @app.action("connect_google")
    async def on_connect(ack: Any) -> None:
        await ack()  # it's a link button; the browser does the rest

    return app, bot


async def reminder_loop(bot: SlackBot) -> None:
    while True:
        try:
            await bot.deliver_reminders()
        except Exception:
            log.exception("slack reminder delivery failed")
        await asyncio.sleep(REMINDER_SECONDS)
