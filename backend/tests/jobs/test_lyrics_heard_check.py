"""The check of a song's lyrics against the singing.

Rows and files are real; transcription and alignment are mocked. The fake
aligner puts each line's words where the LRC says the line starts.
"""

import json
from unittest.mock import patch

import pytest

from app.db.database import SessionLocal
from app.db.models import DbSong, LyricsOption, LyricsReport
from app.jobs.lrc_offset_tasks import SongOnStage
from app.jobs.lyrics_heard_tasks import check_lyrics_heard, check_song_lyrics_heard
from app.jobs.task_queue import Retry
from app.services import lyrics_heard
from app.services.file_service import FileService
from app.services.lyrics_analysis import parse_lrc_lines
from app.services.lyrics_offset import SweepInterrupted
from app.services.lyrics_option_service import read_timing
from app.services.lyrics_options import FoundOption
from app.services.lyrics_transcription import TranscriptionFailedError
from app.utils.clock import utc_now

SONG_ID = "song-heard-check"
LINES = [f"alpha{i} bravo{i} charlie{i} delta{i}" for i in range(10)]


def _lrc(start):
    return "\n".join(
        f"[{(start + 5 * i) // 60:02d}:{(start + 5 * i) % 60:02d}.00]{line}"
        for i, line in enumerate(LINES)
    )


SUNG = _lrc(20)
LATE = _lrc(50)


def _align(lrc, *args, **kwargs):
    words = [
        {
            "word": word,
            "start": line["timestamp"] + 0.3 * j,
            "end": line["timestamp"] + 0.3 * j + 0.2,
            "score": 0.6,
            "line_index": line["line_index"],
        }
        for line in parse_lrc_lines(lrc)
        for j, word in enumerate(line["text"].split())
    ]
    return {
        "words": words,
        "mean_score": 0.6,
        "language": "en",
        "word_count": len(words),
        "line_count": len(LINES),
        "aligned_at": "2026-12-06T00:00:00Z",
        "instrumental_intervals": [],
    }


def _found(source, content):
    return FoundOption(source=source, kind="synced", content=content)


@pytest.fixture
def song(add_song):
    add_song(
        SONG_ID,
        synced_lyrics=LATE,
        word_synced_lyrics=json.dumps(_align(LATE)),
        language="en",
    )
    vocals = FileService().get_vocals_path(SONG_ID, ".mp3")
    vocals.parent.mkdir(parents=True, exist_ok=True)
    vocals.write_bytes(b"fake")
    yield
    vocals.unlink(missing_ok=True)


@pytest.fixture(autouse=True)
def listening():
    """The vocals are sung as in SUNG; only re-aligned copies can fix LATE."""
    with (
        patch(
            "app.services.lyrics_transcription.transcribe_lyrics_from_vocals",
            return_value={"alignment": _align(SUNG)},
        ) as transcribe,
        patch(
            "app.services.lyrics_alignment.align_lyrics_to_vocals", side_effect=_align
        ),
        patch("app.services.lyrics_alignment.align_line_chunks", return_value=None),
        patch(
            "app.services.lyrics_language.supports_word_alignment", return_value=True
        ),
        patch(
            "app.jobs.lyrics_dispatch.someone_is_waiting_for_lyrics",
            return_value=False,
        ),
        patch("app.jobs.metadata_tasks.queue_vocal_range_if_ready"),
        patch("app.jobs._shared._complete_lyrics_alignment_job"),
    ):
        yield transcribe


def _set_song(**fields):
    with SessionLocal() as session:
        song = session.get(DbSong, SONG_ID)
        for name, value in fields.items():
            setattr(song, name, value)
        session.commit()


def _read():
    with SessionLocal() as session:
        song = session.get(DbSong, SONG_ID)
        options = session.query(LyricsOption).filter_by(song_id=SONG_ID).all()
        return {
            "lrc": song.synced_lyrics,
            "layer": lyrics_heard.read_layer(song),
            "missing": SONG_ID in lyrics_heard.select_ids(session, "missing"),
            "covered": SONG_ID in lyrics_heard.select_ids(session, "all"),
            "shown": next((o for o in options if o.id == song.lyrics_option_id), None),
            "timings": {
                o.id: (o.source, (read_timing(o).get("found") or {}).get("lrc"))
                for o in options
            },
        }


