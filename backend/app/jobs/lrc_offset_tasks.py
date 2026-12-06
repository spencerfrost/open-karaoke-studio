"""The LRC offset sweep's per-song work: sweep and store, or apply.

See app/services/lrc_offset_layer.py for what's stored and why. The batch task
(batch_sweep_lrc_offsets) runs either one over the library, a song at a time.
check_song_lyrics_shift runs both on one song whose lyrics were just found.
Both listen to the lead + backing mix the aligner hears.
"""

import json
import time
from datetime import timedelta
from typing import Any, Callable, Optional, TypeVar

from celery.utils.log import get_task_logger

from app.services.lrc_offset_layer import (
    APPLY_MIN_GAIN,
    SWEEP_FINE_REACH_SECONDS,
    SWEEP_FINE_STEP_SECONDS,
    SWEEP_MAX_SECONDS,
    SWEEP_STEP_SECONDS,
    is_current,
    lrc_md5,
    read_layer,
)
from app.services.processing_versions import LRC_OFFSET_VERSION, WORD_TIMING_VERSION
from app.utils.clock import utc_now

from .celery_app import celery

logger = get_task_logger(__name__)

# A full GPU (a song being separated, say) isn't the song's fault: wait and try
# again a few times before counting it failed.
GPU_FULL_RETRIES = 3
GPU_FULL_WAIT_SECONDS = 60

# check_song_lyrics_shift: how long to wait before looking again at a song
# that's on stage or a GPU that's full, and how often before leaving the song
# to the library job.
SHIFT_CHECK_WAIT_SECONDS = 60
SHIFT_CHECK_MAX_RETRIES = 240
# A song left loaded in a session nobody has touched for this long isn't
# being sung.
STAGE_IDLE_AFTER = timedelta(hours=1)

T = TypeVar("T")


def _song_inputs(song_id: str) -> Optional[dict[str, Any]]:
    from app.db.database import get_db_session
    from app.db.models import DbSong

    with get_db_session() as session:
        song = session.get(DbSong, song_id)
        if song is None or not song.synced_lyrics:
            return None
        return {
            "lrc": song.synced_lyrics,
            "language": song.language or "en",
            "pending_shift": song.lrc_offset_pending_shift,
            "version": song.lrc_offset_version,
            "md5": song.lrc_offset_lrc_md5,
        }


def _vocals(song_id: str):
    from app.services.file_service import FileService

    path = FileService().get_vocals_path(song_id, ".mp3")
    return path if path.exists() else None


def _retrying_full_gpu(
    song_id: str, work: Callable[[], T], retries: int = GPU_FULL_RETRIES
) -> T:
    from app.services.gpu_idle_cleanup import release_gpu_memory_now
    from app.services.gpu_memory import is_cuda_out_of_memory

    for attempt in range(retries + 1):
        try:
            return work()
        except Exception as exc:
            if not is_cuda_out_of_memory(exc) or attempt == retries:
                raise
            logger.warning(
                "LRC offset sweep: GPU full on song %s; trying again in %ds",
                song_id,
                GPU_FULL_WAIT_SECONDS,
            )
            release_gpu_memory_now("GPU full during the LRC offset sweep")
            time.sleep(GPU_FULL_WAIT_SECONDS)
    raise AssertionError("unreachable")


def _write_layer(
    song_id: str,
    measured_md5: str,
    layer: dict[str, Any],
    pending_shift: Optional[float],
) -> bool:
    """Store the layer, unless the lyrics changed while the song was swept."""
    from app.db.database import get_db_session
    from app.db.models import DbSong

    with get_db_session() as session:
        song = session.get(DbSong, song_id)
        if song is None or lrc_md5(song.synced_lyrics) != measured_md5:
            return False
        old = read_layer(song) or {}
        if old.get("answers") and old.get("shift") == layer.get("shift"):
            layer["answers"] = old["answers"]  # same shift heard: keep what was said
        song.lrc_offset_sweep = json.dumps(layer)
        song.lrc_offset_version = LRC_OFFSET_VERSION
        song.lrc_offset_lrc_md5 = measured_md5
        song.lrc_offset_pending_shift = pending_shift
        session.commit()
    return True


