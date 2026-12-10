import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import anthropic
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.agent import SchedulingAgent
from app.agent.tools import CalendarTools, ToolError
from app.db import SessionDep
from app.deps import CalendarDep, CurrentUser, SettingsDep, get_anthropic
from app.models import Conversation, Message, PendingAction
from app.services.preferences import load_preferences
from app.services.reminders import DbAssistantStore

log = logging.getLogger(__name__)

router = APIRouter(tags=["chat"])


# ---- Schemas ---------------------------------------------------------------------------


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: int | None = None


class ToolCallOut(BaseModel):
    name: str
    ok: bool


class ActionOut(BaseModel):
    id: int
    tool: str
    status: str
    preview: dict[str, Any]
    result: dict[str, Any] | None = None


class ChatOut(BaseModel):
    conversation_id: int
    reply: str
    tool_calls: list[ToolCallOut]
    actions: list[ActionOut]
    calendar_changed: bool


class ConversationOut(BaseModel):
    id: int
    title: str
    updated_at: datetime


class DisplayItem(BaseModel):
    role: Literal["user", "assistant", "action"]
    text: str = ""
    action: ActionOut | None = None


class ActionResultOut(BaseModel):
    action: ActionOut
    message: str
    calendar_changed: bool


def to_action_out(a: PendingAction) -> ActionOut:
    return ActionOut(id=a.id, tool=a.tool, status=a.status, preview=a.preview, result=a.result)


# ---- Helpers ---------------------------------------------------------------------------


async def _own_conversation(
    session: AsyncSession, user_id: int, conversation_id: int
) -> Conversation:
    conv = await session.get(Conversation, conversation_id)
    if conv is None or conv.user_id != user_id:
        raise HTTPException(404, "Conversation not found")
    return conv


async def _append_turn(session: AsyncSession, conv: Conversation, role: str, text: str) -> None:
    """Append-only: a note in the transcript so Claude sees what happened to a card."""
    session.add(
        Message(
            conversation_id=conv.id,
            seq=len(conv.messages),
            role=role,
            content=[{"type": "text", "text": text}],
        )
    )
    conv.updated_at = datetime.now(UTC)


def _describe(tool: str, preview: dict[str, Any]) -> str:
    title = preview.get("summary") or preview.get("current", {}).get("summary") or "the event"
    return {
        "create_event": f'Created "{title}".',
        "update_event": f'Updated "{title}".',
        "delete_event": f'Cancelled "{title}".',
    }[tool]


# ---- Chat ------------------------------------------------------------------------------


class ChatError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _api_message(exc: anthropic.APIStatusError) -> str:
    """Claude's own explanation, e.g. "Your credit balance is too low ..."."""
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error") if isinstance(body.get("error"), dict) else {}
    return str(error.get("message") or body.get("message") or "no details")[:300]


def _claude_error(exc: anthropic.APIError) -> ChatError:
    if isinstance(exc, anthropic.AuthenticationError):
        return ChatError(503, "Claude API key is missing or invalid")
    if isinstance(exc, anthropic.RateLimitError):
        return ChatError(429, "Claude is rate limited; try again shortly")
    if isinstance(exc, anthropic.APIStatusError):
        detail = _api_message(exc)
        log.warning("Claude API error %s: %s", exc.status_code, detail)
        if "credit balance" in detail.lower():
            return ChatError(
                402, "Your Claude credit has run out. Add credit at console.anthropic.com."
            )
        return ChatError(502, f"Claude API error ({exc.status_code}): {detail}")
    return ChatError(502, "Could not reach the Claude API")


