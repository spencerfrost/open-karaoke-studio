from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import numpy as np
import pytest

from app.services.lyrics_transcription import (
    TranscriptionFailedError,
    _build_transcription_result,
    _shorten_held_sounds,
    transcribe_lyrics_from_vocals,
)


def _build(segments):
    with patch("app.services.lyrics_transcription.log_lyrics_event"):
        return _build_transcription_result(
            song_id="song-1",
            segments=segments,
            language="en",
            provider="whisperx",
            model_name="large-v3",
            started_at=perf_counter(),
        )


def _word(text, start=None, end=None, score=0.9):
    word = {"word": text}
    if start is not None:
        word.update(start=start, end=end, score=score)
    return word


def test_untimed_words_stay_in_the_line_and_the_word_list():
    result = _build(
        [
            {
                "start": 5.0,
                "text": "Back in 1990 we sang",
                "words": [
                    _word("Back", 5.0, 5.3),
                    _word("in", 5.3, 5.5),
                    _word("1990"),
                    _word("we", 6.0, 6.2),
                    _word("sang", 6.2, 6.8),
                ],
            }
        ]
    )

    assert result is not None
    assert result["synced_lyrics"] == "[00:05.00]Back in 1990 we sang"
    untimed = result["alignment"]["words"][2]
    assert untimed == {
        "word": "1990",
        "start": 5.5,
        "end": 5.5,
        "score": 0.0,
        "line_index": 0,
    }


def test_punctuation_words_are_attached_to_the_word_before():
    result = _build(
        [
            {
                "start": 1.0,
                "text": "Hello , world !",
                "words": [
                    _word("Hello", 1.0, 1.4),
                    _word(","),
                    _word("world", 1.5, 2.0),
                    _word("!"),
                ],
            }
        ]
    )

    assert result is not None
    assert result["plain_lyrics"] == "Hello, world!"
    assert [w["word"] for w in result["alignment"]["words"]] == ["Hello,", "world!"]


def test_line_indexes_count_only_lines_that_reach_the_synced_lyrics():
    result = _build(
        [
            {
                "start": 1.0,
                "text": "first line",
                "words": [_word("first", 1.0, 1.2), _word("line", 1.2, 1.5)],
            },
            {"start": None, "text": "no timestamp", "words": []},
            {"start": 3.0, "text": "   ", "words": []},
            {
                "start": 4.0,
                "text": "second line",
                "words": [_word("second", 4.0, 4.3), _word("line", 4.3, 4.6)],
            },
        ]
    )

    assert result is not None
    assert result["synced_lyrics"].splitlines() == [
        "[00:01.00]first line",
        "[00:04.00]second line",
    ]
    assert [w["line_index"] for w in result["alignment"]["words"]] == [0, 0, 1, 1]


def _sung(text, start, step=0.4, pause_after=None):
    """Words of `text` sung one every `step` seconds from `start`, with an
    extra pause after the word at each index in `pause_after`."""
    words = []
    at = start
    for i, token in enumerate(text.split()):
        words.append(_word(token, at, at + step - 0.05))
        at += step
        if pause_after and i in pause_after:
            at += pause_after[i]
    return words


def test_a_long_segment_is_cut_into_lines():
    # What WhisperX returns for a verse sung without full stops: one segment.
    text = (
        "I'll start by saying I'm impressed I guess I never would have guessed "
        "You were going through it Blue ribbon you'd be in first place"
    )
    words = _sung(text, 7.9, pause_after={5: 0.6, 12: 1.5})
    result = _build([{"start": 7.9, "text": text, "words": words}])

    assert result is not None
    lines = result["plain_lyrics"].splitlines()
    assert lines == [
        "I'll start by saying I'm impressed",
        "I guess I never would have guessed",
        "You were going through it Blue ribbon you'd be in first place",
    ]
    synced = result["synced_lyrics"].splitlines()
    assert synced[0].startswith("[00:07.90]")
    assert synced[2].startswith("[00:15.20]")
    assert [w["line_index"] for w in result["alignment"]["words"]] == (
        [0] * 6 + [1] * 7 + [2] * 12
    )
    assert result["alignment"]["line_count"] == 3


def test_a_segment_is_cut_after_a_sentence_ends():
    words = _sung("Hold on. Let it go", 1.0)
    result = _build([{"start": 1.0, "text": "", "words": words}])

    assert result is not None
    assert result["plain_lyrics"].splitlines() == ["Hold on.", "Let it go"]


