"""Confidence in a lyrics option, from what's known when it's found and once it's timed."""

from app.services.lyrics_confidence import found_confidence, timed_confidence


def _lrc(last_at: float, lines: int = 6) -> str:
    step = last_at / lines
    return "\n".join(
        f"[{int(step * (i + 1)) // 60:02d}:{step * (i + 1) % 60:05.2f}]line {i}"
        for i in range(lines)
    )


def _found(**overrides):
    fields = dict(
        source="lrclib",
        kind="synced",
        content=_lrc(180),
        listed_duration=200.0,
        matched_video=False,
        song_duration=200.0,
    )
    fields.update(overrides)
    return found_confidence(**fields)


def test_a_listed_length_far_from_our_audio_is_another_version():
    assert _found(listed_duration=291.0, song_duration=374.0).drop_reason == (
        "length_mismatch"
    )


def test_a_matching_length_adds_confidence():
    assert _found(listed_duration=201.0).value > _found(listed_duration=206.0).value


def test_lyrics_ending_long_before_the_audio_are_kept_outros_happen():
    # Closer: listed nowhere, last lyric at 264s of a 373s recording.
    result = _found(
        source="netease", listed_duration=None, content=_lrc(264), song_duration=373
    )
    assert result.drop_reason is None


def test_lyrics_ending_after_the_audio_are_dropped():
    result = _found(
        source="netease", listed_duration=None, content=_lrc(260), song_duration=200
    )
    assert result.drop_reason == "ends_after_audio"


def test_length_checks_are_off_when_our_duration_is_bad():
    result = _found(listed_duration=251.0, song_duration=4.0)
    assert result.drop_reason is None
    assert result.signals["length_check"] == "skipped"


def test_too_few_lines_is_dropped():
    assert _found(content=_lrc(10, lines=2)).drop_reason == "too_short"


def test_youtube_music_starts_above_other_sources():
    assert _found(source="youtube_music").value > _found(source="lrclib").value
    assert _found(source="lrclib").value > _found(source="netease").value


def test_timed_confidence_follows_the_alignment_score():
    low = timed_confidence(prior=0.8, score=0.35, matched_video=True)
    high = timed_confidence(prior=0.5, score=0.7, matched_video=False)
    assert high.value > low.value


def test_a_shift_that_helps_raises_timed_confidence():
    plain = timed_confidence(prior=0.6, score=0.5, matched_video=False)
    shifted = timed_confidence(
        prior=0.6, score=0.5, matched_video=False, shifted_score=0.7, shift=2.0
    )
    assert shifted.value > plain.value
    assert shifted.signals["shift"] == 2.0
