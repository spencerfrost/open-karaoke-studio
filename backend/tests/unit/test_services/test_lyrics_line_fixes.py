"""Finding fixed lyrics lines again, putting the fix back on them, and
keeping each word's timing through a fix."""

from dataclasses import dataclass
from typing import Optional

from app.services.lyrics_analysis import parse_lrc_lines
from app.services.lyrics_line_fixes import (
    Block,
    anchor_for_block,
    apply_fixes_to_attempts,
    apply_line_fixes,
    find_shown_block,
    fix_is_shown,
    fix_lines,
    line_key,
    locate_fix,
    replace_block_words,
    retime_block,
    retime_synced_block,
    span_window,
)
from app.services.lyrics_retiming import lyrics_words_key

SONG = "\n".join(
    [
        "[00:10.00]Is this the real life",
        "[00:14.00]Is this just fantasy",
        "[00:18.00]Caught in a landslide",
        "[00:22.00]No escape from reality",
    ]
)

# A chorus sung twice: the second "Mama oooh" is the one that's wrong.
CHORUS = "\n".join(
    [
        "[00:30.00]Mama just killed a man",
        "[00:34.00]Mama oooh",
        "[00:38.00]Didn't mean to make you cry",
        "[01:30.00]Mama just killed a man",
        "[01:34.00]Mama oooh",
        "[01:38.00]Didn't mean to make you cry",
    ]
)


@dataclass
class Fix:
    old_text: str
    new_text: str
    line_start: Optional[float]
    prev_text: Optional[str]
    next_text: Optional[str]
    occurrence: int


def _fix(content: str, line_start: float, old: str, new: str) -> Fix:
    """A fix as saving one records it: `old` and `new` are "\n"-joined lines."""
    old_lines, new_lines = fix_lines(old), fix_lines(new)
    start = find_shown_block(content, line_start=line_start, lines=old_lines)
    assert start is not None
    block = Block(start, len(old_lines))
    anchor = anchor_for_block(content, block, reads=[old_lines, new_lines])
    return Fix(
        old_text=old,
        new_text=new,
        line_start=line_start,
        prev_text=anchor.prev_text,
        next_text=anchor.next_text,
        occurrence=anchor.occurrence,
    )


def _texts(content: str) -> list[str]:
    return [line["text"] for line in parse_lrc_lines(content)]


def test_line_key_ignores_case_and_punctuation():
    assert line_key("Is this the REAL life?") == "is this the real life"
    assert line_key("  ") == ""


def test_find_shown_block_needs_both_time_and_text():
    def find(start: float, *lines: str):
        return find_shown_block(SONG, line_start=start, lines=lines)

    assert find(14.0, "Is this just fantasy") == 1
    assert find(14.0, "Is this the real life") is None
    assert find(15.0, "Is this just fantasy") is None
    assert find(14.0, "Is this just fantasy", "Caught in a landslide") == 1
    # The lines must be in a row.
    assert find(14.0, "Is this just fantasy", "No escape from reality") is None


def test_a_fix_replaces_its_line_and_keeps_the_timestamp():
    fix = _fix(SONG, 14.0, "Is this just fantasy", "Is this just fantasy?")
    fixed = apply_line_fixes(SONG, [fix])
    assert fixed is not None
    assert "[00:14.00]Is this just fantasy?" in fixed.splitlines()
    assert _texts(fixed)[0] == "Is this the real life"


def test_unchanged_text_is_returned_as_is():
    fix = _fix(SONG, 14.0, "Is this just fantasy", "Is it just fantasy")
    fixed = apply_line_fixes(SONG, [fix])
    assert apply_line_fixes(fixed, [fix]) is fixed


def test_a_fix_survives_a_re_time_that_moves_every_line():
    fix = _fix(SONG, 18.0, "Caught in a landslide", "Caught in a landslide, no")
    retimed = SONG.replace("[00:1", "[00:4").replace("[00:2", "[00:5")
    fixed = apply_line_fixes(retimed, [fix])
    assert fixed is not None
    assert _texts(fixed)[2] == "Caught in a landslide, no"