@pytest.mark.parametrize(
    ("heard", "shown"),
    [
        ("O" + "o" * 900, "Ooo"),
        ("na" * 40 + " hey", "nanana hey"),
        ("Ooh, I'm sooo free in Mississippi", "Ooh, I'm sooo free in Mississippi"),
        ("10000 reasons", "10000 reasons"),
    ],
)
def test_a_held_sound_is_cut_to_three_repeats(heard, shown):
    assert _shorten_held_sounds(heard) == shown


def test_whisper_hears_the_lead_and_backing_vocals_together():
    module = "app.services.lyrics_transcription"
    mix = object()
    segment = {"start": 1.0, "end": 9.0, "text": "O" + "o" * 900}
    with (
        patch(f"{module}.log_lyrics_event"),
        patch(f"{module}.load_sung_vocals_16k", return_value=mix),
        patch("whisperx.load_model") as load_model,
        patch("whisperx.load_align_model", return_value=(None, None)),
        patch("whisperx.align", return_value={}) as align,
    ):
        transcribe = load_model.return_value.transcribe
        transcribe.return_value = {"segments": [segment], "language": "en"}
        result = transcribe_lyrics_from_vocals(Path("s1/vocals.mp3"), device="cpu")

    assert transcribe.call_args.args[0] is mix
    assert align.call_args.args[0][0]["text"] == "Ooo"
    assert result is not None
    assert result["plain_lyrics"] == "Ooo"


def _transcribe(heard, aligned):
    """Transcribe with Whisper and the aligner each giving their next answer."""
    module = "app.services.lyrics_transcription"
    with (
        patch(f"{module}.log_lyrics_event"),
        patch(f"{module}.load_sung_vocals_16k", return_value="mix"),
        patch(f"{module}._load_lead_vocals_16k", return_value=np.arange(60 * 16000)),
        patch("whisperx.load_model") as load_model,
        patch("whisperx.load_align_model", return_value=(None, None)),
        patch("whisperx.align", side_effect=[{"segments": s} for s in aligned]),
    ):
        transcribe = load_model.return_value.transcribe
        transcribe.side_effect = [{"segments": s, "language": "en"} for s in heard]
        result = transcribe_lyrics_from_vocals(Path("s1/vocals.mp3"), device="cpu")
    return result, transcribe


def _segment(text, start, end, score=0.8, timed=True):
    texts = text.split()
    step = (end - start) / len(texts)
    words = [
        _word(word, start + i * step, start + (i + 1) * step, score)
        for i, word in enumerate(texts)
    ]
    return {"start": start, "end": end, "text": text, "words": words if timed else []}


VERSE = _segment("Talk to me", 1.0, 4.0)
LOOP = "Diamonds " * 40


@pytest.mark.parametrize("timed", [True, False])
def test_a_loop_is_heard_again_on_the_lead_alone(timed):
    loop = _segment(LOOP, 10.0, 30.0, score=0.04, timed=timed)
    again = _segment("Diamonds I don't mean rhinestones", 2.0, 8.0)
    placed = _segment("Diamonds I don't mean rhinestones", 12.0, 18.0)

    result, transcribe = _transcribe(
        heard=[[VERSE, loop], [again]], aligned=[[VERSE, loop], [VERSE, placed]]
    )

    clip = transcribe.call_args_list[1].args[0]
    assert (clip[0], len(clip)) == (10 * 16000, 20 * 16000)
    assert result is not None
    assert result["synced_lyrics"].splitlines() == [
        "[00:01.00]Talk to me",
        "[00:12.00]Diamonds I don't mean rhinestones",
    ]


@pytest.mark.parametrize("timed", [True, False])
def test_a_stretch_that_loops_on_the_lead_too_is_left_blank(timed):
    loop = _segment(LOOP, 10.0, 30.0, score=0.04, timed=timed)

    result, _ = _transcribe(
        heard=[[VERSE, loop], [loop]], aligned=[[VERSE, loop], [VERSE, loop]]
    )

    assert result is not None
    assert result["plain_lyrics"] == "Talk to me"


