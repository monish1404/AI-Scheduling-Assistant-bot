from datetime import time

from sqlalchemy import JSON, ForeignKey, Integer, Time
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Preferences(Base):
    """How the user likes to schedule. A user without a row gets the defaults."""

    __tablename__ = "user_preferences"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    work_start: Mapped[time] = mapped_column(Time, default=time(9, 0))
    work_end: Mapped[time] = mapped_column(Time, default=time(18, 0))
    # Python weekday numbers: Monday is 0, Sunday is 6.
    work_days: Mapped[list[int]] = mapped_column(JSON, default=lambda: [0, 1, 2, 3, 4])
    buffer_minutes: Mapped[int] = mapped_column(Integer, default=0)
    default_duration_minutes: Mapped[int] = mapped_column(Integer, default=30)
    # In-app reminder this many minutes before each event; None turns them off.
    # (No column default: an explicit None must stay None. Defaults live in PreferencesData.)
    reminder_minutes: Mapped[int | None] = mapped_column(Integer)
