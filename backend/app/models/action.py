from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class PendingAction(Base):
    """A calendar change Claude proposed, waiting for the user to confirm or cancel.

    Claude never writes to the calendar directly: create/update/delete tool calls are
    validated, previewed (with conflicts) and stored here, and only run when the user
    presses the button on the card in the chat.
    """

    __tablename__ = "pending_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    tool_use_id: Mapped[str] = mapped_column(String(64))
    tool: Mapped[str] = mapped_column(String(32))  # create_event | update_event | delete_event
    input: Mapped[dict[str, Any]] = mapped_column(JSON)
    preview: Mapped[dict[str, Any]] = mapped_column(JSON)
    # pending -> running -> confirmed | failed   (Book it / Save change / Cancel event)
    # pending -> cancelled | superseded           (Cancel button / a newer card)
    # Leaving "pending" is one conditional UPDATE (see app.api.chat._claim), so only one
    # request can start an action. "running" never goes back to pending: if the server
    # dies mid-call, the action stays running and the user asks again in chat.
    status: Mapped[str] = mapped_column(String(16), default="pending")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
