# backend/app/jobs/celery_app.py
import logging
import multiprocessing

from celery import Celery  # type: ignore
from celery.signals import worker_init, worker_ready  # type: ignore
from dotenv import load_dotenv

from app.config import get_config
from app.config.logging import send_worker_logs_to_celery_file, setup_logging

logger = logging.getLogger(__name__)

try:
    if multiprocessing.get_start_method(allow_none=True) != "spawn":
        multiprocessing.set_start_method("spawn", force=True)
except RuntimeError:
    pass

load_dotenv()
config = get_config()
logging_config = setup_logging(config)


# The API imports this module too (to send tasks); only a worker starting up
# fires worker_init, so only workers move their logs to celery.log.
@worker_init.connect
def _send_logs_to_celery_file(**_kwargs):
    send_worker_logs_to_celery_file()


broker_url = config.CELERY_BROKER_URL
result_backend = config.CELERY_RESULT_BACKEND

celery = Celery(
    "app",
    broker=broker_url,
    backend=result_backend,
    include=[
        "app.jobs.audio_tasks",
        "app.jobs.audio_source_tasks",
        "app.jobs.lyrics_tasks",
        "app.jobs.lyrics_line_tasks",
        "app.jobs.lrc_offset_tasks",
        "app.jobs.batch_tasks",
        "app.jobs.metadata_tasks",
        "app.jobs.lyrics_dispatch",
    ],
)

celery_logging_config = logging_config.configure_celery_logging()
celery.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    broker_connection_retry=True,
    broker_connection_retry_on_startup=True,
    # A worker on more than one queue always checks them in sorted order, so
    # "audio" is emptied before "audio_backfill" and "lyrics" before
    # "lyrics_backfill" (the default round-robin would interleave them).
    broker_transport_options={"queue_order_strategy": "sorted"},
    # What a song needs before it can be sung (separation, lyrics) has a queue
    # and a worker of its own; everything else waits on "enrichment" and can
    # never hold them up. See celery_workers.sh.
    task_routes={
        "process_youtube_job": {"queue": "audio"},
        "process_audio_job": {"queue": "audio"},
        # Library-wide re-downloads: the audio worker takes these only when
        # "audio" is empty (queue_order_strategy above).
        "upgrade_song_audio_source": {"queue": "audio_backfill"},
        # Everything else defaults to the 'enrichment' queue
        "fetch_song_artwork": {"queue": "enrichment"},
        "detect_song_loudness": {"queue": "enrichment"},
        "detect_song_singing_map": {"queue": "enrichment"},
        "detect_song_vocal_range": {"queue": "enrichment"},
        "detect_song_album_art_video": {"queue": "enrichment"},
        "update_song_step": {"queue": "enrichment"},
        "align_song_lyrics": {"queue": "lyrics"},
        "align_lyrics_words": {"queue": "lyrics"},
        "check_song_lyrics_shift": {"queue": "lyrics_backfill"},
        "fingerprint_single_song": {"queue": "enrichment"},
        "enrich_song_artist_credits": {"queue": "enrichment"},
        "batch_fingerprint_songs": {"queue": "enrichment"},
        "batch_backfill_duration": {"queue": "enrichment"},
        "batch_detect_album_art_videos": {"queue": "enrichment"},
        "batch_backfill_vocal_range": {"queue": "enrichment"},
        "batch_backfill_loudness": {"queue": "enrichment"},
        "batch_backfill_singing_map": {"queue": "enrichment"},
        "batch_fetch_artist_images": {"queue": "enrichment"},
        "batch_fetch_albums": {"queue": "enrichment"},
        "batch_align_lyrics": {"queue": "enrichment"},
        "batch_rebuild_artist_credits": {"queue": "enrichment"},
        "batch_sweep_lrc_offsets": {"queue": "enrichment"},
        "batch_split_long_lyric_lines": {"queue": "enrichment"},
        "batch_upgrade_audio_source": {"queue": "enrichment"},
        # Runs on the worker that aligned lyrics, after the song it's on.
        "release_gpu_memory": {"queue": "lyrics"},
    },
    task_default_queue="enrichment",
    **celery_logging_config,
)


@worker_ready.connect
def _recover_interrupted_work(sender, **kwargs):
    """A worker starting means its previous run is gone, along with what it held.

    Single-song jobs it was running are failed; library-wide batch runs carry
    on from where they got to.
    """
    from app.jobs._batch_runs import resume_interrupted_runs
    from app.utils.cleanup_jobs import fail_interrupted_jobs

    queues = list(sender.app.amqp.queues.consume_from.keys())
    try:
        fail_interrupted_jobs(queues)
    except Exception:
        logger.error("Could not fail interrupted jobs", exc_info=True)
    try:
        resume_interrupted_runs(queues)
    except Exception:
        logger.error("Could not resume interrupted batch runs", exc_info=True)
