"""
Lyrics options - every copy of a song's lyrics we found, kept so people can switch.
"""

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, deferred, mapped_column

from .base import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class LyricsOption(Base):
    """One copy of a song's lyrics from one source, with what we measured about it.

    Every candidate a search finds is kept, not just the one shown: its
    confidence is updated as each step learns something (found, then timed
    against the vocals), the best one is shown, and people can switch to
    another while the song plays (see services/lyrics_options.py).

    `songs.lyrics_option_id` names the one on screen; the song's lyrics
    columns hold its text and timing.
    """

    __tablename__ = "song_lyrics_options"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    song_id: Mapped[str] = mapped_column(
        String, ForeignKey("songs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # "youtube_music", "lrclib", "musixmatch", "netease", "megalobiz",
    # "genius", "stored" (lyrics the song had before options existed),
    # "transcript" (AI transcript of the recording), "person" (pasted or
    # picked from search).
    source: Mapped[str] = mapped_column(String, nullable=False)
    # Who the source got it from ("LyricFind", "Musixmatch") or its id there
    # (an LRCLIB record id).
    provider: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # "synced" (LRC line times) or "plain"
    kind: Mapped[str] = mapped_column(String, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # lyrics_words_key(): the same words from two sources share it.
    words_key: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    # The track length the source lists, in seconds, when it gives one.
    listed_duration: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # Looked up by the song's own video, not by a title search.
    matched_video: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # "found": not timed yet; "timed": lined up with the vocals;
    # "untimed": couldn't be lined up; "dropped": failed a found-step check
    # (drop_reason says which); "rejected": someone said these words are
    # wrong.
    status: Mapped[str] = mapped_column(String, nullable=False, default="found")
    drop_reason: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # JSON: each signal that went into the confidence and what it added.
    signals: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # JSON: {"found": payload|None, "shifted": payload|None, "shift", "gain"}.
    # A payload is a word_synced_lyrics payload plus "lrc", the text it times.
    timing: Mapped[Optional[str]] = deferred(mapped_column(Text, nullable=True))

    found_at: Mapped[datetime] = mapped_column(DateTime, default=_now, nullable=False)
    timed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class LyricsOptionPick(Base):
    """Someone switched a song to another lyrics option.

    Every switch says the one before was wrong, which over time shows which
    sources and signals to trust.
    """

    __tablename__ = "lyrics_option_picks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    song_id: Mapped[str] = mapped_column(
        String, ForeignKey("songs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    from_option_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    to_option_id: Mapped[int] = mapped_column(Integer, nullable=False)
    # "next" (quick switch), "panel_words", "panel_timing", "dropdown", "undo"
    via: Mapped[str] = mapped_column(String, nullable=False)
    # "found" or "shifted": which timing of the option was put on screen.
    timing: Mapped[str] = mapped_column(String, nullable=False, default="found")
    user_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    session_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now, nullable=False)
