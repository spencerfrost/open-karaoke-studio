"""Transcribing a song with AI lyrics again ("Redo AI lyrics").

A waiting song gets the new lyrics. They're only saved as another copy to
switch to when the song is on a stage, or when a person picked, pasted or
edited its lyrics, which is looked up again as they're saved: either can
happen while the song is transcribed. The old lyrics always stay a copy, and
lines people fixed are carried over. Without a new transcript nothing changes.
"""

import json
import logging
from datetime import timedelta
from typing import Any, Optional

from app.db.models import JobStatus
from app.services.gpu_memory import (
    free_cached_gpu_memory,
    is_cuda_out_of_memory,
    track_gpu_memory,
)
from app.services.lyrics_timing import log_lyrics_event
from app.services.processing_versions import WORD_TIMING_VERSION
from app.utils.clock import utc_now

from ._shared import (
    TRANSIENT_RETRY_DELAYS,
    _complete_lyrics_alignment_job,
    _update_lyrics_alignment_job,
    job_repository,
)
from .task_queue import task_queue

logger = logging.getLogger(__name__)

# Outcomes a library run counts as failed.
FAILED_OUTCOMES = {"error", "failed", "no_audio"}
# A song someone added that still isn't through after this long is stuck, and
# a library run doesn't wait for it.
NEW_SONG_STUCK_AFTER = timedelta(hours=1)
# What the song's lyrics job says when it's done.
MESSAGES = {
    "replaced": "AI lyrics redone",
    "saved_copy": "New AI lyrics saved as another copy",
    "same": "The new AI lyrics came out the same",
    "failed": "Couldn't redo the AI lyrics; the old ones are still there",
    "reported": "The new AI lyrics were the ones reported as wrong; nothing changed",
    "no_audio": "Couldn't redo the AI lyrics: the vocals are missing",
    "not_ai": "This song doesn't have AI lyrics any more",
}


def nobody_is_waiting() -> bool:
    """No song someone added is being processed, and no singer waits for lyrics."""
    from app.db.models import JobStep

    from .lyrics_dispatch import someone_is_waiting_for_lyrics

    if someone_is_waiting_for_lyrics():
        return False
    newest_stuck = utc_now() - NEW_SONG_STUCK_AFTER
    for job in job_repository.get_in_flight_jobs():
        if job.step == JobStep.ALIGN:
            continue
        created = job.created_at
        if created is not None and created.tzinfo is not None:
            created = created.replace(tzinfo=None)
        if created is None or created > newest_stuck:
            return False
    return True


def _loaded_on_a_stage(session: Any, song_id: str) -> bool:
    """Whether a running session has the song loaded, playing or paused.

    However long it has been paused: the words mustn't change under a singer.
    """
    from app.db.models import KaraokeSession, SessionPlaybackState

    return (
        session.query(SessionPlaybackState.id)
        .join(
            KaraokeSession,
            KaraokeSession.session_id == SessionPlaybackState.session_id,
        )
        .filter(
            SessionPlaybackState.current_song_id == song_id,
            KaraokeSession.is_active.is_(True),
            KaraokeSession.expires_at > utc_now(),
        )
        .first()
        is not None
    )


def _transcript_to_store(
    song_id: str, transcription: dict[str, Any]
) -> tuple[str, Optional[dict[str, Any]]]:
    """The transcript as lyrics are stored: its LRC and word payload."""
    from .lyrics_tasks import (
        _fit_words_to_lyrics,
        _format_synced_lyrics_for_storage,
        _with_long_lines_split,
    )

    lrc = _format_synced_lyrics_for_storage(transcription["synced_lyrics"])
    alignment = transcription["alignment"]
    source = f"asr:{transcription['asr_provider']}"
    fitted = (
        _fit_words_to_lyrics(song_id, alignment, content=lrc, source=source)
        if alignment["words"]
        else None
    )
    if fitted is None:
        return lrc, None
    return _with_long_lines_split(
        lrc,
        {
            **fitted,
            "lyrics_source_type": "synced",
            "lyrics_source": source,
            "lyrics_attempt": 0,
            "fallback_reason": "redo",
            "asr_provider": transcription["asr_provider"],
            "asr_model": transcription["asr_model"],
        },
    )


