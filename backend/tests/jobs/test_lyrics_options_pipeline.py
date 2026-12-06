"""A song's lyrics come from every option found: all timed, the best shown, all kept."""

import json
from unittest.mock import patch

import pytest

from app.db.database import SessionLocal
from app.db.models import DbSong, LyricsOption, LyricsReport
from app.jobs.lyrics_tasks import align_song_lyrics, prefetch_song_lyrics
from app.services.lyrics_analysis import parse_lrc_lines
from app.services.lyrics_option_service import record_shifted_timing
from app.services.lyrics_options import FoundOption

SONG_ID = "song-lyrics-options"


def _lrc(*texts: str, start: float = 10.0) -> str:
    return "\n".join(
        f"[00:{int(start + i * 3):02d}.00]{text}" for i, text in enumerate(texts)
    )


YOUTUBE_LRC = _lrc("one two", "three four", "five six", "seven eight")
LRCLIB_LRC = _lrc("one two", "three four", "five six", "seven nine")
NETEASE_LRC = _lrc("other words", "from another", "song entirely", "really")


def _alignment_for(lrc: str, score: float) -> dict:
    words = []
    for line_index, line in enumerate(parse_lrc_lines(lrc)):
        for token in line["text"].split():
            words.append(
                {
                    "word": token,
                    "start": line["timestamp"] + len(words) * 0.1,
                    "end": line["timestamp"] + len(words) * 0.1 + 0.1,
                    "score": score,
                    "line_index": line_index,
                }
            )
    return {
        "words": words,
        "instrumental_intervals": [],
        "language": "en",
        "aligned_at": "2026-12-06T00:00:00+00:00",
        "word_count": len(words),
        "line_count": len(parse_lrc_lines(lrc)),
        "mean_score": score,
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


def _run(found, scores, *, task=align_song_lyrics):
    """Run a lyrics task with the sources returning `found`, each text aligning at `scores`."""

    def align(*, attempt, **_):
        for text, score in scores.items():
            if parse_lrc_lines(attempt["content"])[-1]["text"] == text:
                return _alignment_for(attempt["content"], score)
        return None

    with (
        patch("app.services.lyrics_option_service.find_options", return_value=found),
        patch("app.jobs.lyrics_tasks.run_alignment_attempt", side_effect=align),
    ):
        return task(SONG_ID)


def _options():
    with SessionLocal() as session:
        return {
            option.source: option
            for option in session.query(LyricsOption).filter_by(song_id=SONG_ID)
        }


def _found():
    return [
        FoundOption("lrclib", "synced", LRCLIB_LRC, "11", 200.0),
        FoundOption("youtube_music", "synced", YOUTUBE_LRC, "LyricFind", 201.0, True),
        FoundOption("netease", "synced", NETEASE_LRC),
    ]


def test_the_best_option_is_shown_not_the_first_that_passes(
    add_song, fetch_song, vocals
):
    add_song(SONG_ID, language="en", duration=200.0, video_id="vid123")

    # LRCLIB passes the bar but YouTube Music lines up better.
    result = _run(_found(), {"seven nine": 0.45, "seven eight": 0.7, "really": 0.2})

    assert result["status"] == "ok"
    options = _options()
    song = fetch_song(SONG_ID)
    assert song.lyrics_option_id == options["youtube_music"].id
    assert "seven eight" in song.synced_lyrics
    # Every option was timed and kept, ready to switch to.
    assert {o.status for o in options.values()} == {"timed"}
    assert options["youtube_music"].confidence > options["lrclib"].confidence
    assert options["lrclib"].confidence > options["netease"].confidence


def test_an_option_of_another_length_is_dropped_before_timing(
    add_song, fetch_song, vocals
):
    add_song(SONG_ID, language="en", duration=200.0, video_id="vid123")
    found = [
        FoundOption("lrclib", "synced", LRCLIB_LRC, "11", 260.0),
        FoundOption("youtube_music", "synced", YOUTUBE_LRC, None, 200.0, True),
    ]

    timed = []

    def align(*, attempt, **_):
        timed.append(attempt["source"])
        return _alignment_for(attempt["content"], 0.6)

    with (
        patch("app.services.lyrics_option_service.find_options", return_value=found),
        patch("app.jobs.lyrics_tasks.run_alignment_attempt", side_effect=align),
    ):
        align_song_lyrics(SONG_ID)

    options = _options()
    assert options["lrclib"].status == "dropped"
    assert options["lrclib"].drop_reason == "length_mismatch"
    assert timed == [f"youtube_music:{options['youtube_music'].id}"]


def test_the_winner_is_stored_before_its_shift_is_checked(
    add_song, fetch_song, vocals, shift_check_queue
):
    add_song(SONG_ID, language="en", duration=200.0, video_id="vid123")
    stored_when_queued = []
    shift_check_queue.side_effect = lambda song_id: stored_when_queued.append(
        fetch_song(song_id).word_synced_lyrics is not None
    )

    result = _run(_found(), {"seven eight": 0.7, "seven nine": 0.4})

    assert result["status"] == "ok"
    assert stored_when_queued == [True]


def test_a_transcript_isnt_checked_for_a_shift(add_song, vocals, shift_check_queue):
    _transcribed_song(add_song)

    result = _run([], {"seven ate": 0.6})

    assert result["source"].startswith("transcript:")
    shift_check_queue.assert_not_called()


@pytest.mark.parametrize("shifted_score, kept", [(0.8, True), (0.5, False)])
def test_a_shift_found_before_is_kept_while_it_still_helps(
    add_song, fetch_song, vocals, shift_check_queue, shifted_score, kept
):
    add_song(SONG_ID, language="en", duration=200.0, video_id="vid123")
    scores = {"seven eight": 0.7, "seven nine": 0.4}
    _run(_found(), scores)
    shifted_lrc = _lrc("one two", "three four", "five six", "seven eight", start=12)
    with SessionLocal() as session:
        song = session.get(DbSong, SONG_ID)
        record_shifted_timing(
            session,
            SONG_ID,
            song.lyrics_option_id,
            shift=2.0,
            gain=0.1,
            lrc=shifted_lrc,
            alignment=_alignment_for(shifted_lrc, 0.8),
        )
        session.commit()
    shift_check_queue.reset_mock()

    with patch(
        "app.services.lyrics_alignment.align_lyrics_to_vocals",
        side_effect=lambda lrc, *_, **__: _alignment_for(lrc, shifted_score),
    ):
        result = _run(_found(), scores)

    starts_at = "[00:12.00]" if kept else "[00:10.00]"
    assert fetch_song(SONG_ID).synced_lyrics.startswith(starts_at)
    assert result["status"] == ("offset_corrected" if kept else "ok")
    # A shift that stopped helping is looked for again.
    assert shift_check_queue.called is not kept


def test_lyrics_the_song_had_before_options_are_kept_as_one(
    add_song, fetch_song, vocals
):
    old = _lrc("old words", "from before", "kept here", "safely")
    add_song(
        SONG_ID, language="en", duration=200.0, video_id="vid123", synced_lyrics=old
    )

    _run(_found(), {"seven eight": 0.7, "safely": 0.3})

    options = _options()
    assert options["stored"].content == old
    assert fetch_song(SONG_ID).lyrics_option_id == options["youtube_music"].id


def test_the_add_time_search_shows_the_most_confident_synced_option(
    add_song, fetch_song
):
    add_song(SONG_ID, language="en", duration=200.0, video_id="vid123")

    result = _run(_found(), {}, task=prefetch_song_lyrics)

    assert result["status"] == "persisted"
    song = fetch_song(SONG_ID)
    assert song.synced_lyrics.endswith("seven eight")
    assert song.lyrics_option_id == _options()["youtube_music"].id


TRANSCRIPT_LRC = _lrc("wun too", "free for", "five sicks", "seven ate")
PLAIN_WORDS = "one two\nthree four\nfive six\nseven eight"


def _transcribed_song(add_song):
    add_song(
        SONG_ID,
        language="en",
        duration=200.0,
        video_id="vid123",
        synced_lyrics=TRANSCRIPT_LRC,
        lyrics_from_transcript=True,
    )


def _retime_plain(calls, *, fits=True):
    """A stand-in for _retime_from_asr that times the first attempt it's given."""

    def retime(song_id, attempts, **_):
        calls.append([a["source"] for a in attempts])
        if not fits:
            return None
        from app.db.database import get_db_session
        from app.db.models import DbSong

        attempt = attempts[0]
        lrc = _lrc(*attempt["content"].splitlines())
        alignment = _alignment_for(lrc, 0.7)
        with get_db_session() as session:
            song = session.get(DbSong, song_id)
            song.plain_lyrics = attempt["content"]
            song.synced_lyrics = lrc
            song.word_synced_lyrics = json.dumps(alignment)
            song.lyrics_from_transcript = False
            session.commit()
        return {
            "attempt": attempt,
            "plan": {"match_ratio": 0.8},
            "result": alignment,
            "asr_source": "asr:whisperx",
        }

    return retime


def test_real_plain_lyrics_are_timed_and_shown_over_the_ai_transcript(
    add_song, fetch_song, vocals
):
    _transcribed_song(add_song)
    found = [
        FoundOption("youtube_music", "plain", PLAIN_WORDS, "LyricFind", 200.0, True)
    ]
    calls = []

    with (
        patch("app.services.lyrics_option_service.find_options", return_value=found),
        patch(
            "app.jobs.lyrics_tasks._retime_from_asr",
            side_effect=_retime_plain(calls),
        ),
    ):
        result = align_song_lyrics(SONG_ID)

    options = _options()
    ytm = options["youtube_music"]
    assert result["status"] == "retimed"
    assert result["reason"] == "plain_over_transcript"
    # Only the found lyrics were offered for timing, not the transcript.
    assert calls == [[f"youtube_music:{ytm.id}"]]
    song = fetch_song(SONG_ID)
    assert song.lyrics_option_id == ytm.id
    assert not song.lyrics_from_transcript
    assert "seven eight" in song.synced_lyrics
    # The timing is kept on the option, and the transcript is still one to switch to.
    assert ytm.status == "timed"
    assert options["transcript"].content == TRANSCRIPT_LRC


def test_the_ai_transcript_stays_when_no_found_lyrics_fit_the_singing(
    add_song, fetch_song, vocals
):
    _transcribed_song(add_song)
    found = [FoundOption("genius", "plain", "other\nwords\nentirely\nhere", None)]
    calls = []

    def align(*, attempt, **_):
        return _alignment_for(attempt["content"], 0.6)

    with (
        patch("app.services.lyrics_option_service.find_options", return_value=found),
        patch(
            "app.jobs.lyrics_tasks._retime_from_asr",
            side_effect=_retime_plain(calls, fits=False),
        ),
        patch("app.jobs.lyrics_tasks.run_alignment_attempt", side_effect=align),
    ):
        result = align_song_lyrics(SONG_ID)

    assert len(calls) == 1
    assert result["status"] == "ok"
    song = fetch_song(SONG_ID)
    assert song.synced_lyrics == TRANSCRIPT_LRC
    assert song.lyrics_option_id == _options()["transcript"].id


def test_a_transcript_timed_before_is_ranked_by_what_was_known_before_listening(
    add_song, fetch_song, vocals
):
    # The transcript was timed on an earlier run, so its stored confidence
    # already holds its alignment score; that mustn't count twice.
    add_song(
        SONG_ID,
        language="en",
        duration=200.0,
        video_id="vid123",
        synced_lyrics=TRANSCRIPT_LRC,
        word_synced_lyrics=json.dumps(_alignment_for(TRANSCRIPT_LRC, 0.64)),
        lyrics_from_transcript=True,
    )
    found = [FoundOption("youtube_music", "synced", YOUTUBE_LRC, None, 200.0, True)]

    result = _run(found, {"seven eight": 0.5, "seven ate": 0.64})

    assert result["status"] == "ok"
    song = fetch_song(SONG_ID)
    assert song.lyrics_option_id == _options()["youtube_music"].id
    assert not song.lyrics_from_transcript


@pytest.mark.parametrize(
    "broken, kept", [({}, True), ({"lyrics_from_transcript": True}, False)]
)
def test_a_library_run_keeps_lyrics_that_work(
    add_song, fetch_song, vocals, shift_check_queue, broken, kept
):
    old = _lrc("old words", "from before", "kept here", "safely")
    timing = json.dumps(_alignment_for(old, 0.5))
    fields = {"synced_lyrics": old, "word_synced_lyrics": timing, **broken}
    add_song(SONG_ID, language="en", duration=200.0, video_id="vid123", **fields)

    result = _run(
        _found(),
        {"seven eight": 0.9, "seven nine": 0.4, "safely": 0.5},
        task=lambda song_id: align_song_lyrics(song_id, keep_working=True),
    )

    song = fetch_song(SONG_ID)
    assert (result["status"] == "options_only") is kept
    assert (song.synced_lyrics == old and song.word_synced_lyrics == timing) is kept
    assert song.word_timing_version is None or not kept
    # The better copy is timed and ready to switch to either way.
    assert _options()["youtube_music"].status == "timed"
    assert shift_check_queue.called is not kept


def test_a_library_run_still_replaces_reported_lyrics(add_song, fetch_song, vocals, db):
    old = _lrc("old words", "from before", "kept here", "safely")
    add_song(
        SONG_ID,
        language="en",
        duration=200.0,
        video_id="vid123",
        synced_lyrics=old,
        word_synced_lyrics=json.dumps(_alignment_for(old, 0.5)),
    )
    db.add(LyricsReport(song_id=SONG_ID, kind="words", words_key="k", report_count=1))
    db.commit()

    _run(
        _found(),
        {"seven eight": 0.9, "safely": 0.5},
        task=lambda song_id: align_song_lyrics(song_id, keep_working=True),
    )

    assert "seven eight" in fetch_song(SONG_ID).synced_lyrics
