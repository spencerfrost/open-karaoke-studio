"""The whole-song shift check that follows a song's lyrics being found.

Rows and files are real; the GPU sweep and alignment are mocked.
"""

import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from celery.exceptions import Retry

from app.db.database import SessionLocal
from app.db.models import DbSong, KaraokeSession, LyricsOption, SessionPlaybackState
from app.jobs.lrc_offset_tasks import (
    SHIFT_CHECK_WAIT_SECONDS,
    SongOnStage,
    check_lyrics_shift,
    check_song_lyrics_shift,
)
from app.services.file_service import FileService
from app.services.lrc_offset_layer import lrc_md5
from app.services.lyrics_offset import SweepInterrupted
from app.utils.clock import utc_now

SONG_ID = "song-shift-check"
LRC = "[00:10.00] hello world\n[00:15.00] good night"


def _alignment(start, score):
    words = [
        {
            "word": word,
            "start": start + i,
            "end": start + i + 0.5,
            "score": score,
            "line_index": i // 2,
        }
        for i, word in enumerate(["hello", "world", "good", "night"])
    ]
    return {
        "words": words,
        "mean_score": score,
        "language": "en",
        "word_count": 4,
        "line_count": 2,
        "aligned_at": "2026-12-06T00:00:00Z",
        "instrumental_intervals": [],
    }


@pytest.fixture
def song(add_song, db):
    add_song(
        SONG_ID,
        synced_lyrics=LRC,
        word_synced_lyrics=json.dumps(_alignment(10.0, 0.45)),
    )
    option = LyricsOption(
        song_id=SONG_ID,
        source="youtube_music",
        kind="synced",
        content=LRC,
        status="timed",
        timing=json.dumps({"found": {"lrc": LRC, "alignment": _alignment(10.0, 0.45)}}),
    )
    db.add(option)
    db.flush()
    db.get(DbSong, SONG_ID).lyrics_option_id = option.id
    db.commit()
    vocals = FileService().get_vocals_path(SONG_ID, ".mp3")
    vocals.parent.mkdir(parents=True, exist_ok=True)
    vocals.write_bytes(b"fake")
    yield
    vocals.unlink(missing_ok=True)


@pytest.fixture(autouse=True)
def sweep():
    """The sweep finds the lyrics 4 s early; nobody is waiting for lyrics."""
    found = {
        "shift": 4.0,
        "score": 0.7,
        "baseline_score": 0.45,
        "gain": 0.25,
        "scores": {0.0: 0.45, 4.0: 0.7},
    }
    with (
        patch(
            "app.services.lyrics_offset.sweep_lrc_offset", return_value=found
        ) as mock,
        patch(
            "app.services.lyrics_alignment.align_lyrics_to_vocals",
            return_value=_alignment(14.0, 0.7),
        ),
        patch(
            "app.jobs.lyrics_dispatch.someone_is_waiting_for_lyrics",
            return_value=False,
        ),
        patch("app.jobs.metadata_tasks.queue_vocal_range_if_ready"),
        patch("app.jobs._shared._complete_lyrics_alignment_job") as finished,
    ):
        mock.finished_job = finished
        yield mock


def _set_song(**fields):
    with SessionLocal() as session:
        song = session.get(DbSong, SONG_ID)
        for name, value in fields.items():
            setattr(song, name, value)
        session.commit()


def _load_on_stage(db, **fields):
    db.add(
        KaraokeSession(
            session_id="ABCD",
            display_code="ABCD",
            host_device_id="host",
            expires_at=utc_now() + timedelta(hours=5),
        )
    )
    db.flush()
    db.add(SessionPlaybackState(session_id="ABCD", current_song_id=SONG_ID, **fields))
    db.commit()


