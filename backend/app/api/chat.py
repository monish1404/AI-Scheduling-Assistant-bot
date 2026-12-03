from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import anthropic
from fastapi import APIRouter, Depends, HTTPException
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


@router.post("/chat")
async def chat(
    body: ChatIn,
    user: CurrentUser,
    session: SessionDep,
    calendar: CalendarDep,
    settings: SettingsDep,
    client: Annotated[Any, Depends(get_anthropic)],
) -> ChatOut:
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
        await session.execute(
            update(PendingAction)
            .where(PendingAction.conversation_id == conv.id, PendingAction.status == "pending")
            .values(status="superseded", resolved_at=datetime.now(UTC))
        )
        for earlier in proposed:
            earlier.status = "superseded"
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
    try:
        result = await agent.respond(history, body.message, datetime.now(UTC))
    except anthropic.AuthenticationError as exc:
        raise HTTPException(503, "Claude API key is missing or invalid") from exc
    except anthropic.RateLimitError as exc:
        raise HTTPException(429, "Claude is rate limited; try again shortly") from exc
    except anthropic.APIStatusError as exc:
        raise HTTPException(502, f"Claude API error ({exc.status_code})") from exc
    except anthropic.APIConnectionError as exc:
        raise HTTPException(502, "Could not reach the Claude API") from exc

    seq = len(conv.messages)
    for i, turn in enumerate(result.new_messages):
        session.add(
            Message(
                conversation_id=conv.id, seq=seq + i, role=turn["role"], content=turn["content"]
            )
        )
    conv.updated_at = datetime.now(UTC)
    await session.commit()

    return ChatOut(
        conversation_id=conv.id,
        reply=result.reply,
        tool_calls=[ToolCallOut(name=c.name, ok=c.ok) for c in result.tool_calls],
        actions=[to_action_out(a) for a in proposed if a.status == "pending"],
        calendar_changed=result.calendar_changed,
    )


# ---- Confirm / cancel ------------------------------------------------------------------


async def _pending_action(session: AsyncSession, user_id: int, action_id: int) -> PendingAction:
    action = await session.get(PendingAction, action_id)
    if action is None or action.user_id != user_id:
        raise HTTPException(404, "Action not found")
    if action.status != "pending":
        raise HTTPException(409, f"This action is already {action.status}")
    return action


@router.post("/actions/{action_id}/confirm")
async def confirm_action(
    action_id: int, user: CurrentUser, session: SessionDep, calendar: CalendarDep
) -> ActionResultOut:
    action = await _pending_action(session, user.id, action_id)
    conv = await _own_conversation(session, user.id, action.conversation_id)
    tools = CalendarTools(calendar, user.timezone, own_email=user.email)
    try:
        outcome = await tools.execute(action.tool, action.input)
    except ToolError as exc:
        action.status, action.result = "failed", {"error": str(exc)}
        message = f"Couldn't do that: {exc}"
        await _append_turn(
            session, conv, "user", f"[Action {action.id} confirmed but failed: {exc}]"
        )
    else:
        action.status, action.result = "confirmed", outcome
        message = _describe(action.tool, action.preview)
        await _append_turn(
            session, conv, "user", f"[Action {action.id} confirmed by the user: {message}]"
        )
    action.resolved_at = datetime.now(UTC)
    await session.commit()
    return ActionResultOut(
        action=to_action_out(action),
        message=message,
        calendar_changed=action.status == "confirmed",
    )


@router.post("/actions/{action_id}/cancel")
async def cancel_action(action_id: int, user: CurrentUser, session: SessionDep) -> ActionResultOut:
    action = await _pending_action(session, user.id, action_id)
    conv = await _own_conversation(session, user.id, action.conversation_id)
    action.status, action.resolved_at = "cancelled", datetime.now(UTC)
    await _append_turn(session, conv, "user", f"[Action {action.id} cancelled by the user.]")
    await session.commit()
    return ActionResultOut(
        action=to_action_out(action), message="Cancelled. Nothing changed.", calendar_changed=False
    )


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