def sweep_and_store(
    song_id: str,
    *,
    should_stop: Optional[Callable[[], bool]] = None,
    gpu_retries: int = GPU_FULL_RETRIES,
) -> str:
    """Sweep one song's LRC and store the layer. Changes nothing the TV shows.

    Returns "shift" (a shift gained APPLY_MIN_GAIN and waits for Apply shifts),
    "no_shift", "no_lyrics", "no_audio", "changed" (the lyrics changed while
    it ran; swept again next time) or "error". Raises SweepInterrupted when
    `should_stop` says so, with nothing stored.
    """
    from app.jobs.lyrics_tasks import MIN_ALIGNMENT_SCORE, _offset_rejection_reason
    from app.services.lyrics_alignment import align_lyrics_to_vocals
    from app.services.lyrics_offset import shift_lrc_timestamps, sweep_lrc_offset

    inputs = _song_inputs(song_id)
    if inputs is None:
        return "no_lyrics"
    vocals = _vocals(song_id)
    if vocals is None:
        return "no_audio"
    lrc, language = inputs["lrc"], inputs["language"]
    measured_md5 = lrc_md5(lrc)
    assert measured_md5 is not None
    started = time.perf_counter()

    sweep = _retrying_full_gpu(
        song_id,
        lambda: sweep_lrc_offset(
            lrc,
            vocals,
            language=language,
            max_shift=SWEEP_MAX_SECONDS,
            step=SWEEP_STEP_SECONDS,
            fine_step=SWEEP_FINE_STEP_SECONDS,
            fine_reach=SWEEP_FINE_REACH_SECONDS,
            fine_around_zero=False,
            should_stop=should_stop,
        ),
        gpu_retries,
    )
    base = {
        "version": LRC_OFFSET_VERSION,
        "measured_at": utc_now().isoformat() + "Z",
        "max_shift": SWEEP_MAX_SECONDS,
        "step": SWEEP_STEP_SECONDS,
        "fine_step": SWEEP_FINE_STEP_SECONDS,
    }
    if sweep is None:
        # Stored, so "missing" doesn't retry it every run; "all" tries again.
        _write_layer(song_id, measured_md5, {**base, "failed": True}, None)
        return "error"

    rejection = _offset_rejection_reason(sweep)
    if rejection is None and sweep["gain"] < APPLY_MIN_GAIN:
        rejection = "gain_below_apply"
    layer: dict[str, Any] = {
        **base,
        "shift": sweep["shift"],
        "score": float(sweep["score"]),
        "baseline_score": float(sweep["baseline_score"]),
        "gain": float(sweep["gain"]),
        "scores": {str(k): float(v) for k, v in sorted(sweep["scores"].items())},
        "passes": rejection is None,
        "rejection": rejection,
        "seconds": round(time.perf_counter() - started, 1),
    }
    pending_shift = None
    if rejection is None:
        # The words at the shift, for Compare word timing. Shifting moves only
        # timestamps, so the lines match today's timing line for line.
        shifted = _retrying_full_gpu(
            song_id,
            lambda: align_lyrics_to_vocals(
                shift_lrc_timestamps(lrc, sweep["shift"]),
                vocals,
                language=language,
                alignment_mode="offset_corrected",
            ),
            gpu_retries,
        )
        if shifted and shifted["mean_score"] >= MIN_ALIGNMENT_SCORE:
            layer["shifted"] = {
                "words": shifted["words"],
                "mean_score": shifted["mean_score"],
            }
            pending_shift = sweep["shift"]
        else:
            layer["passes"] = False
            layer["rejection"] = "realign_failed"

    if not _write_layer(song_id, measured_md5, layer, pending_shift):
        return "changed"
    logger.info(
        "LRC offset sweep, song %s: best %+.1fs gain %+.3f (%s)",
        song_id,
        sweep["shift"],
        sweep["gain"],
        "waits to be applied" if pending_shift is not None else rejection or "no shift",
    )
    return "shift" if pending_shift is not None else "no_shift"


