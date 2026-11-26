"""Give a song better audio: download it again as an audio-only stream.

Songs downloaded from a combined video file (format 18, 360p) were separated
from ~96 kbps AAC with nothing above 16 kHz. The "Re-download low-quality audio" job
(batch_tasks.batch_upgrade_audio_source) finds them and sends each one here.

The download and separation happen in a staging folder inside the song's
folder; only once both have worked are the files moved over the old ones, so
a song that fails keeps the audio it had. Lyrics and their timing are kept:
it's the same video, so the singing happens at the same moments. Loudness and
the singing map are measured again on the new stems.

This runs on the audio worker's `audio_backfill` queue, which it only takes
from when `audio` (songs people are adding) is empty.
"""

import shutil
import threading
from pathlib import Path
from typing import Optional

from celery.utils.log import get_task_logger

from .celery_app import celery
from .song_steps import send_song_step

logger = get_task_logger(__name__)

AUDIO_BACKFILL_QUEUE = "audio_backfill"
ENGINE_TYPE = "three_track"
STAGING_DIR_NAME = ".better_audio"

# What a download and separation leave in a song's folder. A stem the new
# separation doesn't write (an engine without backing vocals) is removed, so
# the folder never mixes old and new stems.
DOWNLOAD_FILES = ("original.mp3", "original.info.json")
STEM_FILES = ("vocals.mp3", "instrumental.mp3", "backing_vocals.mp3")
REQUIRED_STEMS = ("vocals.mp3", "instrumental.mp3")


def saved_download_was_audio_only(song_dir: Path) -> Optional[bool]:
    """What the info yt-dlp saved beside the song says: whether its audio
    came from an audio-only stream. None when there's no info to read."""
    import json

    from app.services.youtube_service import is_audio_only_download

    info_path = song_dir / "original.info.json"
    try:
        with info_path.open(encoding="utf-8") as f:
            info = json.load(f)
    except (OSError, ValueError):
        return None
    return is_audio_only_download(info)


def song_is_in_a_queue(song_id: str) -> bool:
    """Whether the song waits in an active session's queue (or is playing).

    Its files aren't replaced then: the TV may be about to load them.
    """
    from app.db.database import get_db_session
    from app.db.models import KaraokeQueueItem, KaraokeSession

    with get_db_session() as session:
        return session.query(
            session.query(KaraokeQueueItem)
            .join(
                KaraokeSession,
                KaraokeSession.session_id == KaraokeQueueItem.session_id,
            )
            .filter(
                KaraokeQueueItem.song_id == song_id,
                KaraokeSession.is_active.is_(True),
            )
            .exists()
        ).scalar()


def _song_has_a_job(song_id: str) -> bool:
    from app.repositories import JobRepository

    return any(job.song_id == song_id for job in JobRepository().get_in_flight_jobs())


def _move_into_place(staging: Path, song_dir: Path) -> None:
    """Move the new files over the old ones, each one in a single rename.

    A file the TV is already streaming keeps playing from the old copy.
    """
    for name in DOWNLOAD_FILES + STEM_FILES:
        new = staging / name
        if new.exists():
            new.replace(song_dir / name)
        elif name in STEM_FILES:
            (song_dir / name).unlink(missing_ok=True)


@celery.task(
    name="upgrade_song_audio_source",
    # Requeued, not lost, when the audio worker stops mid-song: the batch run
    # waits on this task's result.
    acks_late=True,
    reject_on_worker_lost=True,
    track_started=True,
)
def upgrade_song_audio_source(song_id: str) -> str:
    """Download the song again as an audio-only stream and separate it.

    Returns what happened: "upgraded"; "no_audio_only" (YouTube still only
    offers the combined file, so nothing changed); "in_queue" or "busy" (the
    song waits to be sung or has a job, so it's left for a later run);
    "no_video" (not a YouTube song). Raises when the download or separation
    fails; the song keeps its old files then.
    """
    from app.config import get_config
    from app.db.database import get_db_session
    from app.repositories.song_repository import SongRepository
    from app.services.gpu_memory import track_gpu_memory
    from app.services.processing_versions import AUDIO_SOURCE_VERSION
    from app.services.youtube_service import YouTubeService

    from .separation import run_separation_with_fallback

    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        video_id = song.video_id if song else None
    if not video_id:
        return "no_video"
    if song_is_in_a_queue(song_id):
        return "in_queue"
    if _song_has_a_job(song_id):
        return "busy"

    song_dir = Path(get_config().BASE_LIBRARY_DIR) / song_id
    staging = song_dir / STAGING_DIR_NAME
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    try:
        _, details = YouTubeService().download_video(
            video_id, song_id=song_id, into=staging
        )
        if not details.get("audio_only"):
            logger.info(
                "upgrade_song_audio_source: %s still has no audio-only stream",
                song_id,
            )
            return "no_audio_only"

        with track_gpu_memory("separation", song_id):
            success, engine_type = run_separation_with_fallback(
                engine_type=ENGINE_TYPE,
                input_path=staging / "original.mp3",
                song_dir=staging,
                status_callback=lambda message: logger.debug(
                    "upgrade_song_audio_source %s: %s", song_id, message
                ),
                stop_event=threading.Event(),
            )
        missing = [name for name in REQUIRED_STEMS if not (staging / name).exists()]
        if not success or missing:
            raise RuntimeError(
                f"Separation failed for song {song_id}"
                + (f" (no {', '.join(missing)})" if missing else "")
            )

        # Checked again: someone may have queued it while it separated.
        if song_is_in_a_queue(song_id):
            return "in_queue"
        _move_into_place(staging, song_dir)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    updates: dict = {
        "audio_source_version": AUDIO_SOURCE_VERSION,
        "engine_type": engine_type,
    }
    # Measured from the file, as a new song's pipeline does.
    try:
        import librosa

        updates["duration"] = librosa.get_duration(path=str(song_dir / "original.mp3"))
    except Exception:
        logger.warning(
            "upgrade_song_audio_source: no duration for %s", song_id, exc_info=True
        )
    with get_db_session() as session:
        SongRepository(session).update(song_id, **updates)

    send_song_step("loudness", song_id, force=True)
    send_song_step("singing_map", song_id, force=True)
    logger.info(
        "upgrade_song_audio_source: %s now has audio-only audio (%s)",
        song_id,
        engine_type,
    )
    return "upgraded"
