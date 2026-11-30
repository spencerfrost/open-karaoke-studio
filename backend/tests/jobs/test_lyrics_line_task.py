"""align_lyrics_words: a fix's new words are timed in their own window and patched in."""

import json
import uuid
from unittest.mock import patch

from app.db.database import SessionLocal
from app.db.models import DbSong, LyricsLineFix
from app.jobs.lyrics_line_tasks import _align_words, align_lyrics_words

# "nowhere" was fixed to "no way": the two new words share its old time.
LRC = "\n".join(
    [
        "[00:05.00]Before",
        "[00:10.00]I'm going no way fast",
        "[00:20.00]After",
    ]
)
LINES = ["I'm going no way fast"]


def _word(word, start, end, line, score=0.9):
    return {
        "word": word,
        "start": start,
        "end": end,
        "score": score,
        "line_index": line,
    }


WORDS = {
    "words": [
        _word("Before", 5.0, 5.5, 0),
        _word("I'm", 10.0, 10.5, 1),
        _word("going", 11.0, 11.8, 1),
        _word("no", 12.0, 13.0, 1, score=0.0),
        _word("way", 13.0, 14.0, 1, score=0.0),
        _word("fast", 14.2, 15.0, 1),
        _word("After", 20.0, 20.5, 2),
    ],
    "instrumental_intervals": [],
    "aligned_at": "2026-11-11T00:00:00+00:00",
    "language": "en",
}
ALIGNED_AT = WORDS["aligned_at"]
SPANS = [[2, 2]]
HEARD = [_word("no", 12.1, 12.6, 0, 0.8), _word("way", 12.7, 13.9, 0, 0.8)]


def _seed(*, lrc=LRC, words=WORDS) -> str:
    song_id = str(uuid.uuid4())
    db = SessionLocal()
    db.add(
        DbSong(
            id=song_id,
            title="Nowhere",
            artist="Someone",
            synced_lyrics=lrc,
            word_synced_lyrics=json.dumps(words) if words else None,
            language="en",
            duration=200.0,
        )
    )
    db.commit()
    db.close()
    return song_id


def _song(song_id: str) -> tuple[str, list[dict]]:
    db = SessionLocal()
    song = db.get(DbSong, song_id)
    synced, raw = song.synced_lyrics, song.word_synced_lyrics
    db.close()
    return synced, json.loads(raw)["words"]


def _aligning(result):
    return patch("app.services.lyrics_alignment.align_line_chunks", return_value=result)


def _vocals_exist():
    return patch("app.services.file_service.FileService.get_vocals_path")


def test_only_the_new_words_are_aligned_and_patched_in():
    song_id = _seed()

    with _vocals_exist(), _aligning({"words": HEARD}) as align:
        status = _align_words(song_id, 1, LINES, SPANS, [], ALIGNED_AT)

    assert status == "aligned"
    assert align.call_args.args[0] == ["no way"]
    chunk = align.call_args.args[1][0]
    # From the end of "going" to the start of "fast".
    assert (chunk["start"], chunk["end"]) == (11.8, 14.2)
    _, words = _song(song_id)
    assert [(w["word"], w["start"], w["line_index"]) for w in words] == [
        ("Before", 5.0, 0),
        ("I'm", 10.0, 1),
        ("going", 11.0, 1),
        ("no", 12.1, 1),
        ("way", 12.7, 1),
        ("fast", 14.2, 1),
        ("After", 20.0, 2),
    ]


def test_a_line_that_follows_its_first_word_moves_with_it():
    # "hand" was fixed to "hands" on the second half of a split line.
    lrc = "[00:10.00]I want\n[00:13.50]hands you\n[00:18.00]know"
    words = {
        **WORDS,
        "words": [
            _word("I", 10.0, 10.4, 0),
            _word("want", 10.4, 10.9, 0),
            _word("hands", 13.5, 14.5, 1, score=0.0),
            _word("you", 15.0, 15.3, 1),
            _word("know", 18.0, 18.4, 2),
        ],
    }
    song_id = _seed(lrc=lrc, words=words)

    with _vocals_exist(), _aligning({"words": [_word("hands", 13.2, 14.4, 0, 0.8)]}):
        status = _align_words(
            song_id, 0, ["I want", "hands you"], [[2, 1]], [1], ALIGNED_AT
        )

    assert status == "aligned"
    synced, _ = _song(song_id)
    assert synced.splitlines() == [
        "[00:10.00]I want",
        "[00:13.20]hands you",
        "[00:18.00]know",
    ]