def apply_pending_shift(
    song_id: str,
    *,
    source: str = "db:synced",
    run_token: Optional[tuple] = None,
    before_write: Optional[Callable[[], None]] = None,
    gpu_retries: int = GPU_FULL_RETRIES,
) -> str:
    """Shift the song's LRC by its waiting shift and re-align it, as the
    pipeline stores an offset correction.

    Returns "applied", "stale" (no current sweep with a shift waiting),
    "no_audio" or "rejected" (the shifted LRC didn't align well enough).
    """
    from app.db.database import get_db_session
    from app.db.models import DbSong
    from app.jobs.lyrics_tasks import store_offset_corrected_lrc

    inputs = _song_inputs(song_id)
    if inputs is None or inputs["pending_shift"] is None:
        return "stale"
    if not is_current(lrc_md5(inputs["lrc"]), inputs["version"], inputs["md5"]):
        return "stale"
    vocals = _vocals(song_id)
    if vocals is None:
        return "no_audio"
    shift = inputs["pending_shift"]

    result = _retrying_full_gpu(
        song_id,
        lambda: store_offset_corrected_lrc(
            song_id,
            content=inputs["lrc"],
            shift=shift,
            vocals_path=vocals,
            language=inputs["language"],
            source=source,
            attempt_index=1,
            run_token=run_token,
            before_write=before_write,
        ),
        gpu_retries,
    )
    if result is None:
        return "rejected"

    with get_db_session() as session:
        song = session.get(DbSong, song_id)
        if song is not None:
            layer = read_layer(song) or {}
            layer.pop("shifted", None)
            layer["applied_at"] = utc_now().isoformat() + "Z"
            layer["applied_shift"] = shift
            song.lrc_offset_sweep = json.dumps(layer)
            # The layer now describes the shifted LRC, so it isn't swept again.
            song.lrc_offset_lrc_md5 = lrc_md5(song.synced_lyrics)
            song.lrc_offset_pending_shift = None
            song.word_timing_version = WORD_TIMING_VERSION
            session.commit()
    logger.info("LRC offset sweep: applied %+.1fs to song %s", shift, song_id)
    return "applied"


class SongOnStage(Exception):
    """The song is loaded on a stage, so its lyrics mustn't move now."""


def _song_is_on_stage(song_id: str) -> bool:
    from app.db.database import get_db_session
    from app.db.models import KaraokeSession, SessionPlaybackState

    with get_db_session() as session:
        return (
            session.query(SessionPlaybackState.id)
            .join(
                KaraokeSession,
                KaraokeSession.session_id == SessionPlaybackState.session_id,
            )
            .filter(
                SessionPlaybackState.current_song_id == song_id,
                SessionPlaybackState.updated_at > utc_now() - STAGE_IDLE_AFTER,
                KaraokeSession.is_active.is_(True),
            )
            .first()
            is not None
        )


def _not_on_stage(song_id: str) -> None:
    if _song_is_on_stage(song_id):
        raise SongOnStage(song_id)


