"""Confirm/cancel under concurrency: each request gets its own AsyncSession (and so its own
database connection and transaction), and the Google call is a controlled stand-in that
waits on a gate, so two requests really overlap while the first is talking to Google."""

import asyncio

import httpx
import pytest
import respx
from sqlalchemy import select

from app.agent.tools import CalendarTools, ToolError
from app.api.chat import ChatError, resolve_action
from app.db import SessionLocal
from app.deps import get_anthropic
from app.main import app
from app.models import Message, PendingAction, User
from app.services.google_calendar import API
from tests.fake_claude import FakeClaude, text, tool_use
from tests.google_fakes import mock_google, sign_in
from tests.test_chat_api import CREATE, _propose, proposing_fake


class GatedGoogle:
    """Replaces CalendarTools.execute: counts calls and holds each one until released."""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls = 0
        self.started = asyncio.Event()
        self.gate = asyncio.Event()
        self.error = error

    async def execute(self, tools, name, raw_input):
        self.calls += 1
        self.started.set()
        await asyncio.wait_for(self.gate.wait(), 5)  # never hang the suite
        if self.error:
            raise self.error
        return {"event_id": "e9", "summary": raw_input["summary"]}


@pytest.fixture
def google(monkeypatch):
    fake = GatedGoogle()
    monkeypatch.setattr(CalendarTools, "execute", lambda self, n, i: fake.execute(self, n, i))
    yield fake
    fake.gate.set()


@pytest.fixture
async def proposal(client):
    """A signed-in user with one pending create_event card. Yields (user_id, action_id)."""
    with respx.mock:
        mock_google(respx.mock)
        await sign_in(client)
        out = await _propose(client, proposing_fake())
    app.dependency_overrides.pop(get_anthropic, None)
    async with SessionLocal() as s:
        user_id = (await s.scalars(select(User.id))).one()
    yield user_id, out["actions"][0]["id"], out["conversation_id"]


async def press(user_id: int, action_id: int, confirm: bool):
    """One button press, in its own session and transaction."""
    async with SessionLocal() as session:
        user = await session.get(User, user_id)
        return await resolve_action(session, user, None, action_id, confirm=confirm)


async def status_of(action_id: int) -> PendingAction:
    async with SessionLocal() as s:
        return await s.get(PendingAction, action_id)


async def first_done(*tasks):
    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED, timeout=5)
    assert done, "neither request finished while Google was held"
    return done


async def test_two_simultaneous_confirmations_call_google_once(proposal, google):
    user_id, action_id, _ = proposal
    a = asyncio.create_task(press(user_id, action_id, True))
    b = asyncio.create_task(press(user_id, action_id, True))

    await asyncio.wait_for(google.started.wait(), 5)
    [loser] = await first_done(a, b)  # the other press finishes while Google is held
    google.gate.set()
    results = await asyncio.gather(a, b, return_exceptions=True)

    assert google.calls == 1
    errors = [r for r in results if isinstance(r, ChatError)]
    oks = [r for r in results if not isinstance(r, Exception)]
    assert len(errors) == 1 and len(oks) == 1
    assert errors[0].status_code == 409 and errors[0] is loser.exception()
    assert errors[0].detail == "This action is already running"
    assert oks[0].action.status == "confirmed"
    assert (await status_of(action_id)).status == "confirmed"


async def test_simultaneous_confirm_and_cancel_only_one_wins(proposal, google):
    user_id, action_id, _ = proposal
    google.gate.set()  # let Google answer at once; the race is purely in the database
    results = await asyncio.gather(
        press(user_id, action_id, True), press(user_id, action_id, False), return_exceptions=True
    )
    errors = [r for r in results if isinstance(r, ChatError)]
    [winner] = [r for r in results if not isinstance(r, Exception)]
    assert len(errors) == 1 and errors[0].status_code == 409

    final = (await status_of(action_id)).status
    assert final == winner.action.status
    if final == "confirmed":
        assert google.calls == 1
    else:
        assert final == "cancelled" and google.calls == 0


