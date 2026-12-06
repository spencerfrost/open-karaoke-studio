"""Songs remember that their lyrics are an AI transcript of the recording.

The ASR fallback sets `lyrics_from_transcript`; lyrics from a lyrics site
clear it; re-timing the song's own stored text (a `db:*` source) keeps it.
"""

from contextlib import ExitStack
from unittest.mock import patch

import pytest

from app.jobs.lyrics_tasks import _persist_initial_lyrics_candidate, align_song_lyrics

SONG_ID = "song-lyrics-from-transcript"
LRC = "[00:01.00]hello world"


def _alignment(*words: str, score: float = 0.8) -> dict:
    return {
        "words": [
            {
                "word": word,
                "start": 1.0 + i * 0.4,
                "end": 1.3 + i * 0.4,
                "score": score,
                "line_index": 0,
            }
            for i, word in enumerate(words)
        ],
        "instrumental_intervals": [],
        "language": "en",
        "aligned_at": "2026-12-05T00:00:00+00:00",
        "word_count": len(words),
        "line_count": 1,
        "mean_score": score,
    }


def _transcription(*words: str) -> dict:
    return {
        "plain_lyrics": " ".join(words),
        "synced_lyrics": "[00:01.00]" + " ".join(words),
        "alignment": _alignment(*words, score=0.9),
        "asr_provider": "whisperx",
        "asr_model": "small",
    }


def _attempt(content: str, source_type: str, source: str) -> dict:
    return {
        "content": content,
        "source_type": source_type,
        "source": source,
        "persist": False,
    }


@pytest.fixture
def vocals(library):
    song_dir = library / SONG_ID
    song_dir.mkdir()
    (song_dir / "vocals.mp3").write_bytes(b"fake")


@pytest.fixture(autouse=True)
def job_progress():
    with (
        patch("app.jobs.lyrics_tasks._update_lyrics_alignment_job"),
        patch("app.jobs.lyrics_tasks._complete_lyrics_alignment_job"),
    ):
        yield


def _run(attempts, *, transcription=None, attempt_alignment=None, retimed=None):
    with ExitStack() as stack:
        for target, value in (
            (
                "app.services.lyrics_transcription.transcribe_lyrics_from_vocals",
                transcription,
            ),
            ("app.services.lyrics_alignment.align_line_chunks", retimed),
            ("app.services.lyrics_alignment.align_lyrics_to_vocals", retimed),
            ("app.jobs.lyrics_tasks.run_alignment_attempt", attempt_alignment),
            ("app.jobs.lyrics_tasks._build_alignment_attempts", attempts),
            ("app.jobs.lyrics_tasks._apply_offset_correction", None),
        ):
            stack.enter_context(patch(target, return_value=value))
        return align_song_lyrics(SONG_ID)


def test_a_transcript_stored_by_the_asr_fallback_is_flagged(
    add_song, fetch_song, vocals
):
    add_song(SONG_ID, language="en")

    result = _run([], transcription=_transcription("hello", "world"))

    assert result["source"] == "asr:whisperx"
    assert fetch_song(SONG_ID).lyrics_from_transcript is True


def test_lyrics_site_lyrics_replacing_a_transcript_clear_the_flag(
    add_song, fetch_song, vocals
):
    add_song(SONG_ID, language="en", synced_lyrics=LRC, lyrics_from_transcript=True)

    result = _run(
        [_attempt("[00:01.00]hello there world", "synced", "lrclib:synced")],
        attempt_alignment=_alignment("hello", "there", "world"),
    )

    assert result["status"] == "ok"
    saved = fetch_song(SONG_ID)
    assert saved.synced_lyrics == "[00:01.00]hello there world"
    assert saved.lyrics_from_transcript is False


def test_re_timing_the_stored_transcript_keeps_the_flag(add_song, fetch_song, vocals):
    add_song(SONG_ID, language="en", synced_lyrics=LRC, lyrics_from_transcript=True)

    result = _run(
        [_attempt(LRC, "synced", "db:synced")],
        attempt_alignment=_alignment("hello", "world"),
    )

    assert result["status"] == "ok"
    saved = fetch_song(SONG_ID)
    assert saved.word_synced_lyrics is not None
    assert saved.lyrics_from_transcript is True


def test_plain_lyrics_from_a_site_timed_from_asr_clear_the_flag(
    add_song, fetch_song, vocals
):
    add_song(SONG_ID, language="en", synced_lyrics=LRC, lyrics_from_transcript=True)

    result = _run(
        [_attempt("hello world", "plain", "lrclib:plain")],
        transcription=_transcription("hello", "world"),
        retimed=_alignment("hello", "world"),
    )

    assert result["status"] == "retimed"
    assert fetch_song(SONG_ID).lyrics_from_transcript is False


def test_a_site_candidate_stored_into_empty_columns_clears_the_flag(
    add_song, fetch_song
):
    add_song(SONG_ID, lyrics_from_transcript=True)

    _persist_initial_lyrics_candidate(
        SONG_ID,
        {"content": "hello world", "source_type": "plain", "source": "lrclib:plain"},
    )

    saved = fetch_song(SONG_ID)
    assert saved.plain_lyrics == "hello world"
    assert saved.lyrics_from_transcript is False
