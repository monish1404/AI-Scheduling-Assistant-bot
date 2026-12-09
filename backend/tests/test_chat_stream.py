"""POST /api/chat/stream: the same turn as /api/chat, sent as server-sent events."""

import json

import anthropic
import httpx
import respx

from app.api.chat import _claude_error
from app.deps import get_anthropic
from app.main import app
from tests.fake_claude import FakeClaude, text, tool_use
from tests.google_fakes import mock_google, sign_in


def parse_sse(body: str) -> list[tuple[str, dict]]:
    out = []
    for chunk in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in chunk.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


async def stream_chat(client, payload: dict) -> list[tuple[str, dict]]:
    async with client.stream("POST", "/api/chat/stream", json=payload) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        body = "".join([chunk async for chunk in resp.aiter_text()])
    return parse_sse(body)


@respx.mock
async def test_stream_sends_text_tools_then_done_and_saves_the_turn(client):
    mock_google(respx.mock)
    await sign_in(client)
    respx.post("https://www.googleapis.com/calendar/v3/freeBusy").mock(
        return_value=httpx.Response(200, json={"calendars": {"primary": {"busy": []}}})
    )
    fake = FakeClaude(
        (
            "tool_use",
            [
                tool_use(
                    "t1",
                    "find_free_slots",
                    {"start": "2026-12-08T09:00:00", "end": "2026-12-08T12:00:00"},
                )
            ],
        ),
        ("end_turn", [text("You're free from 9 AM.")]),
    )
    app.dependency_overrides[get_anthropic] = lambda: fake
    try:
        events = await stream_chat(client, {"message": "am I free tuesday morning?"})
    finally:
        app.dependency_overrides.pop(get_anthropic, None)

    kinds = [k for k, _ in events]
    assert kinds == ["tool", "text", "text", "done"]
    assert events[0][1] == {"name": "find_free_slots", "ok": True}
    assert "".join(d["text"] for k, d in events if k == "text") == "You're free from 9 AM."
    done = events[-1][1]
    assert done["reply"] == "You're free from 9 AM."
    assert done["tool_calls"] == [{"name": "find_free_slots", "ok": True}]

    # The turn was saved like a normal /chat turn.
    msgs = (await client.get(f"/api/conversations/{done['conversation_id']}/messages")).json()
    assert [m["role"] for m in msgs] == ["user", "assistant"]


class Broken:
    def __init__(self):
        self.beta = self

    @property
    def messages(self):
        return self

    def stream(self, **kwargs):
        request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        raise anthropic.RateLimitError(
            "slow down", response=httpx.Response(429, request=request), body=None
        )


@respx.mock
async def test_stream_reports_claude_errors_and_saves_nothing(client):
    mock_google(respx.mock)
    await sign_in(client)
    app.dependency_overrides[get_anthropic] = lambda: Broken()
    try:
        events = await stream_chat(client, {"message": "hello"})
        plain = await client.post("/api/chat", json={"message": "hello"})
    finally:
        app.dependency_overrides.pop(get_anthropic, None)

    assert events == [
        ("error", {"detail": "Claude is rate limited; try again shortly", "status": 429})
    ]
    assert plain.status_code == 429
    assert (await client.get("/api/conversations")).json() == []


@respx.mock
async def test_stream_unknown_conversation_is_404(client):
    mock_google(respx.mock)
    await sign_in(client)
    resp = await client.post("/api/chat/stream", json={"message": "hi", "conversation_id": 42})
    assert resp.status_code == 404


def _status_error(status: int, message: str) -> anthropic.APIStatusError:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(status, request=request)
    body = {"type": "error", "error": {"type": "invalid_request_error", "message": message}}
    return anthropic.BadRequestError(message, response=response, body=body)


def test_claude_error_includes_claudes_reason():
    err = _claude_error(_status_error(400, "messages: roles must alternate"))
    assert err.status_code == 502
    assert "roles must alternate" in err.detail


def test_claude_error_explains_an_empty_credit_balance():
    err = _claude_error(_status_error(400, "Your credit balance is too low to access the API."))
    assert err.status_code == 402
    assert "credit" in err.detail