async def test_cancel_while_confirm_is_running_is_refused(proposal, google):
    user_id, action_id, _ = proposal
    confirm = asyncio.create_task(press(user_id, action_id, True))
    await asyncio.wait_for(google.started.wait(), 5)

    with pytest.raises(ChatError) as exc:
        await press(user_id, action_id, False)
    assert exc.value.status_code == 409
    assert (await status_of(action_id)).status == "running"

    google.gate.set()
    assert (await confirm).action.status == "confirmed"


async def test_repeated_confirmation_returns_http_409(client, proposal, google):
    user_id, action_id, _ = proposal
    first = asyncio.create_task(press(user_id, action_id, True))
    await asyncio.wait_for(google.started.wait(), 5)

    while_running = await client.post(f"/api/actions/{action_id}/confirm")
    assert while_running.status_code == 409
    assert while_running.json()["detail"] == "This action is already running"

    google.gate.set()
    await first
    after = await client.post(f"/api/actions/{action_id}/confirm")
    assert after.status_code == 409
    assert after.json()["detail"] == "This action is already confirmed"
    assert google.calls == 1


async def test_new_proposal_does_not_supersede_a_running_action(client, proposal, google):
    user_id, action_id, cid = proposal
    confirm = asyncio.create_task(press(user_id, action_id, True))
    await asyncio.wait_for(google.started.wait(), 5)

    later = {**CREATE, "start": "2026-12-08T16:00:00", "end": "2026-12-08T16:30:00"}
    app.dependency_overrides[get_anthropic] = lambda: FakeClaude(
        ("tool_use", [tool_use("t2", "create_event", later)]),
        ("end_turn", [text("Drafted 4 PM too.")]),
    )
    try:
        with respx.mock:
            mock_google(respx.mock)
            respx.get(f"{API}/calendars/primary/events").mock(
                return_value=httpx.Response(200, json={"items": []})
            )
            out = (
                await client.post("/api/chat", json={"message": "and 4pm", "conversation_id": cid})
            ).json()
    finally:
        app.dependency_overrides.pop(get_anthropic, None)

    [new] = out["actions"]
    assert new["id"] != action_id and new["status"] == "pending"
    assert (await status_of(action_id)).status == "running"  # not superseded

    google.gate.set()
    assert (await confirm).action.status == "confirmed"
    assert (await status_of(action_id)).status == "confirmed"
    assert (await status_of(new["id"])).status == "pending"


async def test_google_error_records_failed(proposal, google):
    user_id, action_id, _ = proposal
    google.error = ToolError("Google Calendar said no")
    google.gate.set()

    out = await press(user_id, action_id, True)
    assert out.action.status == "failed" and out.calendar_changed is False
    assert out.message == "Couldn't do that: Google Calendar said no"
    row = await status_of(action_id)
    assert row.status == "failed" and row.result == {"error": "Google Calendar said no"}


async def test_unexpected_error_is_failed_and_uncertain_never_pending(proposal, google):
    user_id, action_id, cid = proposal
    google.error = RuntimeError("connection reset mid-request")
    google.gate.set()

    out = await press(user_id, action_id, True)
    assert out.action.status == "failed"
    assert "can't tell whether your calendar changed" in out.message
    row = await status_of(action_id)
    assert row.status == "failed" and row.result == {"error": "unexpected error", "uncertain": True}
    assert row.resolved_at is not None

    async with SessionLocal() as s:
        notes = (await s.scalars(select(Message).where(Message.conversation_id == cid))).all()
    assert "may or may not have happened" in notes[-1].content[0]["text"]

    with pytest.raises(ChatError) as exc:  # and it can't be pressed again
        await press(user_id, action_id, True)
    assert exc.value.status_code == 409 and google.calls == 1