def check_lyrics_shift(song_id: str) -> str:
    """Look for a whole-song shift in lyrics a search found, and apply a clear one.

    Returns what sweep_and_store or apply_pending_shift did, or "skipped": a
    person picked the lyrics, they're a transcript (timed from this recording),
    or an alignment is coming that queues its own check. Raises SongOnStage
    when a shift is waiting for the song to finish, and SweepInterrupted when
    someone is waiting for lyrics.
    """
    from app.db.database import get_db_session
    from app.db.models import DbSong, JobStatus
    from app.jobs._shared import _complete_lyrics_alignment_job
    from app.jobs.lyrics_dispatch import (
        alignment_is_in_flight,
        someone_is_waiting_for_lyrics,
    )
    from app.jobs.lyrics_tasks import LyricsChangedDuringRun, _lyrics_run_token
    from app.jobs.metadata_tasks import queue_vocal_range_if_ready
    from app.repositories.lyrics_option_repository import LyricsOptionRepository
    from app.services import lyrics_option_service as options_service

    if alignment_is_in_flight(song_id):
        return "skipped"
    with get_db_session() as session:
        song: Any = session.get(DbSong, song_id)
        if (
            song is None
            or song.lyrics_option_id is None
            or song.lyrics_hand_picked_at is not None
            or song.lyrics_from_transcript
        ):
            return "skipped"
        option_id = song.lyrics_option_id
        option = LyricsOptionRepository(session).get(song_id, option_id)
        if option is None:
            return "skipped"
        source = options_service.attempt_source(option)
        run_token = _lyrics_run_token(session, song)
        measured = is_current(
            lrc_md5(song.synced_lyrics),
            song.lrc_offset_version,
            song.lrc_offset_lrc_md5,
        )
        waiting = song.lrc_offset_pending_shift is not None

    if not measured:
        outcome = sweep_and_store(
            song_id, should_stop=someone_is_waiting_for_lyrics, gpu_retries=0
        )
        if outcome != "shift":
            return outcome
    elif not waiting:
        return "no_shift"

    _not_on_stage(song_id)
    try:
        outcome = apply_pending_shift(
            song_id,
            source=source,
            run_token=run_token,
            before_write=lambda: _not_on_stage(song_id),
            gpu_retries=0,
        )
    except LyricsChangedDuringRun:
        return "changed"
    if outcome != "applied":
        return outcome

    shift = 0.0
    with get_db_session() as session:
        song = session.get(DbSong, song_id)
        payload = options_service._stored_alignment(song) if song else None
        if song is not None and payload and song.lyrics_option_id == option_id:
            layer = read_layer(song) or {}
            shift = float(layer.get("applied_shift") or 0.0)
            options_service.record_shifted_timing(
                session,
                song_id,
                option_id,
                shift=shift,
                gain=float(layer.get("gain") or 0.0),
                lrc=str(song.synced_lyrics),
                alignment=payload,
            )
            session.commit()
    # The range reads the lyrics' line times, which just moved.
    queue_vocal_range_if_ready(song_id)
    if not alignment_is_in_flight(song_id):
        # A finished lyrics job is what makes open apps load the new timing.
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.COMPLETED,
            message=f"Lyrics shifted {shift:+.1f}s to match the vocals",
        )
    return outcome


@celery.task(
    bind=True, name="check_song_lyrics_shift", max_retries=SHIFT_CHECK_MAX_RETRIES
)
def check_song_lyrics_shift(self, song_id: str) -> dict:
    """check_lyrics_shift, out of the way of new songs and singers.

    Runs on the low-priority lyrics queue. Someone waiting for lyrics sends it
    back to that queue; a song on stage or a full GPU has it look again in a
    minute. A measured shift is kept on the song, so looking again is cheap.
    """
    from app.services.gpu_memory import free_cached_gpu_memory, is_cuda_out_of_memory
    from app.services.lyrics_offset import SweepInterrupted
    from app.services.lyrics_timing import log_lyrics_event

    started = time.perf_counter()
    countdown = SHIFT_CHECK_WAIT_SECONDS
    try:
        outcome = check_lyrics_shift(song_id)
    except SweepInterrupted:
        outcome, countdown = "made_way", 0
    except SongOnStage:
        outcome = "on_stage"
    except Exception as exc:
        if not is_cuda_out_of_memory(exc):
            raise
        free_cached_gpu_memory()
        outcome = "gpu_full"

    log_lyrics_event(
        song_id,
        "lyrics_shift_checked",
        outcome=outcome,
        elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
    )
    if (
        outcome in {"made_way", "on_stage", "gpu_full"}
        and self.request.retries < self.max_retries
    ):
        raise self.retry(countdown=countdown)
    return {"status": outcome, "song_id": song_id}
