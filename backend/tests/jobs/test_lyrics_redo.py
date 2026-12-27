"""Redo AI lyrics: what happens to a song's lyrics when it's transcribed again.

Rows and files are real; only the transcription is mocked.
"""

import json
from datetime import timedelta
from unittest.mock import patch

import pytest

from app.db.database import SessionLocal
from app.db.models import (
    DbSong,
    Job,
    JobStatus,
    JobStep,
    KaraokeSession,
    LyricsLineFix,
    LyricsOption,
    LyricsReport,
    SessionPlaybackState,
)
from app.jobs import lyrics_dispatch
from app.jobs._batch_runs import tracked_run
from app.jobs.lyrics_redo_tasks import nobody_is_waiting, redo_song_lyrics
from app.repositories import JobRepository
from app.repositories.batch_run_repository import BatchRunRepository
from app.services.batch_jobs import select_ids
from app.services.file_service import FileService
from app.services.lyrics_analysis import parse_lrc_lines
from app.services.lyrics_option_service import (
    attempts_from_options,
    list_options,
    read_timing,
    use_option,
)
from app.services.lyrics_retiming import lyrics_words_key
from app.services.lyrics_transcription import TranscriptionFailedError
from app.utils.clock import utc_now

SONG_ID = "song-redo"
TURBO = "large-v3-turbo"
OLD = "[00:10.00]hello whirled\n[00:14.00]sing it loud\n[00:18.00]all knight long"
NEW = "[00:10.10]hello world\n[00:14.10]sing it loud\n[00:18.10]all night long"


def _timed(lrc, model="small"):
    words = [
        {
            "word": word,
            "start": line["timestamp"] + 0.5 * j,
            "end": line["timestamp"] + 0.5 * j + 0.4,
            "score": 0.8,
            "line_index": index,
        }
        for index, line in enumerate(parse_lrc_lines(lrc))
        for j, word in enumerate(line["text"].split())
    ]
    return {
        "words": words,
        "mean_score": 0.8,
        "language": "en",
        "word_count": len(words),
        "line_count": len(parse_lrc_lines(lrc)),
        "aligned_at": "2026-12-07T00:00:00Z",
        "instrumental_intervals": [],
        "lyrics_source": "asr:whisperx",
        "asr_provider": "whisperx",
        "asr_model": model,
    }


def _plain(lrc):
    return "\n".join(line["text"] for line in parse_lrc_lines(lrc))


def _transcription(lrc):
    return {
        "synced_lyrics": lrc,
        "plain_lyrics": _plain(lrc),
        "alignment": _timed(lrc, TURBO),
        "asr_provider": "whisperx",
        "asr_model": TURBO,
    }


@pytest.fixture
def song(add_song):
    add_song(
        SONG_ID,
        synced_lyrics=OLD,
        plain_lyrics=_plain(OLD),
        word_synced_lyrics=json.dumps(_timed(OLD)),
        lyrics_from_transcript=True,
        language="en",
    )
    vocals = FileService().get_vocals_path(SONG_ID, ".mp3")
    vocals.parent.mkdir(parents=True, exist_ok=True)
    vocals.write_bytes(b"fake")
    yield SONG_ID
    vocals.unlink(missing_ok=True)


@pytest.fixture(autouse=True)
def transcribe():
    with (
        patch(
            "app.services.lyrics_transcription.transcribe_lyrics_from_vocals",
            return_value=_transcription(NEW),
        ) as mock,
        patch("app.jobs.metadata_tasks.queue_vocal_range_if_ready"),
    ):
        yield mock


def _put_on_stage():
    with SessionLocal() as db:
        db.add(
            KaraokeSession(
                session_id="LIVE",
                display_code="LIVE",
                host_device_id="stage",
                is_active=True,
                expires_at=utc_now() + timedelta(hours=1),
            )
        )
        db.add(
            SessionPlaybackState(
                session_id="LIVE",
                current_song_id=SONG_ID,
                # Paused over a long break.
                updated_at=utc_now() - timedelta(hours=3),
            )
        )
        db.commit()


