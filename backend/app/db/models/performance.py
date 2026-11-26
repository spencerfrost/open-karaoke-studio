# backend/app/db/models/performance.py
"""
Performance history model - one row per song that was sung.

A row is written when a song reaches FINISHED_FRACTION of its length, or when
the next song replaces it, whichever comes first. Only the first sets
finished_at: "sung" (history, the recap, play counts) means finished, while the
rotation's "has sung tonight" counts any row.
"""

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import relationship

from app.utils.clock import utc_now

from .base import Base


class PerformanceHistory(Base):
    """Records each karaoke performance (song + singer + session + time)."""

    __tablename__ = "performance_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    song_id = Column(
        String,
        ForeignKey("songs.id", ondelete="SET NULL"),
        nullable=True,
    )
    singer_name = Column(String, nullable=False)
    session_id = Column(
        String(4),
        ForeignKey("karaoke_sessions.session_id", ondelete="SET NULL"),
        nullable=True,
    )
    performer_id = Column(
        Integer, ForeignKey("session_performers.id", ondelete="SET NULL"), nullable=True
    )
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    performed_at = Column(DateTime, default=utc_now, nullable=False)
    # When it reached FINISHED_FRACTION of its length. Null when the next song
    # replaced it before that.
    finished_at = Column(DateTime, nullable=True)

    song = relationship("DbSong")
    session = relationship("KaraokeSession")
    performer = relationship("SessionPerformer")
    user = relationship("User")
