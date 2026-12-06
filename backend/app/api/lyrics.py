"""
FastAPI router for lyrics endpoints.
"""

import json
import logging
from datetime import datetime, timezone
from typing import List, Literal, Optional, cast

from anyio import from_thread
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.dependencies import (
    RequesterContext,
    ensure_session_access,
    get_current_user,
    get_db,
    require_admin,
    require_host,
    require_host_or_session_member,
)
from app.db.models import DbSong, KaraokeQueueItem, LyricsLineFix, User
from app.exceptions import ServiceError
from app.jobs.lyrics_dispatch import enqueue_song_alignment, realign_hand_picked_lyrics
from app.limiter import limiter
from app.repositories.lyrics_feedback_repository import (
    LyricsFeedbackRepository,
    LyricsRating,
)
from app.repositories.lyrics_line_fix_repository import LyricsLineFixRepository
from app.repositories.lyrics_report_repository import LyricsReportRepository
from app.repositories.song_repository import SongRepository
from app.services.file_service import FileService
from app.services.lyrics_analysis import analyze_lyrics
from app.services.lyrics_language import whisper_language_codes
from app.services.lyrics_line_fix_service import (
    LineFixError,
    queue_line_timing,
    save_line_fix,
    undo_line_fix,
)
from app.services.lyrics_line_fixes import fixes_shown
from app.services.lyrics_offset import analyze_global_offset, shift_lrc_timestamps
from app.services.lyrics_option_service import (
    OptionNotUsable,
    capture_current_option,
    list_options,
    next_option_id,
    use_option,
)
from app.services.lyrics_origin import mark_lyrics_not_transcript
from app.services.lyrics_service import LyricsService
from app.services.syncedlyrics_service import SyncedLyricsService
from app.ws.lyrics import broadcast_lyrics_changed

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/lyrics", tags=["lyrics"])

# Each alignment is a GPU job, and any account can ask for one.
ALIGN_RATE_LIMIT = "10/minute"


class LyricsResult(BaseModel):
    """Individual lyrics result from LRCLIB."""

    id: Optional[int] = None
    name: Optional[str] = None
    trackName: Optional[str] = None
    artistName: Optional[str] = None
    albumName: Optional[str] = None
    duration: Optional[float] = None
    instrumental: Optional[bool] = None
    plainLyrics: Optional[str] = None
    syncedLyrics: Optional[str] = None

    model_config = ConfigDict(extra="allow")


def _validate_alignment_source(source: Optional[str]) -> Optional[str]:
    if source not in (None, "plain", "synced"):
        raise HTTPException(
            status_code=400, detail="source must be 'plain' or 'synced'"
        )
    return source


def _validate_song_and_vocals(song_id: str, db: Session):
    song = SongRepository(db).fetch(song_id)
    if not song:
        raise HTTPException(status_code=404, detail=f"Song not found: {song_id}")

    file_service = FileService()
    vocals_path = file_service.get_vocals_path(song_id, ".mp3")
    if not vocals_path.exists():
        raise HTTPException(
            status_code=422,
            detail=f"No vocals.mp3 found for song {song_id}. Run audio separation first.",
        )

    return song


def _validate_db_alignment_request(song, source: Optional[str]) -> None:
    if source == "plain" and not song.plain_lyrics:
        raise HTTPException(
            status_code=404, detail=f"No plain lyrics for song: {song.id}"
        )
    if source == "synced" and not song.synced_lyrics:
        raise HTTPException(
            status_code=404, detail=f"No synced lyrics for song: {song.id}"
        )
    if source is None and not (song.plain_lyrics or song.synced_lyrics):
        raise HTTPException(
            status_code=404, detail=f"No synced or plain lyrics for song: {song.id}"
        )


@router.get(
    "/languages",
    response_model=List[str],
    dependencies=[Depends(require_host_or_session_member)],
)
def list_lyrics_languages():
    """Language codes a song can be set to: every language Whisper knows."""
    return whisper_language_codes()


# ============================================================================
# Lyrics search endpoints (external providers — no DB writes)
# ============================================================================