def test_a_clear_shift_is_applied_and_kept_on_the_option(song, fetch_song, sweep):
    assert check_lyrics_shift(SONG_ID) == "applied"

    stored = fetch_song(SONG_ID)
    assert stored.synced_lyrics.startswith("[00:14.00] hello world")
    payload = json.loads(stored.word_synced_lyrics)
    assert payload["offset_applied"] == 4.0
    assert payload["lyrics_source"] == f"youtube_music:{stored.lyrics_option_id}"
    with SessionLocal() as session:
        timing = json.loads(session.get(LyricsOption, stored.lyrics_option_id).timing)
    assert (timing["shift"], timing["gain"]) == (4.0, 0.25)
    assert timing["found"]["lrc"] == LRC
    assert timing["shifted"]["lrc"] == stored.synced_lyrics
    sweep.finished_job.assert_called_once()  # open apps load the new timing

    # Measured: another check doesn't sweep again.
    assert check_lyrics_shift(SONG_ID) == "no_shift"
    assert sweep.call_count == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"lyrics_hand_picked_at": utc_now()},
        {"lyrics_from_transcript": True},
        {"lyrics_option_id": None},
    ],
)
def test_picked_lyrics_and_transcripts_are_left_alone(song, fetch_song, sweep, fields):
    _set_song(**fields)

    assert check_lyrics_shift(SONG_ID) == "skipped"
    sweep.assert_not_called()
    assert fetch_song(SONG_ID).synced_lyrics == LRC


def test_the_shift_waits_until_the_song_is_off_the_stage(song, db, fetch_song, sweep):
    _load_on_stage(db)

    with pytest.raises(SongOnStage):
        check_lyrics_shift(SONG_ID)
    assert fetch_song(SONG_ID).synced_lyrics == LRC

    with SessionLocal() as session:
        session.query(SessionPlaybackState).one().current_song_id = None
        session.commit()
    assert check_lyrics_shift(SONG_ID) == "applied"
    assert sweep.call_count == 1


def test_a_song_that_starts_while_its_shift_is_aligned_isnt_moved(song, fetch_song):
    with (
        patch("app.jobs.lrc_offset_tasks._song_is_on_stage", side_effect=[False, True]),
        pytest.raises(SongOnStage),
    ):
        check_lyrics_shift(SONG_ID)

    assert fetch_song(SONG_ID).synced_lyrics == LRC


def test_a_session_left_open_doesnt_hold_the_shift_back(song, db):
    _load_on_stage(db, updated_at=utc_now() - timedelta(hours=2))

    assert check_lyrics_shift(SONG_ID) == "applied"


def test_lyrics_picked_while_the_shift_is_aligned_win(song, fetch_song):
    picked = "[00:01.00] other words"

    def align(*_, **kwargs):
        _set_song(synced_lyrics=picked, lyrics_hand_picked_at=utc_now())
        return _alignment(14.0, 0.7)

    with patch("app.jobs.lrc_offset_tasks.sweep_and_store", return_value="shift"):
        with patch(
            "app.jobs.lrc_offset_tasks._song_inputs",
            return_value={
                "lrc": LRC,
                "language": "en",
                "pending_shift": 4.0,
                "version": 99,
                "md5": lrc_md5(LRC),
            },
        ):
            with patch(
                "app.services.lyrics_alignment.align_lyrics_to_vocals",
                side_effect=align,
            ):
                assert check_lyrics_shift(SONG_ID) == "changed"

    assert fetch_song(SONG_ID).synced_lyrics == picked


@pytest.mark.parametrize(
    "raised, countdown",
    [
        (SweepInterrupted(), 0),
        (SongOnStage(), SHIFT_CHECK_WAIT_SECONDS),
        (RuntimeError("CUDA out of memory"), SHIFT_CHECK_WAIT_SECONDS),
    ],
)
def test_the_task_comes_back_later(raised, countdown):
    with (
        patch("app.jobs.lrc_offset_tasks.check_lyrics_shift", side_effect=raised),
        patch.object(check_song_lyrics_shift, "retry", return_value=Retry()) as retry,
        pytest.raises(Retry),
    ):
        check_song_lyrics_shift(SONG_ID)

    retry.assert_called_once_with(countdown=countdown)