def _set_song(**fields):
    with SessionLocal() as db:
        row = db.get(DbSong, SONG_ID)
        for name, value in fields.items():
            setattr(row, name, value)
        db.commit()


def _options():
    with SessionLocal() as db:
        rows = db.query(LyricsOption).filter_by(song_id=SONG_ID).all()
        return {row.content: row for row in rows}


def _timing_lrc(content):
    with SessionLocal() as db:
        row = db.query(LyricsOption).filter_by(song_id=SONG_ID, content=content).one()
        return read_timing(row)["found"]["lrc"]


def _redo(**kwargs):
    return redo_song_lyrics(SONG_ID, **kwargs)


def test_a_waiting_song_gets_the_new_lyrics(song, fetch_song, transcribe):
    assert _redo() == "replaced"

    row = fetch_song(SONG_ID)
    assert row.synced_lyrics == NEW
    assert row.plain_lyrics == _plain(NEW)
    assert json.loads(row.word_synced_lyrics)["words"][1]["word"] == "world"
    assert row.lyrics_from_transcript is True
    assert row.lyrics_hand_picked_at is None
    options = _options()
    assert {o.source for o in options.values()} == {"transcript"}
    assert row.lyrics_option_id == options[NEW].id
    assert _timing_lrc(OLD) == OLD
    # The default model: the caller names none.
    assert set(transcribe.call_args.kwargs) == {"vocals_path", "language"}


def test_switching_back_brings_the_old_lyrics(song, fetch_song):
    _redo()
    with SessionLocal() as db:
        use_option(db, db.get(DbSong, SONG_ID), _options()[OLD].id, via="dropdown")
    row = fetch_song(SONG_ID)
    assert row.synced_lyrics == OLD
    assert row.word_synced_lyrics
    assert row.lyrics_from_transcript is True


def test_old_lyrics_kept_before_transcripts_were_marked_stay_ai_lyrics(song):
    with SessionLocal() as db:
        db.add(
            LyricsOption(
                song_id=SONG_ID,
                source="stored",
                kind="synced",
                content=OLD,
                words_key=lyrics_words_key(OLD, "synced"),
                status="found",
            )
        )
        db.commit()
    _redo()
    assert _options()[OLD].source == "transcript"


def test_the_song_on_stage_keeps_its_words(song, fetch_song):
    _put_on_stage()
    assert _redo() == "saved_copy"

    row = fetch_song(SONG_ID)
    assert row.synced_lyrics == OLD
    assert row.plain_lyrics == _plain(OLD)
    assert row.lyrics_option_id == _options()[OLD].id
    assert _timing_lrc(NEW) == NEW


def test_a_song_that_starts_during_the_redo_keeps_its_words(
    song, fetch_song, transcribe
):
    def start_singing(**_kwargs):
        _put_on_stage()
        return _transcription(NEW)

    transcribe.side_effect = start_singing
    assert _redo() == "saved_copy"
    assert fetch_song(SONG_ID).synced_lyrics == OLD
    assert NEW in _options()


def test_redoing_it_on_stage_twice_saves_one_copy(song):
    _put_on_stage()
    _redo()
    _redo()
    assert len(_options()) == 2


def test_hand_picked_lyrics_are_never_replaced(song, fetch_song):
    _set_song(lyrics_hand_picked_at=utc_now())
    assert _redo() == "saved_copy"
    row = fetch_song(SONG_ID)
    assert row.synced_lyrics == OLD
    assert row.lyrics_hand_picked_at is not None
    assert NEW in _options()


def test_lyrics_edited_during_the_redo_are_kept(song, fetch_song, transcribe):
    edited = OLD.replace("whirled", "world, friends")

    def edit(**_kwargs):
        _set_song(
            synced_lyrics=edited,
            word_synced_lyrics=None,
            lyrics_from_transcript=False,
            lyrics_hand_picked_at=utc_now(),
        )
        return _transcription(NEW)

    transcribe.side_effect = edit
    with patch("app.jobs.lyrics_dispatch.enqueue_song_alignment") as align:
        assert _redo() == "saved_copy"
    row = fetch_song(SONG_ID)
    assert row.synced_lyrics == edited
    assert row.lyrics_from_transcript is False
    # The edit's own timing run was left to this one.
    assert align.called


