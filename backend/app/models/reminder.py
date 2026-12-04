from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Reminder(Base):
    """An in-app reminder. kind "event" is made by the background sync for an upcoming
    calendar event; kind "note" is one the user asked for in chat ("remind me to...")."""

    __tablename__ = "reminders"
    __table_args__ = (UniqueConstraint("user_id", "event_id", "event_start"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    text: Mapped[str] = mapped_column(String(300))
    remind_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    event_id: Mapped[str | None] = mapped_column(String(255))
    event_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When it was sent to the user's Slack DM (only for users who connected Slack).
    slack_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