async def run_chat(
    body: ChatIn,
    user: Any,
    session: AsyncSession,
    calendar: Any,
    settings: Any,
    client: Any,
) -> AsyncIterator[dict[str, Any]]:
    """One chat turn as a series of events (text, tool), ending with the ChatOut.

    Shared by POST /chat (which waits for the end) and POST /chat/stream (which
    forwards each event to the browser as it happens). Nothing is saved unless the
    turn completes. Raises ChatError.
    """
    if body.conversation_id is not None:
        conv = await _own_conversation(session, user.id, body.conversation_id)
    else:
        title = body.message.strip().splitlines()[0][:80]
        conv = Conversation(user_id=user.id, title=title, messages=[])
        session.add(conv)
        await session.flush()

    proposed: list[PendingAction] = []

    async def propose(tool: str, args: dict, preview: dict, tool_use_id: str) -> int:
        # A new proposal replaces any card the user hasn't answered yet.
        # Only cards still pending: one that is being confirmed (running) or already
        # answered keeps its status. "fetch" updates in-memory objects only for the rows
        # the UPDATE actually changed.
        await session.execute(
            update(PendingAction)
            .where(PendingAction.conversation_id == conv.id, PendingAction.status == "pending")
            .values(status="superseded", resolved_at=datetime.now(UTC))
            .execution_options(synchronize_session="fetch")
        )
        action = PendingAction(
            conversation_id=conv.id,
            user_id=user.id,
            tool_use_id=tool_use_id,
            tool=tool,
            input=args,
            preview=preview,
            status="pending",
        )
        session.add(action)
        await session.flush()
        proposed.append(action)
        return action.id

    history = [{"role": m.role, "content": m.content} for m in conv.messages]
    agent = SchedulingAgent(
        client,
        CalendarTools(
            calendar,
            user.timezone,
            proposer=propose,
            prefs=load_preferences(user),
            store=DbAssistantStore(session, user),
            own_email=user.email,
        ),
        model=settings.anthropic_model,
        effort=settings.anthropic_effort,
        max_steps=settings.agent_max_steps,
    )
    result = None
    try:
        async for event in agent.stream(history, body.message, datetime.now(UTC)):
            if event["type"] == "done":
                result = event["result"]
            else:
                yield event
    except anthropic.APIError as exc:
        await session.rollback()
        raise _claude_error(exc) from exc
    assert result is not None

    seq = len(conv.messages)
    for i, turn in enumerate(result.new_messages):
        session.add(
            Message(
                conversation_id=conv.id, seq=seq + i, role=turn["role"], content=turn["content"]
            )
        )
    conv.updated_at = datetime.now(UTC)
    await session.commit()

    out = ChatOut(
        conversation_id=conv.id,
        reply=result.reply,
        tool_calls=[ToolCallOut(name=c.name, ok=c.ok) for c in result.tool_calls],
        actions=[to_action_out(a) for a in proposed if a.status == "pending"],
        calendar_changed=result.calendar_changed,
    )
    yield {"type": "done", "result": out}


ClaudeDep = Annotated[Any, Depends(get_anthropic)]


@router.post("/chat")
async def chat(
    body: ChatIn,
    user: CurrentUser,
    session: SessionDep,
    calendar: CalendarDep,
    settings: SettingsDep,
    client: ClaudeDep,
) -> ChatOut:
    try:
        async for event in run_chat(body, user, session, calendar, settings, client):
            if event["type"] == "done":
                return event["result"]
    except ChatError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    raise HTTPException(500, "The assistant stopped without a reply")


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@router.post("/chat/stream")
async def chat_stream(
    body: ChatIn,
    user: CurrentUser,
    session: SessionDep,
    calendar: CalendarDep,
    settings: SettingsDep,
    client: ClaudeDep,
) -> StreamingResponse:
    """Same as POST /chat, as server-sent events: `text` (a piece of the reply),
    `tool` (a tool finished), then `done` (the full ChatOut) or `error` ({detail})."""
    if body.conversation_id is not None:
        # Fail fast with a normal 404 before the stream starts.
        await _own_conversation(session, user.id, body.conversation_id)

    async def events() -> AsyncIterator[str]:
        try:
            async for event in run_chat(body, user, session, calendar, settings, client):
                if event["type"] == "done":
                    yield _sse("done", event["result"].model_dump(mode="json"))
                else:
                    yield _sse(event["type"], {k: v for k, v in event.items() if k != "type"})
        except ChatError as exc:
            yield _sse("error", {"detail": exc.detail, "status": exc.status_code})
        except ToolError as exc:  # not expected: the agent turns these into tool results
            yield _sse("error", {"detail": str(exc), "status": 500})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---- Confirm / cancel ------------------------------------------------------------------