def test_a_fix_survives_break_lines_being_inserted():
    fix = _fix(SONG, 18.0, "Caught in a landslide", "Caught in a landslide, no")
    with_breaks = SONG.replace("[00:18.00]Caught", "[00:16.00]\n[00:18.00]Caught")
    fixed = apply_line_fixes(with_breaks, [fix])
    assert fixed is not None
    assert _texts(fixed)[3] == "Caught in a landslide, no"
    assert _texts(fixed)[2] == ""


def test_a_repeated_line_fix_stays_on_the_one_that_was_fixed():
    fix = _fix(CHORUS, 94.0, "Mama oooh", "Mama, ooh")
    fixed = apply_line_fixes(CHORUS, [fix])
    assert fixed is not None
    assert _texts(fixed)[1] == "Mama oooh"
    assert _texts(fixed)[4] == "Mama, ooh"
    # Applying again finds the fixed line, not the other "Mama oooh".
    again = apply_line_fixes(fixed, [fix])
    assert _texts(again or "")[1] == "Mama oooh"


def test_a_repeated_line_fix_holds_after_everything_shifts():
    fix = _fix(CHORUS, 94.0, "Mama oooh", "Mama, ooh")
    fixed = apply_line_fixes(CHORUS, [fix]) or ""
    shifted = fixed.replace("[00:3", "[00:4").replace("[01:3", "[01:0")
    again = apply_line_fixes(shifted, [fix])
    assert _texts(again or "")[1] == "Mama oooh"
    assert _texts(again or "")[4] == "Mama, ooh"


def test_a_fix_whose_line_is_gone_is_lost_and_changes_nothing():
    fix = _fix(SONG, 18.0, "Caught in a landslide", "Caught in a landslide, no")
    other = "[00:10.00]Different words entirely\n[00:12.00]Nothing alike"
    assert locate_fix(other, fix) is None
    assert apply_line_fixes(other, [fix]) is other
    assert fix_is_shown(other, fix) is False


def test_fix_is_shown_only_while_the_fixed_text_is_on_screen():
    fix = _fix(SONG, 18.0, "Caught in a landslide", "Caught in a landslide, no")
    assert fix_is_shown(SONG, fix) is False
    assert fix_is_shown(apply_line_fixes(SONG, [fix]), fix) is True


def test_plain_lyrics_take_the_fix_too():
    plain = "\n".join(_texts(SONG))
    fix = _fix(SONG, 18.0, "Caught in a landslide", "Caught in a landslide, no")
    fixed = apply_line_fixes(plain, [fix], "plain")
    assert (fixed or "").splitlines()[2] == "Caught in a landslide, no"


def test_attempts_get_fixes_and_rejected_fixed_text_is_dropped():
    fix = _fix(SONG, 18.0, "Caught in a landslide", "Caught in a landslide, no")
    fixed_text = apply_line_fixes(SONG, [fix]) or ""
    attempts = [
        {"content": SONG, "source_type": "synced", "source": "db:synced"},
        {"content": SONG, "source_type": "synced", "source": "lrclib:1"},
    ]
    result = apply_fixes_to_attempts(attempts, [fix])
    assert [a["source"] for a in result] == ["db:synced"]
    assert result[0]["content"] == fixed_text

    rejected = {lyrics_words_key(fixed_text, "synced") or ""}
    assert apply_fixes_to_attempts(attempts, [fix], rejected) == []


# ---------------------------------------------------------------------------
# Fixes over several lines
# ---------------------------------------------------------------------------


def _lines_at(content: str) -> list[tuple[float, str]]:
    return [(line["timestamp"], line["text"]) for line in parse_lrc_lines(content)]


def test_a_split_fix_survives_a_re_time_and_holds_when_applied_again():
    fix = _fix(
        SONG,
        18.0,
        "Caught in a landslide",
        "Caught in\na landslide",
    )
    fixed = apply_line_fixes(SONG, [fix]) or ""
    assert _texts(fixed) == [
        "Is this the real life",
        "Is this just fantasy",
        "Caught in",
        "a landslide",
        "No escape from reality",
    ]
    # Without word timing the second half starts at an estimate inside the line.
    assert 18.0 < _lines_at(fixed)[3][0] < 22.0
    assert fix_is_shown(fixed, fix) is True
    assert apply_line_fixes(fixed, [fix]) is fixed

    retimed = SONG.replace("[00:1", "[00:4").replace("[00:2", "[00:5")
    again = apply_line_fixes(retimed, [fix]) or ""
    assert _texts(again)[2:4] == ["Caught in", "a landslide"]


