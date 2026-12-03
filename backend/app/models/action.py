from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class PendingAction(Base):
    """A calendar change Claude proposed, waiting for the user to confirm or cancel.

    Claude never writes to the calendar directly: create/update/delete tool calls are
    validated, previewed (with conflicts) and stored here, and only run when the user
    presses Confirm on the card in the chat.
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
    # pending -> confirmed | cancelled | failed | superseded
    status: Mapped[str] = mapped_column(String(16), default="pending")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
