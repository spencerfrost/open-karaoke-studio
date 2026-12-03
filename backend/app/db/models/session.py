"""
Session management models for Open Karaoke Studio.
"""

import secrets
import string
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, List, Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, true
from sqlalchemy.orm import Mapped, backref, mapped_column, relationship

from app.utils.clock import utc_now

from .base import Base

if TYPE_CHECKING:
    from .performer import SessionPerformer
    from .queue import KaraokeQueueItem
    from .song import DbSong


class KaraokeSession(Base):
    """Model for karaoke sessions."""

    __tablename__ = "karaoke_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(4), unique=True, nullable=False)
    display_code: Mapped[str] = mapped_column(String(4), unique=True, nullable=False)
    host_device_id: Mapped[str] = mapped_column(String(64), nullable=False)
    host_user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # "append" (today's insert-order behaviour) or "rotation" (round-robin over
    # the circle of performers). Rotation is the default - append is the escape
    # hatch.
    queue_order_mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default="rotation"
    )
    # Whose turn is next - the only source of truth for it. Null means "the
    # lowest active seat". `use_alter` because session_performers already points
    # back at this table; the two FKs form a cycle.
    turn_performer_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey(
            "session_performers.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_karaoke_sessions_turn_performer_id",
        ),
        nullable=True,
    )
    # A one-off "this song is next" from Bump. Takes precedence over the pointer
    # for one turn and is cleared when that song starts.
    bumped_item_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey(
            "karaoke_queue.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_karaoke_sessions_bumped_item_id",
        ),
        nullable=True,
    )

    # Relationship to session devices
    devices: Mapped[List["SessionDevice"]] = relationship(
        "SessionDevice", back_populates="session", cascade="all, delete-orphan"
    )

    # Relationship to queue items
    queue_items: Mapped[List["KaraokeQueueItem"]] = relationship(
        "KaraokeQueueItem",
        back_populates="session",
        cascade="all, delete-orphan",
        foreign_keys="KaraokeQueueItem.session_id",
    )

    # Relationship to playback state
    playback_state: Mapped[Optional["SessionPlaybackState"]] = relationship(
        "SessionPlaybackState",
        back_populates="session",
        cascade="all, delete-orphan",
        uselist=False,
    )

    # Relationship to roster entries
    performers: Mapped[List["SessionPerformer"]] = relationship(
        "SessionPerformer",
        back_populates="session",
        cascade="all, delete-orphan",
        foreign_keys="SessionPerformer.session_id",
    )

    @classmethod
    def generate_session_id(cls) -> str:
        """Generate a unique session ID."""
        return secrets.token_urlsafe(24)

    @classmethod
    def generate_display_code(cls, db_session) -> str:
        """Generate a 4-character display code unused by any session, active or retired.

        Retired sessions keep their row, and display_code is UNIQUE, so a code is only free
        once `purge_stale_sessions` has removed the row holding it - checking active
        sessions alone would hand back a code that then fails on insert.
        """
        # Use only uppercase letters for simplicity and readability
        chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

        # Keep trying until we find an unused code
        max_attempts = 100  # Prevent infinite loop, though 26^4 = 456,976 possibilities make this unlikely
        for _ in range(max_attempts):
            code = "".join(secrets.choice(chars) for _ in range(4))

            existing = db_session.query(cls).filter(cls.display_code == code).first()

            if not existing:
                return code

        # If we somehow exhaust all possibilities (extremely unlikely), raise an error
        raise RuntimeError("Unable to generate unique display code - all codes in use")

    @classmethod
    def create_new_session(
        cls,
        db_session,
        host_device_id: str,
        duration_hours: float = 24,
        queue_order_mode: Optional[str] = None,
    ) -> "KaraokeSession":
        """Create a new karaoke session with unique display code.

        `queue_order_mode` is only applied when given, so callers that don't care
        keep the column's "rotation" default.
        """
        display_code = cls.generate_display_code(db_session)
        session = cls(
            session_id=display_code,  # Use display_code as session_id for simplicity
            display_code=display_code,
            host_device_id=host_device_id,
            expires_at=utc_now() + timedelta(hours=duration_hours),
        )
        if queue_order_mode is not None:
            session.queue_order_mode = queue_order_mode
        return session

    def is_expired(self) -> bool:
        """Check if the session has expired."""
        return utc_now() > self.expires_at

    def get_active_devices(self) -> List["SessionDevice"]:
        """Get all active devices in this session."""
        return [device for device in self.devices if device.is_active]

    def get_device_count(self) -> int:
        """Get the count of active devices in this session."""
        return len(self.get_active_devices())


class SessionDevice(Base):
    """Model for devices connected to a session."""

    __tablename__ = "session_devices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String(4), ForeignKey("karaoke_sessions.session_id"), nullable=False
    )
    device_id: Mapped[str] = mapped_column(String(64), nullable=False)
    device_type: Mapped[str] = mapped_column(String(20), nullable=False)
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    user_agent: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    display_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    # Relationship to session
    session: Mapped["KaraokeSession"] = relationship(
        "KaraokeSession", back_populates="devices"
    )

    DEVICE_TYPES = ["stage", "performer", "controller"]

    def __init__(self, **kwargs):
        """Initialize session device with validation."""
        device_type = kwargs.get("device_type")
        if device_type and device_type not in self.DEVICE_TYPES:
            raise ValueError(f"Invalid device type: {device_type}")
        super().__init__(**kwargs)


class SessionPlaybackState(Base):
    """Persisted playback state for a karaoke session."""

    __tablename__ = "session_playback_states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey("karaoke_sessions.session_id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    current_queue_item_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("karaoke_queue.id", ondelete="SET NULL"),
        nullable=True,
    )
    current_song_id: Mapped[Optional[str]] = mapped_column(
        String,
        ForeignKey("songs.id", ondelete="SET NULL"),
        nullable=True,
    )
    is_playing: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    current_time: Mapped[float] = mapped_column(nullable=False, default=0.0)
    duration: Mapped[float] = mapped_column(nullable=False, default=0.0)
    is_ready: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Whether the loaded song has played at all: set by the first play after it
    # reported ready. A song that never starts (its audio failed to load, or it
    # was skipped during the count) gives its turn back and leaves no history.
    # True with nothing loaded, so a state that predates /play counts as played.
    started: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    # The pointer before and after /play recorded the loaded song's turn, so a
    # song that never starts can put it back (see turn_service.give_back_turn).
    turn_before_play_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("session_performers.id", ondelete="SET NULL"),
        nullable=True,
    )
    turn_after_play_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("session_performers.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=utc_now,
        onupdate=utc_now,
    )

    session: Mapped["KaraokeSession"] = relationship(
        "KaraokeSession", back_populates="playback_state"
    )
    current_queue_item: Mapped[Optional["KaraokeQueueItem"]] = relationship(
        "KaraokeQueueItem",
        foreign_keys=[current_queue_item_id],
    )
    current_song: Mapped[Optional["DbSong"]] = relationship(
        "DbSong",
        foreign_keys=[current_song_id],
    )
