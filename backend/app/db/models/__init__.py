"""
Database models package exports
"""

# Import all models so they can be imported from the package
from .album import DbAlbum
from .artist import DbArtist, DbArtistAlias
from .base import UNKNOWN_ARTIST, Base
from .batch_run import BatchRun
from .break_check import BreakCheck
from .host_settings import HostSettings
from .job import DbJob, Job, JobStatus, JobStep
from .lyrics_feedback import LyricsFeedback
from .lyrics_line_fix import LyricsLineFix
from .lyrics_option import LyricsOption, LyricsOptionPick
from .lyrics_report import LyricsReport
from .performance import PerformanceHistory
from .performer import SessionPerformer
from .queue import KaraokeQueueItem
from .session import KaraokeSession, SessionDevice, SessionPlaybackState
from .song import DbSong
from .song_artist import DbSongArtist
from .user import User

# Make all models available when importing from this package
__all__ = [
    "DbAlbum",
    "DbArtist",
    "DbArtistAlias",
    "Base",
    "BatchRun",
    "UNKNOWN_ARTIST",
    "DbJob",
    "Job",
    "JobStatus",
    "JobStep",
    "HostSettings",
    "KaraokeSession",
    "KaraokeQueueItem",
    "BreakCheck",
    "LyricsFeedback",
    "LyricsLineFix",
    "LyricsOption",
    "LyricsOptionPick",
    "LyricsReport",
    "PerformanceHistory",
    "SessionPerformer",
    "SessionDevice",
    "SessionPlaybackState",
    "DbSong",
    "DbSongArtist",
    "User",
]