@pytest.mark.parametrize(
    "result", [None, TranscriptionFailedError("broken"), RuntimeError("no model")]
)
def test_a_failed_transcription_changes_nothing(song, fetch_song, transcribe, result):
    if result is None:
        transcribe.return_value = None
        assert _redo() == "failed"
    elif isinstance(result, TranscriptionFailedError):
        transcribe.side_effect = result
        assert _redo() == "failed"
    else:
        transcribe.side_effect = result
        with pytest.raises(RuntimeError):
            _redo()
    row = fetch_song(SONG_ID)
    assert row.synced_lyrics == OLD
    assert json.loads(row.word_synced_lyrics)["words"][1]["word"] == "whirled"
    assert row.lyrics_from_transcript is True
    assert not lyrics_dispatch.alignment_is_in_flight(SONG_ID)


def test_words_reported_as_wrong_do_not_come_back(song, fetch_song):
    with SessionLocal() as db:
        db.add(
            LyricsReport(
                song_id=SONG_ID,
                kind="words",
                words_key=lyrics_words_key(NEW, "synced"),
            )
        )
        db.commit()
    assert _redo() == "reported"
    assert fetch_song(SONG_ID).synced_lyrics == OLD


def test_plain_lyrics_from_elsewhere_stay(song, fetch_song):
    _set_song(plain_lyrics="Pasted words\nof the song")
    _redo()
    assert fetch_song(SONG_ID).plain_lyrics == "Pasted words\nof the song"


# --- single-line fixes ----------------------------------------------------


def _fix(old, new, start):
    fixed = OLD.replace(old, new)
    _set_song(synced_lyrics=fixed, word_synced_lyrics=json.dumps(_timed(fixed)))
    with SessionLocal() as db:
        db.add(
            LyricsLineFix(
                song_id=SONG_ID,
                old_text=old,
                new_text=new,
                line_start=start,
                prev_text=None,
                next_text=None,
                occurrence=0,
            )
        )
        db.commit()


def _lines(row):
    return [line["text"] for line in parse_lrc_lines(row.synced_lyrics)]


def test_a_line_fix_goes_back_on_its_line(song, fetch_song):
    _fix("sing it loud", "sing it proud", 14.0)
    assert _redo() == "replaced"
    row = fetch_song(SONG_ID)
    assert _lines(row) == ["hello world", "sing it proud", "all night long"]
    words = [w["word"] for w in json.loads(row.word_synced_lyrics)["words"]]
    assert " ".join(words) == "hello world sing it proud all night long"


def test_a_line_fix_survives_a_transcript_that_heard_something_else(song, fetch_song):
    """The new transcript has no such line, and runs it into the one after."""
    _fix("hello whirled", "hello, my world", 10.0)
    heard = "[00:10.00]yellow word sing it loud\n[00:18.10]all night long"
    alignment = _timed(heard, TURBO)
    for word, start in zip(alignment["words"], (10.0, 10.5, 14.1, 14.6, 15.1)):
        word["start"], word["end"] = start, start + 0.4
    transcription = {**_transcription(heard), "alignment": alignment}
    with patch(
        "app.services.lyrics_transcription.transcribe_lyrics_from_vocals",
        return_value=transcription,
    ):
        assert _redo() == "replaced"
    row = fetch_song(SONG_ID)
    assert _lines(row) == ["hello, my world", "sing it loud", "all night long"]
    assert [w["line_index"] for w in json.loads(row.word_synced_lyrics)["words"]] == [
        *[0, 0, 0],
        *[1, 1, 1],
        *[2, 2, 2],
    ]


def test_a_fix_made_during_the_redo_is_kept(song, fetch_song, transcribe):
    def fix(**_kwargs):
        _fix("sing it loud", "sing it proud", 14.0)
        return _transcription(NEW)

    transcribe.side_effect = fix
    assert _redo() == "replaced"
    assert "sing it proud" in _lines(fetch_song(SONG_ID))