def _first_line_at(lrc):
    return parse_lrc_lines(lrc)[0]["timestamp"]


def test_lyrics_on_time_are_left_alone(song):
    _set_song(synced_lyrics=SUNG, word_synced_lyrics=json.dumps(_align(SUNG)))
    with patch("app.services.lyrics_option_service.find_options") as search:
        assert check_lyrics_heard(SONG_ID) == "good"
    search.assert_not_called()
    after = _read()
    assert after["lrc"] == SUNG
    assert not after["missing"]


def test_switches_to_a_copy_that_fits_and_keeps_the_old_one(song):
    assert _read()["missing"]
    with patch(
        "app.services.lyrics_option_service.find_options",
        return_value=[_found("youtube_music", SUNG)],
    ):
        assert check_lyrics_heard(SONG_ID) == "switched"
    after = _read()
    assert _first_line_at(after["lrc"]) == 20
    assert after["shown"].source == "youtube_music"
    assert after["shown"].status == "timed"
    assert ("stored", LATE) in after["timings"].values()
    assert after["layer"]["now"]["heard"] == 0
    assert after["layer"]["best"]["heard"] == 1
    assert not after["missing"]


def test_a_copy_dropped_for_its_length_can_still_win(song):
    _set_song(duration=90)
    other = FoundOption(
        source="lrclib", kind="synced", content=SUNG, listed_duration=200
    )
    with patch("app.services.lyrics_option_service.find_options", return_value=[other]):
        assert check_lyrics_heard(SONG_ID) == "switched"
    after = _read()
    assert (after["shown"].source, after["shown"].drop_reason) == ("lrclib", None)


def test_moves_the_lyrics_when_no_other_copy_fits(song):
    assert check_lyrics_heard(SONG_ID) == "switched"
    after = _read()
    assert abs(_first_line_at(after["lrc"]) - 20) <= 0.5
    assert after["shown"].source == "recording"
    assert after["layer"]["best"]["how"] == "shifted"
    assert ("stored", LATE) in after["timings"].values()


def test_the_replaced_timing_is_kept_when_its_own_option_wins(song, db):
    """The option on screen was moved by mistake: its own times were right."""
    option = LyricsOption(
        song_id=SONG_ID,
        source="lrclib",
        kind="synced",
        content=SUNG,
        words_key=lyrics_heard_key(),
        status="timed",
    )
    db.add(option)
    db.commit()
    _set_song(lyrics_option_id=option.id)
    assert check_lyrics_heard(SONG_ID) == "switched"
    after = _read()
    assert after["shown"].id == option.id
    assert _first_line_at(after["timings"][option.id][1]) == 20
    assert ("stored", LATE) in after["timings"].values()


def lyrics_heard_key():
    from app.services.lyrics_retiming import lyrics_words_key

    return lyrics_words_key(SUNG, "synced")


def test_hand_picked_and_ai_lyrics_are_skipped(song, listening):
    _set_song(lyrics_hand_picked_at=utc_now())
    assert check_lyrics_heard(SONG_ID) == "skipped"
    assert not _read()["covered"]
    _set_song(lyrics_hand_picked_at=None, lyrics_from_transcript=True)
    assert check_lyrics_heard(SONG_ID) == "skipped"
    assert not _read()["covered"]
    listening.assert_not_called()


def test_a_pick_while_it_runs_wins(song):
    def pick(*args, **kwargs):
        _set_song(lyrics_hand_picked_at=utc_now())
        return []

    with patch("app.services.lyrics_option_service.find_options", side_effect=pick):
        assert check_lyrics_heard(SONG_ID) == "changed"
    assert _read()["lrc"] == LATE


def test_waits_for_the_stage_without_listening_again(song, listening):
    with patch("app.jobs.lrc_offset_tasks._song_is_on_stage", return_value=True):
        with pytest.raises(SongOnStage):
            check_lyrics_heard(SONG_ID)
        with pytest.raises(Retry):
            check_song_lyrics_heard(SONG_ID)
    after = _read()
    assert after["lrc"] == LATE
    assert after["missing"]
    assert check_lyrics_heard(SONG_ID) == "switched"
    assert listening.call_count == 1


