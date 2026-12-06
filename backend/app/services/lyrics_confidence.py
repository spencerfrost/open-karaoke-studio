"""
How sure we are that a lyrics option is right for this recording.

Confidence is updated at each step as it learns something:

- found: what the source and the listing say (who it's from, whether it's
  matched to the song's own video, synced or plain, its listed length against
  our audio). Options that can't be this recording are dropped here.
- timed: how well its words line up with the vocals, after any whole-song
  shift.

Every input is recorded in the option's `signals`, so a pick can be explained
and the weights tuned against what people switch to.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from app.services.lyrics_analysis import parse_lrc_lines

# Starting confidence by source. YouTube Music is matched to the song's own
# video; a person's pick or paste beats any automatic source.
SOURCE_PRIOR = {
    "person": 0.7,
    "youtube_music": 0.6,
    "lrclib": 0.5,
    "musixmatch": 0.5,
    "stored": 0.45,
    "netease": 0.35,
    "genius": 0.35,
    "megalobiz": 0.3,
    "transcript": 0.2,
}
DEFAULT_PRIOR = 0.3
SYNCED_BONUS = 0.1

# A listed length further than this from our audio is another version.
MAX_LENGTH_DIFF_SECONDS = 8.0
CLOSE_LENGTH_SECONDS = 3.0
CLOSE_LENGTH_BONUS = 0.1
NEAR_LENGTH_BONUS = 0.03
# A last lyric this long after our audio ends can't be this recording. An
# early last lyric says nothing: outros.
ENDS_AFTER_AUDIO_SECONDS = 5.0
# Our own duration under this is a bad measurement; the length checks are off.
MIN_TRUSTED_DURATION = 30.0
MIN_LYRIC_LINES = 4

# Timed step: the alignment score carries most of the weight.
TIMED_SCORE_WEIGHT = 0.75
TIMED_PRIOR_WEIGHT = 0.25
MATCHED_VIDEO_BONUS = 0.02


@dataclass
class Confidence:
    value: float
    signals: dict[str, Any] = field(default_factory=dict)
    drop_reason: Optional[str] = None


def _clamp(value: float) -> float:
    return round(min(1.0, max(0.0, value)), 4)


def _lyric_lines(kind: str, content: str) -> list[str]:
    if kind == "synced":
        return [line["text"] for line in parse_lrc_lines(content) if line["text"]]
    return [line for line in content.splitlines() if line.strip()]


def _last_lyric_time(content: str) -> Optional[float]:
    times = [line["timestamp"] for line in parse_lrc_lines(content) if line["text"]]
    return max(times) if times else None


def found_confidence(
    *,
    source: str,
    kind: str,
    content: str,
    listed_duration: Optional[float],
    matched_video: bool,
    song_duration: Optional[float],
) -> Confidence:
    """Confidence from what's known before listening, or a reason to drop it."""
    prior = SOURCE_PRIOR.get(source, DEFAULT_PRIOR)
    signals: dict[str, Any] = {"source_prior": prior}
    value = prior
    if kind == "synced":
        value += SYNCED_BONUS
        signals["synced"] = SYNCED_BONUS
    if matched_video:
        signals["matched_video"] = True

    line_count = len(_lyric_lines(kind, content))
    signals["lines"] = line_count
    if line_count < MIN_LYRIC_LINES:
        return Confidence(_clamp(value), signals, "too_short")

    trusted = song_duration is not None and song_duration >= MIN_TRUSTED_DURATION
    if not trusted:
        signals["length_check"] = "skipped"
    elif listed_duration:
        diff = abs(listed_duration - song_duration)  # type: ignore[operator]
        signals["length_diff"] = round(diff, 1)
        if diff > MAX_LENGTH_DIFF_SECONDS:
            return Confidence(_clamp(value), signals, "length_mismatch")
        bonus = (
            CLOSE_LENGTH_BONUS if diff <= CLOSE_LENGTH_SECONDS else NEAR_LENGTH_BONUS
        )
        value += bonus
        signals["length_match"] = bonus
    elif kind == "synced":
        last = _last_lyric_time(content)
        if last is not None:
            signals["last_lyric"] = round(last, 1)
            if last > song_duration + ENDS_AFTER_AUDIO_SECONDS:  # type: ignore[operator]
                return Confidence(_clamp(value), signals, "ends_after_audio")

    return Confidence(_clamp(value), signals)


def timed_confidence(
    *,
    prior: float,
    score: float,
    matched_video: bool,
    shifted_score: Optional[float] = None,
    shift: Optional[float] = None,
) -> Confidence:
    """Confidence once the option has been lined up with the vocals.

    `prior` is the found-step confidence; `score` the mean word alignment
    score as found, `shifted_score` after the whole-song shift (when one was
    worth applying).
    """
    best = max(score, shifted_score) if shifted_score is not None else score
    signals: dict[str, Any] = {
        "found_confidence": prior,
        "alignment_score": round(score, 3),
    }
    if shifted_score is not None:
        signals["shifted_score"] = round(shifted_score, 3)
        signals["shift"] = shift
    value = TIMED_SCORE_WEIGHT * best + TIMED_PRIOR_WEIGHT * prior
    if matched_video:
        value += MATCHED_VIDEO_BONUS
        signals["matched_video"] = MATCHED_VIDEO_BONUS
    return Confidence(_clamp(value), signals)
