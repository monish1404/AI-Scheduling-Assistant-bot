from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class WatchedEvent(Base):
    """What a meeting looked like the last time the background job checked it, so the
    next pass can tell what changed: a guest declined, someone moved or cancelled it."""

    __tablename__ = "watched_events"
    __table_args__ = (UniqueConstraint("user_id", "event_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    event_id: Mapped[str] = mapped_column(String(255))
    summary: Mapped[str] = mapped_column(String(300))
    start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    organized_by_me: Mapped[bool]
    # Guest email -> RSVP (needsAction, accepted, declined, tentative), the user excluded.
    responses: Mapped[dict] = mapped_column(JSON, default=dict)
    # Set once the user has been told some guests haven't replied.
    nudged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