async def _claim(
    session: AsyncSession, action: PendingAction, user_id: int, new_status: str
) -> bool:
    """Move the action out of "pending" in one conditional UPDATE and commit it.

    The database lets only one request do this, so two presses (double-click, two tabs,
    web and Slack) can't both run the calendar change. Returns False if another request
    got there first; `action` is then refreshed to show its current status.
    """
    values: dict[str, Any] = {"status": new_status}
    if new_status != "running":
        values["resolved_at"] = datetime.now(UTC)
    claimed = await session.execute(
        update(PendingAction)
        .where(
            PendingAction.id == action.id,
            PendingAction.user_id == user_id,
            PendingAction.status == "pending",
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(action)
    return claimed.rowcount == 1


async def resolve_action(
    session: AsyncSession, user: Any, calendar: Any, action_id: int, confirm: bool
) -> ActionResultOut:
    """Confirm (carry out) or cancel a proposed change. Shared by the web app and Slack.

    Raises ChatError 404 if it isn't the user's, 409 if it was already answered or another
    request is carrying it out.
    """
    action = await session.get(PendingAction, action_id)
    if action is None or action.user_id != user.id:
        raise ChatError(404, "Action not found")
    conv = await _own_conversation(session, user.id, action.conversation_id)

    if not await _claim(session, action, user.id, "running" if confirm else "cancelled"):
        raise ChatError(409, f"This action is already {action.status}")

    if not confirm:
        await _append_turn(session, conv, "user", f"[Action {action.id} cancelled by the user.]")
        await session.commit()
        return ActionResultOut(
            action=to_action_out(action),
            message="Cancelled. Nothing changed.",
            calendar_changed=False,
        )

    # The action is now "running" and committed: no other request can start it. From here
    # it ends as confirmed or failed, never pending again, because a Google call that
    # raised unexpectedly may still have changed the calendar.
    tools = CalendarTools(calendar, user.timezone, own_email=user.email)
    try:
        outcome = await tools.execute(action.tool, action.input)
    except ToolError as exc:
        status, result = "failed", {"error": str(exc)}
        message = f"Couldn't do that: {exc}"
        note = f"[Action {action.id} confirmed but failed: {exc}]"
    except Exception:
        log.exception("Action %s raised unexpectedly while running", action.id)
        status, result = "failed", {"error": "unexpected error", "uncertain": True}
        message = (
            "Something went wrong, and I can't tell whether your calendar changed. "
            "Check your calendar before trying again."
        )
        note = (
            f"[Action {action.id} confirmed but hit an unexpected error; "
            "it may or may not have happened.]"
        )
    else:
        status, result = "confirmed", outcome
        message = _describe(action.tool, action.preview)
        note = f"[Action {action.id} confirmed by the user: {message}]"

    try:
        action.status, action.result = status, result
        action.resolved_at = datetime.now(UTC)
        await _append_turn(session, conv, "user", note)
        await session.commit()
    except Exception:
        # The session may be unusable (e.g. the database dropped). Record the outcome in a
        # fresh transaction, still only from "running", so the card doesn't stay stuck.
        log.exception("Couldn't save the outcome of action %s", action.id)
        await session.rollback()
        await session.execute(
            update(PendingAction)
            .where(PendingAction.id == action.id, PendingAction.status == "running")
            .values(status=status, result=result, resolved_at=datetime.now(UTC))
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        await session.refresh(action)

    return ActionResultOut(
        action=to_action_out(action),
        message=message,
        calendar_changed=action.status == "confirmed",
    )


@router.post("/actions/{action_id}/confirm")
async def confirm_action(
    action_id: int, user: CurrentUser, session: SessionDep, calendar: CalendarDep
) -> ActionResultOut:
    try:
        return await resolve_action(session, user, calendar, action_id, confirm=True)
    except ChatError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@router.post("/actions/{action_id}/cancel")
async def cancel_action(action_id: int, user: CurrentUser, session: SessionDep) -> ActionResultOut:
    try:
        return await resolve_action(session, user, None, action_id, confirm=False)
    except ChatError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


# ---- History ---------------------------------------------------------------------------


@router.get("/conversations")
async def list_conversations(user: CurrentUser, session: SessionDep) -> list[ConversationOut]:
    rows = await session.scalars(
        select(Conversation)
        .where(Conversation.user_id == user.id)
        .order_by(Conversation.updated_at.desc())
        .limit(50)
    )
    return [ConversationOut(id=c.id, title=c.title, updated_at=c.updated_at) for c in rows]


@router.get("/conversations/{conversation_id}/messages", response_model_exclude_none=True)
async def conversation_messages(
    conversation_id: int, user: CurrentUser, session: SessionDep
) -> list[DisplayItem]:
    """The chat as the user saw it: messages, assistant replies, and confirmation cards."""
    conv = await _own_conversation(session, user.id, conversation_id)
    actions = {
        a.tool_use_id: a
        for a in await session.scalars(
            select(PendingAction).where(PendingAction.conversation_id == conv.id)
        )
    }
    out: list[DisplayItem] = []
    for m in conv.messages:
        texts = [b.get("text", "") for b in m.content if b.get("type") == "text"]
        if m.role == "user":
            # Hide the context line and the card notes; the cards show their own status.
            texts = [t for t in texts if not t.startswith(("[Context:", "[Action "))]
        text = "\n\n".join(t for t in texts if t)
        if text:
            out.append(DisplayItem(role=m.role, text=text))
        for b in m.content:
            action = actions.get(b.get("id", "")) if b.get("type") == "tool_use" else None
            if action is not None and action.status != "superseded":
                out.append(DisplayItem(role="action", action=to_action_out(action)))
    return out


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: int, user: CurrentUser, session: SessionDep):
    conv = await _own_conversation(session, user.id, conversation_id)
    await session.delete(conv)
    await session.commit()
