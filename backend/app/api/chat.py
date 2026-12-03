from datetime import UTC, datetime
from typing import Annotated, Any

import anthropic
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.agent.agent import SchedulingAgent
from app.agent.tools import CalendarTools
from app.db import SessionDep
from app.deps import CalendarDep, CurrentUser, SettingsDep, get_anthropic
from app.models import Conversation, Message

router = APIRouter(tags=["chat"])


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: int | None = None


class ToolCallOut(BaseModel):
    name: str
    ok: bool


class ChatOut(BaseModel):
    conversation_id: int
    reply: str
    tool_calls: list[ToolCallOut]
    calendar_changed: bool


class ConversationOut(BaseModel):
    id: int
    title: str
    updated_at: datetime


class DisplayMessage(BaseModel):
    role: str
    text: str


async def _own_conversation(session, user_id: int, conversation_id: int) -> Conversation:
    conv = await session.get(Conversation, conversation_id)
    if conv is None or conv.user_id != user_id:
        raise HTTPException(404, "Conversation not found")
    return conv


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

    history = [{"role": m.role, "content": m.content} for m in conv.messages]
    agent = SchedulingAgent(
        client,
        CalendarTools(calendar, user.timezone),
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
        calendar_changed=result.calendar_changed,
    )


@router.get("/conversations")
async def list_conversations(user: CurrentUser, session: SessionDep) -> list[ConversationOut]:
    rows = await session.scalars(
        select(Conversation)
        .where(Conversation.user_id == user.id)
        .order_by(Conversation.updated_at.desc())
        .limit(50)
    )
    return [ConversationOut(id=c.id, title=c.title, updated_at=c.updated_at) for c in rows]


@router.get("/conversations/{conversation_id}/messages")
async def conversation_messages(
    conversation_id: int, user: CurrentUser, session: SessionDep
) -> list[DisplayMessage]:
    """The chat as the user saw it: their messages and the assistant's text replies."""
    conv = await _own_conversation(session, user.id, conversation_id)
    out: list[DisplayMessage] = []
    for m in conv.messages:
        texts = [b.get("text", "") for b in m.content if b.get("type") == "text"]
        if m.role == "user":
            texts = [t for t in texts if not t.startswith("[Context:")]
        text = "\n\n".join(t for t in texts if t)
        if text:
            out.append(DisplayMessage(role=m.role, text=text))
    return out


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: int, user: CurrentUser, session: SessionDep):
    conv = await _own_conversation(session, user.id, conversation_id)
    await session.delete(conv)
    await session.commit()
