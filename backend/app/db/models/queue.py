"""
Karaoke queue item SQLAlchemy model.
"""

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import relationship

from app.utils.clock import utc_now

from .base import Base


class KaraokeQueueItem(Base):
    """Model representing an item in the karaoke queue."""

    __tablename__ = "karaoke_queue"
    id = Column(Integer, primary_key=True, autoincrement=True)
    singer_name = Column(String, nullable=False)
    song_id = Column(String, ForeignKey("songs.id"), nullable=False)
    position = Column(Integer, nullable=False)
    session_id = Column(
        String(4), ForeignKey("karaoke_sessions.session_id"), nullable=False
    )
    performer_id = Column(
        Integer, ForeignKey("session_performers.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime, default=utc_now, nullable=False)
    # The history row this song wrote when it finished, so replacing it with
    # the next song doesn't write a second one.
    performance_history_id = Column(
        Integer,
        ForeignKey("performance_history.id", ondelete="SET NULL"),
        nullable=True,
    )
    song = relationship("DbSong", back_populates="queue_items")
    session = relationship(
        "KaraokeSession", back_populates="queue_items", foreign_keys=[session_id]
    )
    performer = relationship("SessionPerformer")