def _save(song_id: str, lrc: str, payload: Optional[dict[str, Any]], model: str) -> str:
    """Store the new transcript, on screen or as a copy. Returns the outcome."""
    from app.db.database import get_db_session
    from app.db.models import DbSong
    from app.repositories.lyrics_line_fix_repository import LyricsLineFixRepository
    from app.repositories.lyrics_report_repository import LyricsReportRepository
    from app.services import lyrics_option_service as options_service
    from app.services.lyrics_alignment import recompute_alignment_line_indices
    from app.services.lyrics_line_fixes import (
        anchor_for_block,
        carry_fixes_over,
        fix_lines,
        locate_fix,
        read_word_payload,
        synced_line_starts,
        synced_line_texts,
    )
    from app.services.lyrics_origin import mark_lyrics_transcript
    from app.services.lyrics_retiming import lyrics_words_key

    with get_db_session() as session:
        # Locked, so a person's pick can't land between the checks and the write.
        song: Any = (
            session.query(DbSong)
            .filter(DbSong.id == song_id)
            .with_for_update(of=DbSong)
            .one_or_none()
        )
        if song is None:
            return "failed"
        old_lrc = song.synced_lyrics
        old_payload = read_word_payload(song.word_synced_lyrics)
        if payload is None and old_payload and old_payload.get("words"):
            return "failed"  # Lines without word timing would be a step back.

        fixes = LyricsLineFixRepository(session).for_song(song_id)
        lrc, payload = carry_fixes_over(old_lrc, old_payload, fixes, lrc, payload)
        if payload is not None and (
            recompute_alignment_line_indices(payload["words"], content=lrc) is None
        ):
            logger.error("Redone lyrics of song %s don't match their words", song_id)
            return "failed"
        if lyrics_words_key(lrc, "synced") in LyricsReportRepository(
            session
        ).rejected_keys(song_id):
            return "reported"

        shown = options_service.capture_current_option(session, song)
        if shown is not None and song.lyrics_from_transcript:
            if shown.source == "stored":
                # A transcript from before copies were kept.
                shown.source = "transcript"
            if lrc == old_lrc:
                shown.provider = model
                session.commit()
                return "same"

        option = options_service.add_transcript_option(
            session,
            song,
            lrc=lrc,
            alignment=payload,
            model=model,
            apart_from=shown,
        )
        if (
            not song.lyrics_from_transcript
            or song.lyrics_hand_picked_at is not None
            or _loaded_on_a_stage(session, song_id)
        ):
            session.commit()
            return "saved_copy"

        # Other plain lyrics (pasted or fetched) stay: they aren't the transcript.
        if not song.plain_lyrics or lyrics_words_key(
            song.plain_lyrics, "plain"
        ) == lyrics_words_key(old_lrc or "", "synced"):
            song.plain_lyrics = "\n".join(
                text for text in synced_line_texts(lrc) if text.strip()
            )
        song.synced_lyrics = lrc
        song.word_synced_lyrics = json.dumps(payload) if payload else None
        song.lyrics_option_id = option.id
        song.word_timing_version = WORD_TIMING_VERSION
        mark_lyrics_transcript(song)
        # The fixes' lines have new neighbours and times.
        for fix in fixes:
            block = locate_fix(lrc, fix)
            fixed = fix_lines(fix.new_text)
            if (
                block is None
                or synced_line_texts(lrc)[block.start : block.end] != fixed
            ):
                continue
            anchor = anchor_for_block(
                lrc, block, reads=[fix_lines(fix.old_text), fixed]
            )
            fix.prev_text = anchor.prev_text
            fix.next_text = anchor.next_text
            fix.occurrence = anchor.occurrence
            fix.line_start = synced_line_starts(lrc)[block.start]
        session.commit()
        return "replaced"


