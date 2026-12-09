"""The scheduling agent: a Claude tool-use loop over the user's calendar.

The loop is written out by hand (rather than using the SDK's beta tool runner) because
every turn is persisted to Postgres as it happens, the caller needs to know which
calendar-changing tools ran, and the reply is streamed to the browser as it's written.
"""

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import anthropic

from app.agent.prompts import SYSTEM_PROMPT
from app.agent.tools import TOOL_DEFINITIONS, WRITE_TOOLS, CalendarTools, ToolError
from app.services.preferences import PreferencesData

log = logging.getLogger(__name__)

# Server-side refusal fallback: if a safety classifier declines, the API retries on a
# suitable model inside the same call instead of returning an empty refusal.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# A thinking block is only valid while everything sent before it (system prompt,
# tools, earlier messages) is unchanged. Saved conversations outlive a deploy that
# edits the prompt or a tool, so drop such stale blocks instead of failing with a 400.
THINKING_BINDING_BETA = "thinking-binding-controls-2026-08-01"
THINKING = {"type": "adaptive", "block_binding": {"prefix_mismatch_behavior": "drop_block"}}


class MessagesClient(Protocol):
    """The slice of AsyncAnthropic the agent uses; tests pass a scripted fake."""

    @property
    def beta(self) -> Any: ...


@dataclass
class ToolCall:
    name: str
    input: dict[str, Any]
    ok: bool
    proposed: bool = False  # a write that now waits for the user's confirmation


@dataclass
class AgentResult:
    reply: str
    new_messages: list[dict[str, Any]]
    tool_calls: list[ToolCall] = field(default_factory=list)

    @property
    def calendar_changed(self) -> bool:
        return any(c.ok and c.name in WRITE_TOOLS and not c.proposed for c in self.tool_calls)


def context_line(now: datetime, tz: str, prefs: PreferencesData | None = None) -> str:
    local = now.astimezone(ZoneInfo(tz))
    line = f"[Context: it is {local:%A %Y-%m-%d %H:%M} in the user's time zone {tz}."
    if prefs is not None:
        line += f" Preferences: {prefs.describe()}."
    return line + "]"


def _to_dict(block: Any) -> dict[str, Any]:
    # Keep blocks exactly as the API returned them, so they can be replayed unchanged.
    return block if isinstance(block, dict) else block.model_dump(mode="json", exclude_none=True)


def _text_of(content: list[dict[str, Any]]) -> str:
    return "\n\n".join(b["text"] for b in content if b.get("type") == "text" and b.get("text"))


class SchedulingAgent:
    def __init__(
        self,
        client: MessagesClient,
        tools: CalendarTools,
        model: str,
        effort: str = "medium",
        max_steps: int = 8,
    ) -> None:
        self.client = client
        self.tools = tools
        self.model = model
        self.effort = effort
        self.max_steps = max_steps

    async def respond(
        self, history: list[dict[str, Any]], user_text: str, now: datetime
    ) -> AgentResult:
        """Run one user turn to completion. Returns the reply and the turns to persist."""
        result: AgentResult | None = None
        async for event in self.stream(history, user_text, now):
            if event["type"] == "done":
                result = event["result"]
        assert result is not None
        return result

    async def stream(
        self, history: list[dict[str, Any]], user_text: str, now: datetime
    ) -> AsyncIterator[dict[str, Any]]:
        """Run one user turn, yielding events as they happen:

        - {"type": "text", "text": ...}: a piece of Claude's reply, as it is written
        - {"type": "tool", "name": ..., "ok": ...}: a tool finished
        - {"type": "done", "result": AgentResult}: always last
        """
        user_turn = {
            "role": "user",
            "content": [
                {"type": "text", "text": context_line(now, self.tools.tz, self.tools.prefs)},
                {"type": "text", "text": user_text},
            ],
        }
        new: list[dict[str, Any]] = [user_turn]
        calls: list[ToolCall] = []

        def done(reply: str) -> dict[str, Any]:
            return {"type": "done", "result": AgentResult(reply, new, calls)}

        for _ in range(self.max_steps):
            async with self.client.beta.messages.stream(
                model=self.model,
                max_tokens=16000,
                system=SYSTEM_PROMPT,
                tools=TOOL_DEFINITIONS,
                messages=history + new,
                thinking=THINKING,
                output_config={"effort": self.effort},
                betas=[FALLBACK_BETA, THINKING_BINDING_BETA],
                fallbacks="default",
                # Cache the stable prefix (tools + system + earlier turns) between calls.
                cache_control={"type": "ephemeral"},
            ) as stream:
                async for event in stream:
                    if event.type == "text":
                        yield {"type": "text", "text": event.text}
                response = await stream.get_final_message()
            content = [_to_dict(b) for b in response.content]
            new.append({"role": "assistant", "content": content})

            if response.stop_reason == "refusal":
                yield done(
                    "Sorry, I can't help with that one. I can look up, book, move or "
                    "cancel events on your calendar, and set reminders."
                )
                return
            if response.stop_reason == "pause_turn":
                continue
            if response.stop_reason != "tool_use":
                reply = _text_of(content)
                if response.stop_reason == "max_tokens" and not reply:
                    reply = "Sorry, that answer ran too long. Could you narrow the request?"
                yield done(reply)
                return

            results = []
            for block in content:
                if block.get("type") != "tool_use":
                    continue
                name, args = block["name"], block.get("input") or {}
                try:
                    output, ok = await self.tools.run(name, args, block["id"]), True
                except ToolError as exc:
                    output, ok = f"Error: {exc}", False
                log.info("tool %s ok=%s", name, ok)
                proposed = ok and name in WRITE_TOOLS and self.tools.proposer is not None
                calls.append(ToolCall(name, args, ok, proposed))
                yield {"type": "tool", "name": name, "ok": ok}
                result: dict[str, Any] = {
                    "type": "tool_result",
                    "tool_use_id": block["id"],
                    "content": output,
                }
                if not ok:
                    result["is_error"] = True
                results.append(result)
            # All results for one assistant turn go back in a single user message.
            new.append({"role": "user", "content": results})

        yield done("Sorry, I got stuck working that out. Could you try rephrasing?")


def make_client(api_key: str) -> anthropic.AsyncAnthropic:
    # Empty key -> let the SDK resolve ANTHROPIC_API_KEY or an `ant auth login` profile.
    return anthropic.AsyncAnthropic(api_key=api_key) if api_key else anthropic.AsyncAnthropic()