@pytest.mark.parametrize(
    "sung",
    [
        _segment("No " * 17, 10.0, 30.0, score=0.9),
        _segment("Won't you tag along " * 10, 10.0, 50.0, score=0.45),
        _segment("Oh oh oh", 10.0, 12.0, score=0.05),
    ],
)
def test_repeats_that_are_sung_stay(sung):
    result, transcribe = _transcribe(heard=[[VERSE, sung]], aligned=[[VERSE, sung]])

    assert transcribe.call_count == 1
    assert result is not None
    assert result["alignment"]["word_count"] == 3 + len(sung["words"])


def _transcribe_on_gpu(turbo, small, *, room=True):
    """Transcribe on a GPU, each model hearing its own segments."""
    module = "app.services.lyrics_transcription"
    heard = {"large-v3-turbo": turbo, "small": small}
    asked = []

    def hear(*, model_name, batch_size, **_):
        asked.append((model_name, batch_size))
        segments = heard[model_name]
        if isinstance(segments, Exception):
            raise segments
        return None if segments is None else (segments, "en")

    with (
        patch(f"{module}.log_lyrics_event"),
        patch(f"{module}._has_room_for_turbo", return_value=room),
        patch(f"{module}._hear_with_whisperx", side_effect=hear),
    ):
        result = transcribe_lyrics_from_vocals(Path("s1/vocals.mp3"), device="cuda")
    assert result is not None
    return result, asked


def test_singing_the_turbo_model_skipped_comes_from_the_small_one():
    # One segment, with the skipped passage in the middle of it.
    first, last = _segment("Talk to me", 1.0, 4.0), _segment("Come on home", 30.0, 33.0)
    first["words"][-1]["end"] = 29.0  # held over what was skipped
    turbo = [{**first, "end": 33.0, "words": first["words"] + last["words"]}]
    small = [
        _segment("Walk to me", 1.0, 4.0),
        _segment("Tell me what you want", 10.0, 15.0),
        _segment("Come on hole", 30.0, 33.0),
    ]

    result, asked = _transcribe_on_gpu(turbo, small)

    assert asked == [("large-v3-turbo", 4), ("small", 16)]
    assert result["plain_lyrics"].splitlines() == [
        "Talk to me",
        "Tell me what you want",
        "Come on home",
    ]
    words = result["alignment"]["words"]
    assert all(a["end"] <= b["start"] for a, b in zip(words, words[1:]))
    assert result["asr_model"] == "large-v3-turbo"


def test_a_few_stray_words_are_not_skipped_singing():
    turbo = [_segment("Talk to me", 1.0, 4.0)]
    result, _ = _transcribe_on_gpu(turbo, [_segment("Thank you", 20.0, 21.0)])
    assert result["plain_lyrics"] == "Talk to me"


def test_a_segment_without_word_times_is_not_a_silence():
    turbo = [_segment("Talk to me", 1.0, 25.0, timed=False)]
    small = [_segment("Walk to me my dear", 8.0, 12.0)]
    result, _ = _transcribe_on_gpu(turbo, small)
    assert result["plain_lyrics"] == "Talk to me"


def test_the_small_model_transcribes_when_the_turbo_one_fails_or_does_not_fit():
    small = [_segment("Talk to me", 1.0, 4.0)]
    result, _ = _transcribe_on_gpu(None, small)
    assert (result["plain_lyrics"], result["asr_model"]) == ("Talk to me", "small")
    _, asked = _transcribe_on_gpu(None, small, room=False)
    assert asked == [("small", 16)]


def test_the_small_model_transcribes_when_the_turbo_one_crashes():
    small = [_segment("Talk to me", 1.0, 4.0)]
    result, _ = _transcribe_on_gpu(TranscriptionFailedError("broken"), small)
    assert (result["plain_lyrics"], result["asr_model"]) == ("Talk to me", "small")


def test_what_the_turbo_model_heard_is_kept_when_the_small_one_crashes():
    turbo = [_segment("Talk to me", 1.0, 4.0), _segment("Come on home", 30.0, 33.0)]
    result, asked = _transcribe_on_gpu(turbo, TranscriptionFailedError("broken"))
    assert [model for model, _ in asked] == ["large-v3-turbo", "small"]
    assert result["plain_lyrics"].splitlines() == ["Talk to me", "Come on home"]


def test_both_models_crashing_is_a_failure():
    broken = TranscriptionFailedError("broken")
    with pytest.raises(TranscriptionFailedError):
        _transcribe_on_gpu(broken, broken)
