"""A transcription that breaks is reported as failed, not as "no lyrics".

The player's Transcribe Lyrics button waits on the job, so a crash that ends as
"completed" leaves the singer looking at an empty screen with no reason given.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.db.models import JobStatus
from app.jobs.lane import run_task
from app.jobs.lyrics_dispatch import alignment_run_state, enqueue_song_alignment
from app.jobs.lyrics_tasks import _retime_from_asr, align_song_lyrics
from app.jobs.task_queue import task_queue
from app.services.lyrics_transcription import (
    TranscriptionFailedError,
    transcribe_lyrics_from_vocals,
)

SONG_ID = "song-transcription-failure"
TRANSCRIBE = "app.services.lyrics_transcription.transcribe_lyrics_from_vocals"


@pytest.fixture
def song(library, add_song):
    song_dir = library / SONG_ID
    song_dir.mkdir()
    (song_dir / "vocals.mp3").write_bytes(b"fake")
    add_song(SONG_ID)


def _run(**transcribe):
    """Align a song no source has lyrics for; return its result and how its job ended."""
    with (
        patch("app.jobs.lyrics_tasks._build_alignment_attempts", return_value=[]),
        patch("app.jobs.lyrics_tasks._resolve_song_language", return_value="en"),
        patch("app.jobs.lyrics_tasks._update_lyrics_alignment_job"),
        patch("app.jobs.lyrics_tasks._complete_lyrics_alignment_job") as complete,
        patch("app.jobs.lyrics_tasks.queue_vocal_range_if_ready"),
        patch(TRANSCRIBE, **transcribe),
    ):
        result = align_song_lyrics(SONG_ID)
    return result, complete.call_args.kwargs


def test_a_crash_fails_the_job_with_its_cause(song):
    result, job = _run(side_effect=TranscriptionFailedError("ImportError: broken"))

    assert result["status"] == "transcription_failed"
    assert job["status"] == JobStatus.FAILED
    assert job["error"] == "ImportError: broken"


def test_a_crash_is_not_an_answer_so_the_song_is_tried_again(song, fetch_song):
    _run(side_effect=TranscriptionFailedError("ImportError: broken"))
    assert fetch_song(SONG_ID).word_timing_version is None

    _run(return_value=None)
    assert fetch_song(SONG_ID).word_timing_version is not None


def test_someone_following_the_run_is_told_it_failed(song, fetch_song):
    queued = enqueue_song_alignment(fetch_song(SONG_ID), include_remote=False)
    task_id = queued["taskId"]
    assert alignment_run_state(SONG_ID, task_id)["state"] == "queued"

    with (
        patch("app.jobs.lyrics_tasks._build_alignment_attempts", return_value=[]),
        patch("app.jobs.lyrics_tasks._resolve_song_language", return_value="en"),
        patch(TRANSCRIBE, side_effect=TranscriptionFailedError("broken")),
    ):
        run_task(task_queue.claim(("lyrics",)))

    assert alignment_run_state(SONG_ID, task_id) == {
        "state": "failed",
        "outcome": "transcription_failed",
        "taskId": task_id,
    }


def test_hearing_no_words_is_a_finished_job(song):
    result, job = _run(return_value=None)

    assert result["status"] == "no_lyrics"
    assert job["status"] == JobStatus.COMPLETED


def test_a_crash_while_timing_plain_lyrics_leaves_them_untimed():
    with (
        patch("app.jobs.lyrics_tasks._update_lyrics_alignment_job"),
        patch(TRANSCRIBE, side_effect=TranscriptionFailedError("broken")),
    ):
        timed = _retime_from_asr(
            SONG_ID,
            [{"content": "la la", "source_type": "plain", "source": "db:plain"}],
            vocals_path=Path("vocals.mp3"),
            language="en",
            reason="plain_only",
        )
    assert timed is None


def test_whisperx_failing_to_load_raises_instead_of_reading_as_silence():
    def broken(*_args, **_kwargs):
        raise AttributeError("module has no attribute")

    whisperx = SimpleNamespace(load_model=broken)
    with (
        patch.dict("sys.modules", {"whisperx": whisperx}),
        patch("app.services.lyrics_transcription.load_sung_vocals_16k"),
    ):
        with pytest.raises(TranscriptionFailedError, match="AttributeError"):
            transcribe_lyrics_from_vocals(Path("/x/vocals.mp3"), device="cpu")