def test_makes_way_for_someone_waiting(song):
    with pytest.raises(SweepInterrupted):
        check_lyrics_heard(SONG_ID, should_stop=lambda: True)
    assert _read()["lrc"] == LATE


def test_a_checked_song_isnt_checked_again_until_something_changes(song, listening):
    check_lyrics_heard(SONG_ID)
    assert check_lyrics_heard(SONG_ID) == "checked"
    assert check_lyrics_heard(SONG_ID, again=True) == "good"
    assert listening.call_count == 1
    # New audio is listened to again.
    FileService().get_vocals_path(SONG_ID, ".mp3").write_bytes(b"new vocals")
    assert check_lyrics_heard(SONG_ID) == "good"
    assert listening.call_count == 2


def test_too_little_heard_says_nothing(song, listening):
    few = _align(SUNG)
    few["words"] = few["words"][:10]
    listening.return_value = {"alignment": few}
    assert check_lyrics_heard(SONG_ID) == "cant_tell"
    after = _read()
    assert after["lrc"] == LATE
    assert not after["missing"]


OTHER = "\n".join(
    f"[00:{10 + 4 * i}.00]electric{i} city{i} under{i} thunder{i}" for i in range(10)
)


def _song_rows(model):
    with SessionLocal() as session:
        return session.query(model).filter_by(song_id=SONG_ID).all()


@pytest.fixture
def realign():
    with patch("app.jobs.lyrics_dispatch.enqueue_song_alignment") as mock:
        yield mock


def test_another_songs_lyrics_are_rejected_and_looked_for_again(
    song, listening, realign, monkeypatch
):
    monkeypatch.setattr(lyrics_heard, "WRONG_SONG_MIN_PHRASES", 20)
    _set_song(synced_lyrics=OTHER, word_synced_lyrics=json.dumps(_align(OTHER)))
    assert check_lyrics_heard(SONG_ID) == "wrong_song"
    reports = _song_rows(LyricsReport)
    assert [(r.kind, r.reporter_name) for r in reports] == [("words", "Lyrics check")]
    assert reports[0].reported_synced_lyrics == OTHER
    assert realign.call_args.kwargs == {"include_remote": True, "background": True}
    # Nothing is taken off the screen until there's something to replace it.
    assert _read()["lrc"] == OTHER
    assert check_lyrics_heard(SONG_ID) == "checked"


def test_another_songs_lyrics_wait_for_the_stage_too(
    song, listening, realign, monkeypatch
):
    monkeypatch.setattr(lyrics_heard, "WRONG_SONG_MIN_PHRASES", 20)
    _set_song(synced_lyrics=OTHER, word_synced_lyrics=json.dumps(_align(OTHER)))
    with patch("app.jobs.lrc_offset_tasks._song_is_on_stage", return_value=True):
        with pytest.raises(SongOnStage):
            check_lyrics_heard(SONG_ID)
    assert _song_rows(LyricsReport) == []
    realign.assert_not_called()


def test_a_new_version_doesnt_try_the_same_copies_again(song, realign):
    _set_song(synced_lyrics=OTHER, word_synced_lyrics=json.dumps(_align(OTHER)))
    assert check_lyrics_heard(SONG_ID) == "no_better"
    _set_song(lyrics_heard_version=lyrics_heard.LYRICS_HEARD_VERSION - 1)
    assert _read()["missing"]
    with patch("app.services.lyrics_option_service.find_options") as search:
        assert check_lyrics_heard(SONG_ID) == "no_better"
    search.assert_not_called()
    assert not _read()["missing"]


def test_web_lyrics_were_checked_when_found(song, listening):
    payload = {**_align(LATE), "lyrics_source": "web:12"}
    _set_song(word_synced_lyrics=json.dumps(payload))
    assert check_lyrics_heard(SONG_ID) == "web"
    listening.assert_not_called()
    assert not _read()["missing"]


def test_a_crashed_transcription_is_an_error_and_changes_nothing(song, listening):
    before = _read()
    listening.side_effect = TranscriptionFailedError("broken")
    assert check_lyrics_heard(SONG_ID) == "error"
    assert _read() == before