def test_word_timing_replaced_since_the_fix_is_left_alone():
    song_id = _seed()

    with _vocals_exist(), _aligning({"words": HEARD}) as align:
        status = _align_words(song_id, 1, LINES, SPANS, [], "an-older-run")

    assert status == "superseded"
    align.assert_not_called()


def test_lines_edited_again_are_left_to_their_own_run():
    song_id = _seed()

    with _vocals_exist(), _aligning({"words": HEARD}) as align:
        status = _align_words(
            song_id, 1, ["I'm going no way, fast"], SPANS, [], ALIGNED_AT
        )

    assert status == "superseded"
    align.assert_not_called()


def test_another_line_fixed_meanwhile_doesnt_stop_the_run():
    song_id = _seed()
    db = SessionLocal()
    song = db.get(DbSong, song_id)
    song.synced_lyrics = LRC.replace("After", "Afterwards")
    db.commit()
    db.close()

    with _vocals_exist(), _aligning({"words": HEARD}):
        status = _align_words(song_id, 1, LINES, SPANS, [], ALIGNED_AT)

    assert status == "aligned"
    synced, words = _song(song_id)
    assert synced.splitlines()[-1] == "[00:20.00]Afterwards"
    assert [w["line_index"] for w in words] == [0, 1, 1, 1, 1, 1, 2]


def test_a_word_count_that_doesnt_match_the_runs_fails():
    song_id = _seed()

    with _vocals_exist(), _aligning({"words": HEARD[:1]}):
        status = _align_words(song_id, 1, LINES, SPANS, [], ALIGNED_AT)

    assert status == "failed"
    # The carried timing stays.
    assert _song(song_id)[1][3]["start"] == 12.0


def test_word_timing_that_is_gone_means_nothing_to_patch():
    song_id = _seed(words=None)

    with _vocals_exist(), _aligning({"words": HEARD}) as align:
        status = _align_words(song_id, 1, LINES, SPANS, [], ALIGNED_AT)

    assert status == "superseded"
    align.assert_not_called()


def _pending_fix(song_id: str, *, new_text=LINES[0]) -> int:
    db = SessionLocal()
    fix = LyricsLineFix(
        song_id=song_id,
        old_text="I'm going nowhere fast",
        new_text=new_text,
        line_start=10.0,
        occurrence=0,
        align_status="pending",
    )
    db.add(fix)
    db.commit()
    fix_id = fix.id
    db.close()
    return fix_id


def _status(fix_id: int) -> str:
    db = SessionLocal()
    status = db.get(LyricsLineFix, fix_id).align_status
    db.close()
    return status


def test_the_task_records_how_it_went_on_the_fix():
    song_id = _seed()
    fix_id = _pending_fix(song_id)

    with _vocals_exist(), _aligning({"words": HEARD}):
        result = align_lyrics_words.run(
            song_id, 1, LINES, SPANS, [], ALIGNED_AT, fix_id=fix_id, fix_text=LINES[0]
        )

    assert result["status"] == "aligned"
    db = SessionLocal()
    stored = db.get(LyricsLineFix, fix_id)
    assert stored.align_status == "aligned"
    assert stored.aligned_at is not None
    db.close()


def test_a_superseded_run_doesnt_leave_the_fix_pending():
    """A whole-song run stored new timing: it timed the fixed lines too."""
    song_id = _seed()
    fix_id = _pending_fix(song_id)

    with _vocals_exist(), _aligning({"words": HEARD}) as align:
        result = align_lyrics_words.run(
            song_id,
            1,
            LINES,
            SPANS,
            [],
            "an-older-run",
            fix_id=fix_id,
            fix_text=LINES[0],
        )

    assert result["status"] == "superseded"
    align.assert_not_called()
    assert _status(fix_id) == "aligned"


def test_a_superseded_run_leaves_a_fix_edited_again_to_the_newer_run():
    song_id = _seed()
    fix_id = _pending_fix(song_id, new_text="I'm going no way, fast")

    with _vocals_exist(), _aligning({"words": HEARD}):
        result = align_lyrics_words.run(
            song_id,
            1,
            LINES,
            SPANS,
            [],
            "an-older-run",
            fix_id=fix_id,
            fix_text=LINES[0],
        )

    assert result["status"] == "superseded"
    assert _status(fix_id) == "pending"