def test_the_copy_saved_for_a_song_on_stage_has_the_fix_too(song):
    _fix("sing it loud", "sing it proud", 14.0)
    _put_on_stage()
    _redo()
    assert any("world\n" in c and "proud" in c for c in _options())


# --- copies, queueing and the library run ----------------------------------


def test_an_older_transcript_is_only_for_people_to_switch_to(song):
    _redo()
    with SessionLocal() as db:
        row = db.get(DbSong, SONG_ID)
        options = db.query(LyricsOption).filter_by(song_id=SONG_ID).all()
        attempts = attempts_from_options(options, shown_id=row.lyrics_option_id)
        assert [a["content"] for a in attempts] == [NEW]
        labels = {o["lrc"]: o["label"] for o in list_options(db, row)}
    assert labels == {NEW: "Written by AI", OLD: "Written by AI (older)"}


def test_one_redo_goes_ahead_of_library_work(song, fetch_song):
    with patch.object(lyrics_dispatch.task_queue, "send_task") as send:
        assert lyrics_dispatch.enqueue_lyrics_redo(fetch_song(SONG_ID)) is True
        assert send.call_args.kwargs["queue"] == "lyrics"
        # Already waiting: not queued twice.
        assert lyrics_dispatch.enqueue_lyrics_redo(fetch_song(SONG_ID)) is False


def test_redo_all_covers_old_ai_lyrics_nobody_picked(song):
    def missing():
        with SessionLocal() as db:
            return select_ids(db, "redo_ai_lyrics", "missing")

    assert missing() == [SONG_ID]
    _set_song(lyrics_hand_picked_at=utc_now())
    assert missing() == []
    _set_song(lyrics_hand_picked_at=None)
    _redo(background=True)
    assert missing() == []


def test_redo_all_leaves_a_song_being_aligned(song, transcribe):
    JobRepository().create(
        Job(
            id=f"lyrics-align:{SONG_ID}",
            filename="x",
            status=JobStatus.PENDING,
            song_id=SONG_ID,
            step=JobStep.ALIGN,
        )
    )
    assert _redo(background=True) == "busy"
    assert not transcribe.called
    assert lyrics_dispatch.alignment_is_in_flight(SONG_ID)


def test_redo_all_waits_for_new_songs_and_singers():
    waiting = "app.jobs.lyrics_dispatch.someone_is_waiting_for_lyrics"
    with patch(waiting, return_value=True):
        assert nobody_is_waiting() is False
    with patch(waiting, return_value=False):
        assert nobody_is_waiting() is True
        JobRepository().create(
            Job(
                id="new-song",
                filename="x",
                status=JobStatus.PROCESSING,
                step=JobStep.SEPARATE,
            )
        )
        assert nobody_is_waiting() is False


def test_stopping_the_worker_while_waiting_starts_no_song():
    with SessionLocal() as db:
        run_id = BatchRunRepository(db).create("redo_ai_lyrics", "missing").id
    with patch("app.jobs._batch_runs.worker_stopping", return_value=True):
        with tracked_run(run_id) as run:
            for _ in run.each_when(run.begin(lambda: ["a"]), lambda: False, 0):
                raise AssertionError("started a song")
    with SessionLocal() as db:
        run = BatchRunRepository(db).get(run_id)
        assert run.status == "interrupted"
        assert run.item_started is None


def test_pausing_while_waiting_pauses():
    with SessionLocal() as db:
        run_id = BatchRunRepository(db).create("redo_ai_lyrics", "missing").id

    def pause_it():
        with SessionLocal() as db:
            repo = BatchRunRepository(db)
            repo.pause(repo.get(run_id))
        return False

    with tracked_run(run_id) as run:
        for _ in run.each_when(run.begin(lambda: ["a"]), pause_it, 0):
            raise AssertionError("started a song")
    with SessionLocal() as db:
        assert BatchRunRepository(db).get(run_id).status == "paused"