def test_a_join_fix_puts_two_lines_on_the_first_ones_time():
    fix = _fix(
        SONG,
        14.0,
        "Is this just fantasy\nCaught in a landslide",
        "Is this just fantasy, caught in a landslide",
    )
    fixed = apply_line_fixes(SONG, [fix]) or ""
    assert _lines_at(fixed) == [
        (10.0, "Is this the real life"),
        (14.0, "Is this just fantasy, caught in a landslide"),
        (22.0, "No escape from reality"),
    ]
    assert locate_fix(fixed, fix) == Block(1, 1)


def test_a_later_fix_finds_its_line_next_to_an_earlier_split():
    split = _fix(SONG, 18.0, "Caught in a landslide", "Caught in\na landslide")
    split_song = apply_line_fixes(SONG, [split]) or ""
    later = _fix(split_song, 22.0, "No escape from reality", "No escape from reality!")
    assert later.prev_text == "a landslide"

    fresh = SONG.replace("[00:1", "[00:4").replace("[00:2", "[00:5")
    fixed = apply_line_fixes(fresh, [split, later]) or ""
    assert _texts(fixed)[-1] == "No escape from reality!"
    assert fix_is_shown(fixed, later) is True


def _timed(*words: tuple[str, float, float, int]) -> list[dict]:
    return [
        {"word": w, "start": s, "end": e, "score": 0.9, "line_index": line}
        for w, s, e, line in words
    ]


# "I want to hold your hand you / know it's true" as sung.
HAND = _timed(
    ("I", 10.0, 10.4, 0),
    ("want", 10.4, 10.9, 0),
    ("hand", 13.5, 14.5, 0),
    ("you", 15.0, 15.3, 0),
    ("know", 18.0, 18.4, 1),
    ("it's", 18.5, 18.9, 1),
    ("true", 19.0, 20.0, 1),
)


def test_moving_a_word_to_the_next_line_keeps_every_words_time():
    timing = retime_block(
        HAND,
        [10.0, 17.9],
        ["I want hand", "you know it's true"],
        first_line=0,
        bounds=(0.0, 30.0),
    )
    assert [(w["word"], w["start"], w["line_index"]) for w in timing.words] == [
        ("I", 10.0, 0),
        ("want", 10.4, 0),
        ("hand", 13.5, 0),
        ("you", 15.0, 1),
        ("know", 18.0, 1),
        ("it's", 18.5, 1),
        ("true", 19.0, 1),
    ]
    assert timing.changed == []
    # The first line keeps its LRC time; the second starts when "you" is sung.
    assert timing.line_starts == [10.0, 15.0]
    assert timing.follow_lines == [1]


def test_splitting_a_line_starts_the_new_line_on_its_first_word():
    timing = retime_block(
        HAND[:4], [10.0], ["I want", "hand you"], first_line=0, bounds=(0.0, 17.0)
    )
    assert timing.changed == []
    assert timing.line_starts == [10.0, 13.5]
    assert [w["line_index"] for w in timing.words] == [0, 0, 1, 1]


def test_joining_lines_keeps_the_first_lines_time():
    timing = retime_block(
        HAND,
        [10.0, 17.9],
        ["I want hand you know it's true"],
        first_line=0,
        bounds=(0.0, 30.0),
    )
    assert timing.line_starts == [10.0]
    assert timing.changed == []
    assert {w["line_index"] for w in timing.words} == {0}


def test_a_word_becoming_two_shares_its_time_and_only_they_change():
    old = _timed(
        ("I'm", 10.0, 10.5, 3),
        ("going", 11.0, 11.8, 3),
        ("nowhere", 12.0, 14.0, 3),
        ("fast", 14.2, 15.0, 3),
    )
    timing = retime_block(
        old, [10.0], ["I'm going no way fast"], first_line=3, bounds=(0.0, 30.0)
    )
    assert [(w["word"], w["start"], w["end"]) for w in timing.words] == [
        ("I'm", 10.0, 10.5),
        ("going", 11.0, 11.8),
        ("no", 12.0, 13.0),
        ("way", 13.0, 14.0),
        ("fast", 14.2, 15.0),
    ]
    assert timing.changed == [(2, 2)]
    assert timing.line_starts == [10.0]


