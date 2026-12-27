"""Lyrics responses: alignment, options, reports, line fixes, feedback."""

from typing import Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict

from app.schemas.base import ApiModel, stored
from app.services.lyrics_analysis import AnalysisResult
from app.services.lyrics_offset import OffsetAnalysisResult

LyricsKind = Literal["synced", "plain"]
LyricsTiming = Literal["found", "shifted"]
LyricsReportKind = Literal["words", "timing"]
LyricsReportOutcome = stored("replaced", "retimed", "transcribed", "unchanged")
LineFixAlignStatus = stored("pending", "aligned", "failed", "no_timing")
LyricsRating = Literal["spot_on", "a_bit_off", "way_off"]


class LyricsSearchResult(BaseModel):
    """One lyrics copy from LRCLIB or syncedlyrics, passed on as it came."""

    id: Union[int, str, None] = None
    name: Optional[str] = None
    trackName: Optional[str] = None
    artistName: Optional[str] = None
    albumName: Optional[str] = None
    duration: Optional[float] = None
    instrumental: Optional[bool] = None
    plainLyrics: Optional[str] = None
    syncedLyrics: Optional[str] = None
    source: Optional[str] = None

    model_config = ConfigDict(extra="allow")


class SongLyricsResponse(ApiModel):
    plainLyrics: Optional[str] = None
    syncedLyrics: Optional[str] = None


class SongLyricsStateResponse(SongLyricsResponse):
    hasAlignment: bool


class AnalysisAppliedResponse(ApiModel):
    analysis: AnalysisResult
    message: str


class OffsetAppliedResponse(ApiModel):
    analysis: OffsetAnalysisResult
    message: str


# ---------------------------------------------------------------------------
# Word timing. Stored as JSON on the song and read back as it was written, so
# fields a song may not have are left out of the response, not sent as null
# (the route sets response_model_exclude_unset).
# ---------------------------------------------------------------------------


class WordTimestamp(BaseModel):
    """One sung word. Times are in seconds."""

    word: str
    start: float
    end: float
    score: Optional[float] = None
    line_index: int
    """The LRC line it came from."""
    guess: Optional[bool] = None
    """The AI's own word, where the lyrics page had none."""

    model_config = ConfigDict(extra="allow", use_attribute_docstrings=True)


class InstrumentalInterval(ApiModel):
    """An instrumental break, in seconds."""

    start: float
    end: float
    duration: float
    lead_in_start: float
    next_line_index: int
    confidence: float
    source: str


class WordAlignment(BaseModel):
    words: List[WordTimestamp]
    instrumental_intervals: List[InstrumentalInterval] = []
    """Missing from the oldest timings."""
    language: Optional[str] = None
    aligned_at: Optional[str] = None
    word_count: Optional[int] = None
    line_count: Optional[int] = None
    mean_score: Optional[float] = None
    lyrics_source: Optional[str] = None
    """Where the lyrics came from ("lrclib:1", "asr:whisperx")."""
    lyrics_source_type: Optional[str] = None
    lyrics_attempt: Optional[int] = None

    model_config = ConfigDict(extra="allow", use_attribute_docstrings=True)


class WordAlignmentResponse(ApiModel):
    alignment: Optional[WordAlignment] = None
    """Null until the song has word timing."""


class AlignmentQueuedResponse(ApiModel):
    jobId: str
    taskId: Optional[str] = None
    songId: str
    status: str
    dispatched: bool
    """False when a run for the song was already going."""
    includeRemote: bool
    source: Optional[LyricsKind] = None
    language: Optional[str] = None
    message: str


class AlignmentRunResponse(ApiModel):
    state: Literal["queued", "working", "done", "failed", "unknown"]
    outcome: Optional[str] = None
    """The task's own status, once it ended."""
    taskId: str
    """The run to ask about next: a newer one if it replaced this one."""


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------


class LyricsReportResponse(ApiModel):
    id: int
    songId: str
    title: Optional[str] = None
    artist: Optional[str] = None
    kind: LyricsReportKind
    reportCount: int
    reporterName: Optional[str] = None
    createdAt: Optional[str] = None
    lastReportedAt: Optional[str] = None
    outcome: Optional[LyricsReportOutcome] = None
    """What the automatic fix did; null while it's still running."""
    resolved: bool
    lyricsSource: Optional[str] = None
    """Where the word timings on screen came from ("lrclib:1", "asr:whisperx")."""
    lyricsHandPicked: bool
    canRestore: bool
    """The lyrics from before the report were kept, so they can be put back."""