@router.get(
    "/search",
    response_model=List[dict],
    dependencies=[Depends(require_host_or_session_member)],
)
@limiter.limit("20/minute")
def search_lyrics(
    request: Request,
    track_name: str = Query(..., min_length=1, description="Song title (required)"),
    artist_name: str = Query(..., min_length=1, description="Artist name (required)"),
    album_name: Optional[str] = Query(None, description="Album name (optional)"),
):
    """Search for lyrics via LRCLIB."""
    try:
        lyrics_service = LyricsService()
        query_parts = [artist_name, track_name]
        if album_name:
            query_parts.append(album_name)
        query = " ".join(query_parts)
        results = lyrics_service.search_lyrics(query)
        logger.info("Found %s lyrics results for query: %s", len(results), query)
        return results
    except ServiceError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except ConnectionError as e:
        logger.error("Lyrics connection error: %s", e)
        raise HTTPException(
            status_code=503, detail=f"Failed to connect to lyrics service: {e}"
        )
    except TimeoutError as e:
        logger.error("Lyrics timeout error: %s", e)
        raise HTTPException(
            status_code=504, detail=f"Lyrics service request timed out: {e}"
        )
    except Exception as e:
        logger.error("Unexpected lyrics search error: %s", e, exc_info=True)
        raise HTTPException(
            status_code=500, detail=f"Unexpected error during lyrics search: {e}"
        )


@router.get(
    "/search-synced",
    response_model=List[dict],
    dependencies=[Depends(require_host_or_session_member)],
)
@limiter.limit("20/minute")
def search_lyrics_synced(
    request: Request,
    track_name: str = Query(..., min_length=1, description="Song title (required)"),
    artist_name: str = Query(..., min_length=1, description="Artist name (required)"),
    album_name: Optional[str] = Query(None, description="Album name (optional)"),
):
    """Search for lyrics via syncedlyrics library."""
    try:
        service = SyncedLyricsService()
        params = {"track_name": track_name, "artist_name": artist_name}
        if album_name:
            params["album_name"] = album_name
        results = service.search_lyrics_structured(params)
        logger.info(
            "Found %s syncedlyrics results for: %s - %s",
            len(results),
            artist_name,
            track_name,
        )
        return results
    except ServiceError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        logger.error("Unexpected syncedlyrics search error: %s", e, exc_info=True)
        raise HTTPException(
            status_code=500, detail=f"Unexpected error during syncedlyrics search: {e}"
        )


# ============================================================================
# Song lyrics CRUD
# ============================================================================


@router.get(
    "/songs/{song_id}",
    response_model=dict,
    dependencies=[Depends(require_host_or_session_member)],
)
def get_song_lyrics(song_id: str, db: Session = Depends(get_db)):
    """Get the current lyrics for a song (plain, synced, and whether alignment exists)."""
    song = SongRepository(db).fetch(song_id)
    if not song:
        raise HTTPException(status_code=404, detail=f"Song not found: {song_id}")
    return {
        "plainLyrics": song.plain_lyrics,
        "syncedLyrics": song.synced_lyrics,
        "hasAlignment": song.word_synced_lyrics is not None,
    }


@router.post("/songs/{song_id}", response_model=dict, status_code=200)
def update_song_lyrics(
    song_id: str,
    type: str = Query(..., description="Lyrics type: 'plain' or 'synced'"),
    db: Session = Depends(get_db),
    body: dict = None,
    current_user: User = Depends(get_current_user),
):
    """Update plain or synced lyrics for a song."""
    if type not in ("plain", "synced"):
        raise HTTPException(status_code=400, detail="type must be 'plain' or 'synced'")
    song = SongRepository(db).fetch(song_id)
    if not song:
        raise HTTPException(status_code=404, detail=f"Song not found: {song_id}")
    if body is None:
        raise HTTPException(
            status_code=422, detail="Request body required with 'content' field"
        )
    content = body.get("content")
    if type == "plain":
        song.plain_lyrics = content or None
    else:
        song.synced_lyrics = content or None
    song.word_synced_lyrics = None
    # A person chose these lyrics: automatic runs now only time them.
    song.lyrics_hand_picked_at = datetime.now(timezone.utc)
    mark_lyrics_not_transcript(song)
    db.commit()
    # Kept among the song's lyrics options, so switching away and back finds it.
    capture_current_option(db, song)
    db.commit()
    realign_hand_picked_lyrics(song)
    return {"plainLyrics": song.plain_lyrics, "syncedLyrics": song.synced_lyrics}