def redo_lyrics(song_id: str, *, on_start=lambda: None) -> str:
    """Transcribe the song again and save the result. Returns the outcome (MESSAGES)."""
    from app.db.database import get_db_session
    from app.repositories.song_repository import SongRepository
    from app.services.lyrics_transcription import (
        TranscriptionFailedError,
        transcribe_lyrics_from_vocals,
    )

    from .lrc_offset_tasks import _vocals
    from .lyrics_tasks import _resolve_song_language

    with get_db_session() as session:
        song: Any = SongRepository(session).fetch(song_id)
        if song is None or not song.lyrics_from_transcript:
            return "not_ai"
        stored_language, lyrics = song.language, song.synced_lyrics
    vocals = _vocals(song_id)
    if vocals is None:
        return "no_audio"

    on_start()
    language = _resolve_song_language(
        song_id,
        requested=None,
        stored=stored_language,
        lyrics=lyrics or "lyrics",
        vocals_path=vocals,
    )
    try:
        transcription: Any = transcribe_lyrics_from_vocals(
            vocals_path=vocals, language=language
        )
    except TranscriptionFailedError:
        # Logged where it broke. The old lyrics stay.
        return "failed"
    if not transcription or not str(transcription.get("plain_lyrics") or "").strip():
        return "failed"
    lrc, payload = _transcript_to_store(song_id, transcription)
    return _save(song_id, lrc, payload, str(transcription["asr_model"]))


def _people_said(song_id: str) -> Optional[tuple]:
    """Hand-picks and reports of the song's lyrics, to notice new ones. Line
    fixes are left out: they're read as the new lyrics are saved."""
    from app.db.database import get_db_session
    from app.repositories.song_repository import SongRepository

    from .lyrics_tasks import _lyrics_run_token

    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        return _lyrics_run_token(session, song)[:2] if song is not None else None


@task_queue.task(
    bind=True, name="redo_song_lyrics", max_retries=len(TRANSIENT_RETRY_DELAYS)
)
def redo_song_lyrics(self, song_id: str, background: bool = False) -> str:
    """redo_lyrics for one song: one someone asked for, under the song's lyrics
    job, or (`background`) one of a "Redo all" run, which has none."""
    from .lyrics_dispatch import alignment_is_in_flight, alignment_is_still_wanted
    from .lyrics_tasks import _queue_fresh_run, _retry_when_gpu_frees_up
    from .metadata_tasks import queue_vocal_range_if_ready

    if background:
        if alignment_is_in_flight(song_id):
            return "busy"
    elif not alignment_is_still_wanted(song_id, self.request.id):
        return "skipped"

    def started() -> None:
        if not background:
            _update_lyrics_alignment_job(
                song_id,
                status=JobStatus.PROCESSING,
                progress=30,
                message="Redoing the AI lyrics",
            )

    before = _people_said(song_id)
    try:
        with track_gpu_memory("lyrics", song_id):
            outcome = redo_lyrics(song_id, on_start=started)
    except Exception as exc:
        if is_cuda_out_of_memory(exc):
            if not background:
                _retry_when_gpu_frees_up(self, song_id, exc)
                return "failed"
            free_cached_gpu_memory()
            self.retry(countdown=TRANSIENT_RETRY_DELAYS[0], exc=exc)
        log_lyrics_event(song_id, "lyrics_redo_crashed", error=repr(exc))
        if not background:
            _complete_lyrics_alignment_job(
                song_id,
                status=JobStatus.FAILED,
                message=MESSAGES["failed"],
                error=f"{type(exc).__name__}: {exc}",
            )
        raise

    log_lyrics_event(song_id, "lyrics_redone", outcome=outcome, background=background)
    if outcome == "replaced":
        # The range reads the lyrics' line times, which just moved.
        queue_vocal_range_if_ready(song_id)
    if not background or (
        outcome in {"replaced", "saved_copy"} and not alignment_is_in_flight(song_id)
    ):
        # A finished lyrics job is what makes open apps load the new lyrics.
        _complete_lyrics_alignment_job(
            song_id,
            status=(
                JobStatus.FAILED if outcome in FAILED_OUTCOMES else JobStatus.COMPLETED
            ),
            message=MESSAGES[outcome],
            error=MESSAGES[outcome] if outcome in FAILED_OUTCOMES else None,
        )
    if not background and _people_said(song_id) != before:
        # A pick or report made meanwhile found this run going and left its
        # alignment to it.
        _queue_fresh_run(song_id, include_remote=True, source=None, language=None)
    return outcome