class LyricsReportedResponse(ApiModel):
    report: LyricsReportResponse
    alignment: Optional[AlignmentQueuedResponse] = None


class LyricsReportUndoneResponse(ApiModel):
    restored: bool
    alignment: Optional[AlignmentQueuedResponse] = None


# ---------------------------------------------------------------------------
# Line fixes
# ---------------------------------------------------------------------------


class LyricsLineFixResponse(ApiModel):
    id: int
    songId: str
    oldText: str
    """The lines before anyone fixed them, "\\n"-joined."""
    newText: str
    """The lines as fixed, "\\n"-joined: may be more or fewer."""
    lineStart: Optional[float] = None
    """The first line's LRC time when it was last fixed, in seconds."""
    fixedBy: Optional[str] = None
    createdAt: Optional[str] = None
    updatedAt: Optional[str] = None
    alignStatus: LineFixAlignStatus
    """How timing the fix's new words went: "pending" while it runs (they sit
    on the time of the words they replaced meanwhile), "aligned" straight away
    when every word was already sung there, "no_timing" when the song has no
    word timing to patch (or no vocals to listen to)."""
    shown: bool
    """False when the lyrics no longer show the fix: its lines are gone or
    were changed."""


class LostLineFixResponse(LyricsLineFixResponse):
    songTitle: Optional[str] = None
    songArtist: Optional[str] = None


class LineFixSavedResponse(ApiModel):
    fix: Optional[LyricsLineFixResponse] = None
    """Null when the lines were typed back to their first text and the fix
    removed."""
    firstLine: int
    """The changed lines as they read now, from this LRC line on."""
    lines: List[str]


class LineFixUndoneResponse(ApiModel):
    restored: bool
    songId: Optional[str] = None


# ---------------------------------------------------------------------------
# Feedback
# ---------------------------------------------------------------------------


class LyricsFeedbackAnswerResponse(ApiModel):
    queueItemId: int
    rating: LyricsRating


class SongLyricsFeedbackResponse(ApiModel):
    """Every answer about one song."""

    songId: str
    title: Optional[str] = None
    artist: Optional[str] = None
    spotOn: int
    """Answers about the lyrics and word timings the song shows now."""
    aBitOff: int
    wayOff: int
    earlier: int
    """Answers about lyrics or timings that have since been replaced."""
    plays: int
    lastAnsweredAt: Optional[str] = None
    lyricsSource: Optional[str] = None
    """Where the word timings on screen came from ("lrclib:1", "asr:whisperx")."""
    lyricsHandPicked: bool


# ---------------------------------------------------------------------------
# Options and library-wide numbers
# ---------------------------------------------------------------------------


class LyricsOptionResponse(ApiModel):
    """A copy of the song's lyrics that could go on screen."""

    id: int
    label: str
    """ "YouTube Music", "LRCLIB", "Written by AI"..."""
    source: str
    provider: Optional[str] = None
    """Who the source got it from ("LyricFind") or its id there."""
    kind: LyricsKind
    status: str
    dropReason: Optional[str] = None
    confidence: float
    wordsKey: Optional[str] = None
    """The same words from two sources share it."""
    matchedVideo: bool
    isCurrent: bool
    shownTiming: Optional[LyricsTiming] = None
    """On the current option: which of its timings is on screen."""
    timed: bool
    """Lined up with the vocals already, so it shows at once when picked."""
    lrc: Optional[str] = None
    """LRC to show (timed, or the source's own line times); null for plain."""
    shiftedLrc: Optional[str] = None
    """The same LRC moved by a whole-song shift that lined it up better."""
    shift: Optional[float] = None
    plain: Optional[str] = None


class LyricsOptionUsedResponse(ApiModel):
    option: LyricsOptionResponse
    previousOptionId: Optional[int] = None
    previousTiming: LyricsTiming
    timingQueued: bool
    """The option had no timing yet; it's being timed in the background."""


class NoOtherLyricsOptionResponse(ApiModel):
    none: Literal[True]


class LyricsRedoResponse(ApiModel):
    songId: str
    queued: bool


class BatchAlignStatusResponse(ApiModel):
    total: int
    withVocals: int
    aligned: int
    needsAlignment: int
    noLyrics: int
    repair: int
    repairReasons: Dict[str, int]