def test_deleting_a_lines_first_word_keeps_its_time():
    old = _timed(("Oh", 10.0, 10.5, 0), ("yeah", 10.6, 11.0, 0))
    timing = retime_block(old, [9.8], ["yeah"], first_line=0, bounds=(0.0, 20.0))
    assert timing.line_starts == [9.8]
    assert timing.follow_lines == []
    assert timing.changed == []


def test_a_typed_in_word_takes_the_gap_it_was_typed_into():
    old = _timed(("hold", 10.0, 10.5, 0), ("hand", 11.5, 12.0, 0))
    timing = retime_block(
        old, [10.0], ["hold my hand"], first_line=0, bounds=(0.0, 20.0)
    )
    assert [(w["word"], w["start"], w["end"]) for w in timing.words][1] == (
        "my",
        10.5,
        11.5,
    )
    assert timing.changed == [(1, 1)]


def test_case_and_punctuation_changes_need_no_new_timing():
    old = _timed(("bee", 5.0, 5.5, 1), ("sea", 5.5, 7.0, 1))
    timing = retime_block(old, [5.0], ["Bee, sea!"], first_line=1, bounds=(0.0, 9.0))
    assert [w["word"] for w in timing.words] == ["Bee,", "sea!"]
    assert timing.changed == []


def test_estimated_words_all_count_as_changed():
    old = _timed(("a", 1.0, 2.0, 0))
    timing = retime_block(
        old, [1.0], ["a b"], first_line=0, bounds=(0.0, 9.0), heard=False
    )
    assert timing.changed == [(0, 2)]


def test_retiming_a_synced_block_writes_the_new_lines_at_their_times():
    lrc = "[00:05.00]Before\n[00:10.00]I want hand you\n[00:18.00]know it's true"
    words = [{**w, "line_index": w["line_index"] + 1} for w in HAND]
    content, timing = retime_synced_block(
        lrc, Block(1, 2), ["I want hand", "you know it's true"], words
    )
    assert content.splitlines() == [
        "[00:05.00]Before",
        "[00:10.00]I want hand",
        "[00:15.00]you know it's true",
    ]
    assert timing.changed == []


def test_replacing_a_blocks_words_renumbers_later_lines():
    payload = {
        "words": _timed(("a", 1.0, 1.5, 0), ("b c", 5.0, 5.5, 1), ("d", 9.0, 9.5, 2)),
        "aligned_at": "2026-11-11T00:00:00",
        "lyrics_source": "db:synced",
    }
    patched = replace_block_words(
        payload,
        Block(1, 1),
        2,
        _timed(("b", 5.0, 5.2, 1), ("c", 5.3, 5.5, 2)),
    )
    assert [(w["word"], w["line_index"]) for w in patched["words"]] == [
        ("a", 0),
        ("b", 1),
        ("c", 2),
        ("d", 3),
    ]
    assert patched["word_count"] == 4
    assert patched["lyrics_source"] == "db:synced"


def test_span_window_runs_between_the_words_either_side():
    words = _timed(
        ("going", 11.0, 11.8, 0),
        ("no", 12.0, 13.0, 0),
        ("way", 13.0, 14.0, 0),
        ("fast", 14.2, 15.0, 0),
    )
    assert span_window(words, 1, 2) == (11.8, 14.2)


def test_span_window_opens_no_earlier_than_a_second_before_the_words():
    # A long silence before the words: the window can't reach back into it.
    words = _timed(("before", 1.0, 2.0, 0), ("after", 10.0, 10.5, 1))
    assert span_window(words, 1, 1, song_duration=12.0) == (9.0, 12.0)
    # A long silence after: it runs at most a couple of seconds on.
    words = _timed(("first", 1.0, 2.0, 0), ("later", 20.0, 21.0, 1))
    assert span_window(words, 0, 0) == (0.0, 4.0)


def test_an_anchored_match_needs_a_neighbour_or_the_same_time():
    fix = _fix(SONG, 14.0, "Is this just fantasy", "Is this just a fantasy")
    elsewhere = "[00:40.00]Mama\n[00:44.00]Is this just fantasy\n[00:48.00]Oooh"
    assert locate_fix(elsewhere, fix) == Block(1, 1)
    assert locate_fix(elsewhere, fix, anchored=True) is None
    assert locate_fix(SONG, fix, anchored=True) == Block(1, 1)