@router.delete("/songs/{song_id}/{type}", status_code=204)
def clear_song_lyrics(
    song_id: str,
    type: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Clear plain, synced, or word_synced lyrics for a song."""
    if type not in ("plain", "synced", "word_synced"):
        raise HTTPException(
            status_code=400, detail="type must be 'plain', 'synced', or 'word_synced'"
        )
    song = SongRepository(db).fetch(song_id)
    if not song:
        raise HTTPException(status_code=404, detail=f"Song not found: {song_id}")
    if type == "plain":
        song.plain_lyrics = None
        song.word_synced_lyrics = None
    elif type == "synced":
        song.synced_lyrics = None
        song.word_synced_lyrics = None
    else:
        song.word_synced_lyrics = None
    if not song.plain_lyrics and not song.synced_lyrics:
        mark_lyrics_not_transcript(song)
    db.commit()


# ============================================================================
# Lyrics analysis endpoints
# ============================================================================


@router.get(
    "/songs/{song_id}/analyze",
    response_model=dict,
    dependencies=[Depends(require_host_or_session_member)],
)
def analyze_song_lyrics(
    song_id: str,
    min_confidence: float = Query(0.3, ge=0.0, le=1.0),
    db: Session = Depends(get_db),
):
    """Analyze synced lyrics for section breaks. Read-only — no side effects."""
    song = SongRepository(db).fetch(song_id)
    if not song:
        raise HTTPException(status_code=404, detail=f"Song not found: {song_id}")
    if not song.synced_lyrics:
        raise HTTPException(
            status_code=404, detail=f"No synced lyrics for song: {song_id}"
        )
    return analyze_lyrics(song.synced_lyrics, min_confidence=min_confidence)


@router.post("/songs/{song_id}/analyze/apply", response_model=dict, status_code=200)
def apply_analysis(
    song_id: str,
    min_confidence: float = Query(0.3, ge=0.0, le=1.0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Run section-break analysis and apply the result directly to synced_lyrics."""
    song = SongRepository(db).fetch(song_id)
    if not song:
        raise HTTPException(status_code=404, detail=f"Song not found: {song_id}")
    if not song.synced_lyrics:
        raise HTTPException(
            status_code=404, detail=f"No synced lyrics for song: {song_id}"
        )

    result = analyze_lyrics(song.synced_lyrics, min_confidence=min_confidence)
    if not result["candidates"]:
        return {"analysis": result, "message": "No candidates found — lyrics unchanged"}

    song.synced_lyrics = result["modified_lrc"]
    song.word_synced_lyrics = None
    db.commit()
    return {
        "analysis": result,
        "message": f"Applied {len(result['candidates'])} section breaks to synced lyrics",
    }


# ============================================================================
# Lyrics offset analysis endpoints
# ============================================================================


@router.get(
    "/songs/{song_id}/analyze/offset",
    response_model=dict,
    dependencies=[Depends(require_host_or_session_member)],
)
def analyze_song_offset(song_id: str, db: Session = Depends(get_db)):
    """Analyze global LRC timestamp offset against the vocals audio. Read-only."""
    song = SongRepository(db).fetch(song_id)
    if not song:
        raise HTTPException(status_code=404, detail=f"Song not found: {song_id}")
    if not song.synced_lyrics:
        raise HTTPException(
            status_code=404, detail=f"No synced lyrics for song: {song_id}"
        )

    file_service = FileService()
    vocals_path = file_service.get_vocals_path(song_id, ".mp3")
    if not vocals_path.exists():
        raise HTTPException(
            status_code=422,
            detail=f"No vocals.mp3 found for song {song_id}. Run audio separation first.",
        )
    return analyze_global_offset(song.synced_lyrics, vocals_path)


@router.post(
    "/songs/{song_id}/analyze/offset/apply", response_model=dict, status_code=200
)
def apply_offset_correction(
    song_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Compute global offset and apply the corrected timestamps directly to synced_lyrics."""
    song = SongRepository(db).fetch(song_id)
    if not song:
        raise HTTPException(status_code=404, detail=f"Song not found: {song_id}")
    if not song.synced_lyrics:
        raise HTTPException(
            status_code=404, detail=f"No synced lyrics for song: {song_id}"
        )

    file_service = FileService()
    vocals_path = file_service.get_vocals_path(song_id, ".mp3")
    if not vocals_path.exists():
        raise HTTPException(
            status_code=422,
            detail=f"No vocals.mp3 found for song {song_id}. Run audio separation first.",
        )

    result = analyze_global_offset(song.synced_lyrics, vocals_path)
    if result["estimated_offset"] is None:
        return {
            "analysis": result,
            "message": "Could not estimate offset — insufficient anchor measurements. Lyrics unchanged.",
        }

    song.synced_lyrics = shift_lrc_timestamps(
        song.synced_lyrics, -result["estimated_offset"]
    )
    song.word_synced_lyrics = None
    db.commit()
    return {
        "analysis": result,
        "message": f"Offset {result['estimated_offset']:+.3f}s applied (confidence={result['confidence']}). Synced lyrics updated.",
    }


# ============================================================================
# Word-level alignment endpoints
# ============================================================================


@router.get(
    "/songs/{song_id}/alignment",
    response_model=dict,
    dependencies=[Depends(require_host_or_session_member)],
)
def get_song_alignment(song_id: str, db: Session = Depends(get_db)):
    """Return stored word-level alignment data for this song."""
    song = SongRepository(db).fetch(song_id)
    if not song:
        raise HTTPException(status_code=404, detail=f"Song not found: {song_id}")

    if not song.word_synced_lyrics:
        return {"alignment": None}

    try:
        alignment = json.loads(song.word_synced_lyrics)
    except Exception:
        return {"alignment": None}

    if isinstance(alignment, dict):
        alignment.setdefault("instrumental_intervals", [])

    return {"alignment": alignment}


@router.post("/songs/{song_id}/align", response_model=dict, status_code=200)
@limiter.limit(ALIGN_RATE_LIMIT)
def align_song_lyrics(
    request: Request,
    song_id: str,
    language: Optional[str] = Query(
        None,
        description="Whisper language code. Defaults to the song's language, detected if unknown.",
    ),
    source: Optional[str] = Query(
        None,
        description="Only use 'synced' or 'plain' candidates. Plain lyrics are timed by ASR, not aligned.",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Enqueue background lyrics alignment using stored and remote lyric candidates.

    This is the general alignment entry point. It may fetch remote lyrics candidates
    and uses the full background alignment pipeline, including offset correction for
    low-confidence synced lyrics.
    """
    source = _validate_alignment_source(source)
    song = _validate_song_and_vocals(song_id, db)
    return enqueue_song_alignment(
        song,
        include_remote=True,
        source=source,
        language=language,
    )


@router.post("/songs/{song_id}/align-db", response_model=dict, status_code=200)
@limiter.limit(ALIGN_RATE_LIMIT)
def align_song_lyrics_from_database(
    request: Request,
    song_id: str,
    language: Optional[str] = Query(
        None,
        description="Whisper language code. Defaults to the song's language, detected if unknown.",
    ),
    source: Optional[str] = Query(
        None,
        description="Only use 'synced' or 'plain' candidates. Plain lyrics are timed by ASR, not aligned.",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Enqueue background lyrics alignment using only the lyrics currently stored in the database.

    This path is intended for user-pasted or manually edited lyrics and never fetches
    remote lyric candidates.
    """
    source = _validate_alignment_source(source)
    song = _validate_song_and_vocals(song_id, db)
    _validate_db_alignment_request(song, source)
    return enqueue_song_alignment(
        song,
        include_remote=False,
        source=source,
        language=language,
    )


# ============================================================================
# Lyrics reports: someone singing says the lyrics are wrong
# ============================================================================


class LyricsReportRequest(BaseModel):
    # "words": the text is wrong. "timing": the words are right but out of sync.
    kind: Literal["words", "timing"]


def _reporter_name(requester: RequesterContext) -> str:
    if requester.user is not None:
        return requester.user.display_name or requester.user.username
    device = requester.device
    if device is not None and device.display_name:
        return device.display_name
    return "Stage" if device is not None and device.device_type == "stage" else "Guest"


def _lyrics_source(song) -> Optional[str]:
    """Where the word timings on screen came from ("lrclib:1", "asr:whisperx"), if any."""
    if not song.word_synced_lyrics:
        return None
    try:
        return json.loads(song.word_synced_lyrics).get("lyrics_source")
    except (TypeError, ValueError):
        return None


def _report_to_dict(report) -> dict:
    song = report.song
    return {
        "id": report.id,
        "songId": report.song_id,
        "title": song.title if song else None,
        "artist": song.artist if song else None,
        "kind": report.kind,
        "reportCount": report.report_count,
        "reporterName": report.reporter_name,
        "createdAt": report.created_at.isoformat() if report.created_at else None,
        "lastReportedAt": (
            report.last_reported_at.isoformat() if report.last_reported_at else None
        ),
        "outcome": report.outcome,
        "resolved": report.resolved_at is not None,
        "lyricsSource": _lyrics_source(song) if song else None,
        "lyricsHandPicked": bool(song and song.lyrics_hand_picked_at is not None),
        "canRestore": bool(
            report.reported_synced_lyrics or report.reported_plain_lyrics
        ),
    }


@router.post("/songs/{song_id}/reports", response_model=dict, status_code=200)
def report_song_lyrics(
    song_id: str,
    body: LyricsReportRequest,
    db: Session = Depends(get_db),
    requester: RequesterContext = Depends(require_host_or_session_member),
):
    """
    Report that the lyrics on screen have the wrong words or are out of sync.

    The report is recorded for an admin, and alignment is queued to try a fix:
    other lyrics for "words" (the reported ones are never used again), a
    re-timing of the same words for "timing".
    """
    from app.services.lyrics_retiming import shown_lyrics_key

    song = SongRepository(db).fetch(song_id)
    if not song:
        raise HTTPException(status_code=404, detail=f"Song not found: {song_id}")
    words_key = shown_lyrics_key(song.synced_lyrics, song.plain_lyrics)
    if words_key is None:
        raise HTTPException(status_code=422, detail="This song has no lyrics to report")

    report = LyricsReportRepository(db).report(
        song_id=song.id,
        kind=body.kind,
        words_key=words_key,
        reporter_name=_reporter_name(requester),
        user_id=requester.user.id if requester.user else None,
        session_id=requester.session_id,
        synced_lyrics=song.synced_lyrics,
        plain_lyrics=song.plain_lyrics,
        lyrics_from_transcript=song.lyrics_from_transcript,
    )
    if body.kind == "words" and song.lyrics_hand_picked_at is not None:
        # Someone said the hand-picked lyrics are wrong, so other sources may replace them.
        song.lyrics_hand_picked_at = None
        db.commit()

    alignment = None
    if FileService().get_vocals_path(song.id, ".mp3").exists():
        alignment = enqueue_song_alignment(song, include_remote=True)
    logger.info(
        "Lyrics reported for song %s: %s (report %s)", song.id, body.kind, report.id
    )
    return {"report": _report_to_dict(report), "alignment": alignment}


@router.get("/reports", response_model=List[dict])
def list_lyrics_reports(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Open lyrics reports, most recently reported first."""
    return [
        _report_to_dict(report) for report in LyricsReportRepository(db).list_open()
    ]


@router.post("/reports/{report_id}/resolve", response_model=dict, status_code=200)
def resolve_lyrics_report(
    report_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Mark a report as dealt with. Lyrics reported as wrong stay rejected."""
    report = LyricsReportRepository(db).resolve(report_id, user_id=current_user.id)
    if report is None:
        raise HTTPException(
            status_code=404, detail=f"Lyrics report not found: {report_id}"
        )
    return _report_to_dict(report)


@router.post("/reports/{report_id}/undo", response_model=dict, status_code=200)
def undo_lyrics_report(
    report_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    The report was wrong: put back the lyrics it was about and forget it.

    The lyrics on screen when it was first reported are restored and marked
    hand-picked (an admin vouched for them), then re-timed. Deleting the
    report lifts their rejection. Reports from before lyrics were kept have
    nothing to restore; their rejection is still lifted.
    """
    reports = LyricsReportRepository(db)
    report = reports.get(report_id)
    if report is None:
        raise HTTPException(
            status_code=404, detail=f"Lyrics report not found: {report_id}"
        )
    song = SongRepository(db).fetch(report.song_id)
    restored = bool(report.reported_synced_lyrics or report.reported_plain_lyrics)
    if song is not None and restored:
        song.synced_lyrics = report.reported_synced_lyrics
        song.plain_lyrics = report.reported_plain_lyrics
        song.word_synced_lyrics = None
        song.lyrics_hand_picked_at = datetime.now(timezone.utc)
        song.lyrics_from_transcript = bool(report.reported_lyrics_from_transcript)
    reports.delete(report)

    alignment = None
    if song is not None:
        db.refresh(song)
        alignment = (
            realign_hand_picked_lyrics(song)
            if restored
            else (
                enqueue_song_alignment(song, include_remote=True)
                if FileService().get_vocals_path(song.id, ".mp3").exists()
                else None
            )
        )
    logger.info("Lyrics report %s undone (restored=%s)", report_id, restored)
    return {"restored": restored, "alignment": alignment}


# ============================================================================
# Line fixes: a host corrects one line on the stage
# ============================================================================

# Each fix times one line on the GPU.
LINE_FIX_RATE_LIMIT = "30/minute"


class LineFixRequest(BaseModel):
    # The lines as the screen shows them: the first one's LRC time in seconds,
    # and up to three lines in a row, "\n"-joined. new_text is what they
    # read now, and may be more or fewer lines.
    line_start: float = Field(ge=0)
    old_text: str = Field(max_length=2000)
    new_text: str = Field(max_length=2000)


def _line_fix_to_dict(fix: LyricsLineFix, shown: bool) -> dict:
    return {
        "id": fix.id,
        "songId": fix.song_id,
        "oldText": fix.old_text,
        "newText": fix.new_text,
        "lineStart": fix.line_start,
        "fixedBy": fix.fixed_by,
        "createdAt": fix.created_at.isoformat() if fix.created_at else None,
        "updatedAt": fix.updated_at.isoformat() if fix.updated_at else None,
        "alignStatus": fix.align_status,
        # False when the line can't be found in the lyrics any more, or it
        # was changed by hand since: an admin should look.
        "shown": shown,
    }


def _line_fixes_to_dicts(fixes: list[LyricsLineFix], song: Optional[DbSong]) -> list:
    """One song's fixes; its lyrics are parsed once for all of them."""
    synced = cast(Optional[str], song.synced_lyrics) if song is not None else None
    return [
        _line_fix_to_dict(fix, shown)
        for fix, shown in zip(fixes, fixes_shown(synced, fixes))
    ]


def _fix_song_or_404(song_id: str, db: Session) -> DbSong:
    song = SongRepository(db).fetch(song_id)
    if not song:
        raise HTTPException(status_code=404, detail=f"Song not found: {song_id}")
    return song


@router.get("/songs/{song_id}/line-fixes", response_model=List[dict])
def list_line_fixes(
    song_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_host),
):
    """A song's line fixes, oldest first, each saying whether the lyrics still show it."""
    song = _fix_song_or_404(song_id, db)
    return _line_fixes_to_dicts(LyricsLineFixRepository(db).for_song(song_id), song)


@router.post("/songs/{song_id}/line-fixes", response_model=dict, status_code=200)
@limiter.limit(LINE_FIX_RATE_LIMIT)
def save_song_line_fix(
    request: Request,
    song_id: str,
    body: LineFixRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_host),
):
    """
    Fix up to three lines in a row of a song's lyrics, as the screen shows them.

    The lines may be split, joined or have words moved between them. The new
    lines replace those lines only, straight away, and are kept over every
    later lyrics job. Words still there keep their own timing; new words take
    the time of the words they replaced and are timed again on their own.
    The rest of the song keeps its timing. Typing the lines' first text back
    removes their fix (`fix` is then null).
    """
    song = _fix_song_or_404(song_id, db)
    try:
        fix, edit = save_line_fix(
            db,
            song,
            line_start=body.line_start,
            old_text=body.old_text,
            new_text=body.new_text,
            fixed_by=cast(
                Optional[str], current_user.display_name or current_user.username
            ),
            user_id=cast(int, current_user.id),
        )
    except LineFixError as e:
        raise HTTPException(
            status_code=409 if e.reason == "stale" else 422, detail=e.message
        )

    task_id = queue_line_timing(edit, fix=fix)
    if fix is not None and task_id is None and fix.align_status == "pending":
        LyricsLineFixRepository(db).set_align_status(fix.id, "no_timing")
        db.commit()
        db.refresh(fix)
    return {
        "fix": _line_fixes_to_dicts([fix], song)[0] if fix is not None else None,
        "firstLine": edit.first_line,
        "lines": edit.lines,
    }


@router.delete("/line-fixes/{fix_id}", response_model=dict, status_code=200)
def undo_song_line_fix(
    fix_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_host),
):
    """
    Remove a line fix. While the lyrics still show it, the lines' first text
    goes back and its changed words are timed again; otherwise only the fix goes.
    """
    fix = LyricsLineFixRepository(db).get(fix_id)
    if fix is None:
        raise HTTPException(status_code=404, detail=f"Line fix not found: {fix_id}")
    song = fix.song
    edit = undo_line_fix(db, fix)
    if edit is not None and song is not None:
        queue_line_timing(edit)
    return {"restored": edit is not None, "songId": song.id if song else None}


@router.get("/line-fixes/lost", response_model=List[dict])
def list_lost_line_fixes(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Fixes the lyrics no longer show, newest first, with their song."""
    fixes = LyricsLineFixRepository(db).all_with_songs()
    by_song: dict[str, list[LyricsLineFix]] = {}
    for fix in fixes:
        by_song.setdefault(fix.song_id, []).append(fix)
    entries: dict[int, dict] = {}
    for song_fixes in by_song.values():
        song = song_fixes[0].song
        for entry in _line_fixes_to_dicts(song_fixes, song):
            if entry["shown"]:
                continue
            entry["songTitle"] = song.title if song else None
            entry["songArtist"] = song.artist if song else None
            entries[entry["id"]] = entry
    return [entries[fix.id] for fix in fixes if fix.id in entries]


# ============================================================================
# Lyrics feedback: "How were the lyrics?" after each song
# ============================================================================


class LyricsFeedbackRequest(BaseModel):
    queue_item_id: int
    rating: LyricsRating


@router.post("/feedback", response_model=dict, status_code=200)
def answer_lyrics_feedback(
    body: LyricsFeedbackRequest,
    db: Session = Depends(get_db),
    requester: RequesterContext = Depends(require_host_or_session_member),
):
    """
    Say how the lyrics went for the song that just finished.

    Asked on the stage between songs, while the finished song is still the
    session's current queue item. Answering again replaces the answer. Nothing
    is fixed automatically: this only records which songs need work.
    """
    from app.services.lyrics_retiming import shown_lyrics_key

    item = db.get(KaraokeQueueItem, body.queue_item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="That song has left the queue")
    ensure_session_access(requester, item.session_id, db)
    song = item.song
    words_key = shown_lyrics_key(song.synced_lyrics, song.plain_lyrics)
    if words_key is None:
        raise HTTPException(status_code=422, detail="This song has no lyrics")

    feedback = LyricsFeedbackRepository(db).answer(
        queue_item_id=item.id,
        song=song,
        rating=body.rating,
        words_key=words_key,
        singer_name=item.singer_name,
        answered_by=_reporter_name(requester),
        user_id=requester.user.id if requester.user else None,
        session_id=item.session_id,
    )
    logger.info("Lyrics feedback for song %s: %s", song.id, body.rating)
    return {"queueItemId": feedback.queue_item_id, "rating": feedback.rating}


@router.get("/feedback", response_model=List[dict])
def list_lyrics_feedback(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Every song with answers, worst first: most "way off", then most
    "a bit off", then most sung. Counts cover the lyrics and word timings
    the song shows now; answers about replaced ones are only counted.
    """
    entries = LyricsFeedbackRepository(db).by_song()
    entries.sort(
        key=lambda e: (
            -e.current.get("way_off", 0),
            -e.current.get("a_bit_off", 0),
            -e.plays,
        )
    )
    return [
        {
            "songId": e.song.id,
            "title": e.song.title,
            "artist": e.song.artist,
            "spotOn": e.current.get("spot_on", 0),
            "aBitOff": e.current.get("a_bit_off", 0),
            "wayOff": e.current.get("way_off", 0),
            "earlier": e.earlier,
            "plays": e.plays,
            "lastAnsweredAt": (
                e.last_answered_at.isoformat() if e.last_answered_at else None
            ),
            "lyricsSource": _lyrics_source(e.song),
            "lyricsHandPicked": e.song.lyrics_hand_picked_at is not None,
        }
        for e in entries
    ]


# ============================================================================
# Batch alignment endpoints
# ============================================================================


@router.get("/batch/align", response_model=dict)
def batch_align_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    Return library-wide alignment statistics without running any processing.

    `repair` counts the songs a `repair` run would queue, and `repairReasons`
    how many of them have each reason (a song can have several).
    """
    from app.db.models import DbSong
    from app.services.lyrics_repair import count_reasons, select_songs_for_alignment

    selected, with_vocals = select_songs_for_alignment(db, "all")
    needs_repair = [(song, reasons) for song, reasons in selected if reasons]

    return {
        "total": db.query(DbSong).count(),
        "withVocals": with_vocals,
        "aligned": sum(1 for song, _ in selected if song.word_synced_lyrics),
        "needsAlignment": sum(
            1
            for song, _ in selected
            if not song.word_synced_lyrics and (song.synced_lyrics or song.plain_lyrics)
        ),
        "noLyrics": sum(
            1
            for song, _ in selected
            if not (song.word_synced_lyrics or song.synced_lyrics or song.plain_lyrics)
        ),
        "repair": len(needs_repair),
        "repairReasons": count_reasons(needs_repair),
    }


# --- lyrics options -------------------------------------------------------


class UseLyricsOptionRequest(BaseModel):
    # Which timing of the option: as found, or with the whole-song shift. Left
    # out: shifted when it has a shift.
    timing: Optional[Literal["found", "shifted"]] = None
    # Where the pick was made: "panel_words", "panel_timing", "dropdown",
    # "next", "undo".
    via: Literal["panel_words", "panel_timing", "dropdown", "next", "undo"] = "dropdown"


def _song_or_404(song_id: str, db: Session) -> DbSong:
    song = SongRepository(db).fetch(song_id)
    if not song:
        raise HTTPException(status_code=404, detail=f"Song not found: {song_id}")
    return song


def _tell_session(request: Request, requester: RequesterContext, song_id: str) -> None:
    if not requester.session_id:
        return
    manager = getattr(request.app.state, "session_manager", None)
    from_thread.run(broadcast_lyrics_changed, manager, requester.session_id, song_id)


@router.get("/songs/{song_id}/options", response_model=List[dict])
def list_song_lyrics_options(
    song_id: str,
    db: Session = Depends(get_db),
    _requester: RequesterContext = Depends(require_host_or_session_member),
):
    """Every copy of the song's lyrics that could go on screen, most confident first."""
    return list_options(db, _song_or_404(song_id, db))


@router.post("/songs/{song_id}/options/{option_id}/use", response_model=dict)
def use_song_lyrics_option(
    song_id: str,
    option_id: int,
    request: Request,
    body: UseLyricsOptionRequest = UseLyricsOptionRequest(),
    db: Session = Depends(get_db),
    requester: RequesterContext = Depends(require_host_or_session_member),
):
    """Put one of the song's lyrics options on screen, saved for the song.

    One already timed shows at once; one that isn't shows as it is and is
    timed in the background (`timingQueued`). `previousOptionId` is for undo.
    """
    song = _song_or_404(song_id, db)
    try:
        result = use_option(
            db,
            song,
            option_id,
            timing=body.timing,
            via=body.via,
            user_id=requester.user.id if requester.user else None,
            session_id=requester.session_id,
        )
    except OptionNotUsable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _tell_session(request, requester, song_id)
    return result


@router.post("/songs/{song_id}/options/next", response_model=dict)
def use_next_song_lyrics_option(
    song_id: str,
    request: Request,
    db: Session = Depends(get_db),
    requester: RequesterContext = Depends(require_host_or_session_member),
):
    """Switch to the next lyrics option by confidence; `{"none": true}` if there's no other."""
    song = _song_or_404(song_id, db)
    option_id = next_option_id(db, song)
    if option_id is None:
        return {"none": True}
    try:
        result = use_option(
            db,
            song,
            option_id,
            via="next",
            user_id=requester.user.id if requester.user else None,
            session_id=requester.session_id,
        )
    except OptionNotUsable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _tell_session(request, requester, song_id)
    return result
