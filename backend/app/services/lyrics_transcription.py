"""ASR transcription helpers for generating fallback lyrics from vocals audio."""

import gc
import logging
import re
from datetime import datetime, timezone
from itertools import pairwise
from pathlib import Path
from time import perf_counter
from typing import Any, Literal, TypedDict

import numpy as np

from app.services.audio import load_vocals
from app.services.gpu_idle_cleanup import begin_gpu_activity, end_gpu_activity
from app.services.gpu_memory import free_cached_gpu_memory, is_cuda_out_of_memory
from app.services.lyrics_alignment import (
    _build_instrumental_intervals,
    _is_cuda_device,
    _resolve_alignment_device,
    load_sung_vocals_16k,
)
from app.services.lyrics_line_fixes import format_lrc_timestamp
from app.services.lyrics_line_split import split_words_into_lines
from app.services.lyrics_timing import log_lyrics_event

logger = logging.getLogger(__name__)

ASRProvider = Literal["whisperx", "qwen3"]

# Callers (the benchmark and experiment scripts) pass provider/model_name to
# try others.
DEFAULT_ASR_PROVIDER: ASRProvider = "whisperx"
DEFAULT_WHISPER_MODEL = "small"  # faster-whisper size
# On a GPU with room for it, this one transcribes: it mishears a third fewer
# words. It peaks at up to 4.6 GB with 4 chunks at once (small: 2.8 GB with 16), and
# would be slow on a CPU.
GPU_WHISPER_MODEL = "large-v3-turbo"
GPU_WHISPER_BATCH_SIZE = 4
GPU_WHISPER_MIN_CARD_BYTES = 6 * 1024**3
DEFAULT_BATCH_SIZE = 16
DEFAULT_QWEN_MODEL = "Qwen/Qwen3-ASR-1.7B"
QWEN_FORCED_ALIGNER = "Qwen/Qwen3-ForcedAligner-0.6B"
QWEN_MAX_NEW_TOKENS = 1024

# A letter or short syllable four or more times in a row ("Oooooo", "nananana").
_HELD_SOUND_RE = re.compile(r"([^\W\d_]{1,4}?)\1{3,}", re.IGNORECASE)


# Whisper can get stuck and write one word or phrase over and over. Real repeats
# are heard in the audio ("No" 17 times scores 0.90); a loop isn't (0.04).
LOOP_MIN_REPEATS = 6
LOOP_MAX_PHRASE_WORDS = 8
LOOP_MAX_MEAN_SCORE = 0.2


# The turbo model sometimes skips up to half a minute of singing. Where it has no
# word for this long, the small model's words are used, if it heard enough.
SKIPPED_MIN_SECONDS = 6.0
SKIPPED_MIN_WORDS = 4
# How far those words stay from the turbo model's, so none is written twice.
SKIPPED_AFTER_SECONDS = 1.0
SKIPPED_BEFORE_SECONDS = 0.5


class TranscribedLyricsResult(TypedDict):
    plain_lyrics: str
    synced_lyrics: str
    alignment: dict[str, Any]
    asr_provider: ASRProvider
    asr_model: str


class TranscriptionFailedError(Exception):
    """Transcription crashed, which says nothing about whether the song has words."""


def _song_id_from_vocals_path(vocals_path: Path) -> str:
    return vocals_path.parent.name


def _normalize_text(text: str) -> str:
    return " ".join((text or "").strip().split())


def _shorten_held_sounds(text: str) -> str:
    """Cut a long held sound to three repeats: "Oooooo" becomes "Ooo".

    Whisper can write one held note as a single word hundreds of letters long,
    which no screen fits and the aligner can't time.
    """
    return _HELD_SOUND_RE.sub(lambda match: match[0][: 3 * len(match[1])], text)


class _HeardWord(TypedDict):
    segment: int
    # Position in the segment's words, or in its text when it has none.
    position: int
    token: str
    time: float
    score: float


def _heard_words(segments: list[dict[str, Any]]) -> list[_HeardWord]:
    """Every word of the aligned segments. Ones the aligner couldn't time score 0."""
    heard: list[_HeardWord] = []
    for index, segment in enumerate(segments):
        start = _coerce_float(segment.get("start")) or 0.0
        end = _coerce_float(segment.get("end")) or start
        words = segment.get("words") or [
            {"word": word} for word in str(segment.get("text", "")).split()
        ]
        for position, word in enumerate(words):
            token = re.sub(r"[\W_]+", "", str(word.get("word", "")).lower())
            if not token:
                continue
            word_start = _coerce_float(word.get("start"))
            word_end = _coerce_float(word.get("end"))
            timed = word_start is not None and word_end is not None
            heard.append(
                {
                    "segment": index,
                    "position": position,
                    "token": token,
                    "time": (
                        (word_start + word_end) / 2
                        if word_start is not None and word_end is not None
                        else (start + end) / 2
                    ),
                    "score": (_coerce_float(word.get("score")) or 0.0) if timed else 0,
                }
            )
    return heard


def _looped_words(segments: list[dict[str, Any]]) -> list[_HeardWord]:
    """Words Whisper wrote over and over that the audio doesn't back up."""
    heard = _heard_words(segments)
    tokens = [word["token"] for word in heard]
    looped: list[_HeardWord] = []
    first = 0
    while first < len(heard):
        longest = first
        for size in range(1, LOOP_MAX_PHRASE_WORDS + 1):
            last = first + size
            while last < len(heard) and tokens[last] == tokens[last - size]:
                last += 1
            if (last - first) // size >= LOOP_MIN_REPEATS:
                longest = max(longest, last)
        run = heard[first:longest]
        if run and sum(word["score"] for word in run) / len(run) < LOOP_MAX_MEAN_SCORE:
            looped.extend(run)
        first = max(longest, first + 1)
    return looped


def _without_looped_words(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    looped = {(word["segment"], word["position"]) for word in _looped_words(segments)}
    kept: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        if not any(segment_index == index for segment_index, _ in looped):
            kept.append(segment)
            continue
        words = segment.get("words") or []
        parts = words or str(segment.get("text", "")).split()
        left = [part for i, part in enumerate(parts) if (index, i) not in looped]
        if not left:
            continue
        if words:
            text = _clean_segment_text([str(word.get("word", "")) for word in left])
            start = next((w["start"] for w in left if "start" in w), segment["start"])
            kept.append({**segment, "words": left, "text": text, "start": start})
        else:
            kept.append({**segment, "text": " ".join(left)})
    return kept


def _load_lead_vocals_16k(vocals_path: Path) -> np.ndarray:
    import librosa

    lead, sample_rate = load_vocals(vocals_path)
    return librosa.resample(lead, orig_sr=sample_rate, target_sr=16000).astype(
        np.float32
    )


def _hear_loops_again(
    raw_segments: list[dict[str, Any]],
    looped: list[_HeardWord],
    lead: np.ndarray,
    model: Any,
    *,
    batch_size: int,
    language: str | None,
) -> list[dict[str, Any]]:
    """Whisper's segments, with the ones it looped in heard again on the lead alone."""
    segments: list[dict[str, Any]] = []
    for segment in raw_segments:
        start, end = float(segment["start"]), float(segment["end"])
        if not any(start <= word["time"] <= end for word in looped):
            segments.append(segment)
            continue
        clip = lead[int(start * 16000) : int(end * 16000)]
        if not len(clip):
            continue
        again = model.transcribe(
            clip, batch_size=batch_size, language=language, task="transcribe"
        )
        segments.extend(
            {
                **part,
                "start": part["start"] + start,
                "end": min(part["end"] + start, end),
                "text": _shorten_held_sounds(str(part.get("text", ""))),
            }
            for part in again.get("segments", [])
        )
    return segments


def _resolve_asr_provider(provider: str | None) -> ASRProvider:
    requested = (provider or DEFAULT_ASR_PROVIDER).strip().lower()
    provider_aliases = {
        "whisper": "whisperx",
        "whisperx": "whisperx",
        "qwen": "qwen3",
        "qwen3": "qwen3",
        "qwen3-asr": "qwen3",
    }
    resolved = provider_aliases.get(requested)
    if resolved:
        return resolved

    logger.warning("Unknown ASR provider '%s'; falling back to WhisperX", requested)
    return "whisperx"


def _coerce_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _read_object_value(obj: Any, keys: list[str]) -> Any:
    for key in keys:
        if isinstance(obj, dict) and key in obj:
            return obj[key]
        if hasattr(obj, key):
            return getattr(obj, key)
    return None


def _clean_segment_text(words: list[str]) -> str:
    raw = " ".join(word for word in words if word)
    return _normalize_text(re.sub(r"\s+([.,!?;:])", r"\1", raw))


def _clamp_confidence(value: float) -> float:
    return max(0.0, min(1.0, value))


def _resolve_qwen_confidence(entry: Any) -> float | None:
    raw_confidence = _coerce_float(
        _read_object_value(
            entry,
            ["score", "confidence", "probability", "prob", "conf", "avg_logprob"],
        )
    )
    if raw_confidence is None:
        return None

    # Handle multiple possible formats from ASR backends.
    if 0.0 <= raw_confidence <= 1.0:
        return _clamp_confidence(raw_confidence)
    if 1.0 < raw_confidence <= 100.0:
        return _clamp_confidence(raw_confidence / 100.0)

    # Log-prob style confidence (often negative) mapped to [0,1] without extra deps.
    if raw_confidence < 0.0:
        if raw_confidence <= -6.0:
            return 0.01
        if raw_confidence <= -4.0:
            return 0.05
        if raw_confidence <= -2.0:
            return 0.15
        if raw_confidence <= -1.0:
            return 0.35
        if raw_confidence <= -0.5:
            return 0.55
        return 0.75

    return _clamp_confidence(raw_confidence)


def _estimate_qwen_confidence(
    *, word_text: str, start: float, end: float, prev_end: float | None
) -> float:
    duration = max(0.0, end - start)
    score = 0.2

    if 0.06 <= duration <= 1.2:
        score += 0.45
    if 0.12 <= duration <= 0.7:
        score += 0.2

    if prev_end is not None:
        gap = start - prev_end
        if -0.2 <= gap <= 1.0:
            score += 0.1
        elif gap > 2.0:
            score -= 0.1

    if re.search(r"[A-Za-z0-9]", word_text):
        score += 0.05

    return round(_clamp_confidence(score), 3)


def _segment_words(
    raw_words: list[dict[str, Any]], *, segment_start: float
) -> list[dict[str, Any]]:
    """Turn one ASR segment's words into stored words, one per whitespace token.

    Each gets its line_index once the segment is cut into lines.

    WhisperX leaves some words untimed (numbers, symbols). They're kept, with
    the previous word's end as their time and a score of 0, so that the line
    text built from these words has nothing the word list lacks. Punctuation
    the ASR returns as its own word is attached to the word before it.
    """
    words: list[dict[str, Any]] = []
    last_end = segment_start
    for raw_word in raw_words:
        raw_start = _coerce_float(raw_word.get("start"))
        raw_end = _coerce_float(raw_word.get("end"))
        timed = raw_start is not None and raw_end is not None
        word_start = raw_start if raw_start is not None and timed else last_end
        word_end = raw_end if raw_end is not None and timed else last_end
        for token in _normalize_text(str(raw_word.get("word", ""))).split():
            if words and not any(char.isalnum() for char in token):
                words[-1]["word"] += token
                continue
            words.append(
                {
                    "word": token,
                    "start": round(word_start, 3),
                    "end": round(word_end, 3),
                    "score": (
                        round(_coerce_float(raw_word.get("score")) or 0.0, 3)
                        if timed
                        else 0.0
                    ),
                }
            )
        last_end = word_end
    return words


def _build_transcription_result(
    *,
    song_id: str,
    segments: list[dict[str, Any]],
    language: str,
    provider: ASRProvider,
    model_name: str,
    started_at: float,
) -> TranscribedLyricsResult | None:
    plain_lines: list[str] = []
    synced_lines: list[str] = []
    aligned_words: list[dict[str, Any]] = []

    for segment in segments:
        segment_start = _coerce_float(segment.get("start"))
        if segment_start is None:
            # No timestamp, so no place in the synced lyrics.
            continue

        segment_words = _segment_words(
            segment.get("words", []), segment_start=segment_start
        )
        if not segment_words:
            # No word timing to cut it by: the segment is one line.
            text = _normalize_text(str(segment.get("text", "")))
            if text:
                plain_lines.append(text)
                synced_lines.append(f"{format_lrc_timestamp(segment_start)}{text}")
            continue

        # A segment can be half a minute of singing; cut it into lines.
        for part_number, line_words in enumerate(split_words_into_lines(segment_words)):
            line_index = len(synced_lines)
            for word in line_words:
                word["line_index"] = line_index
            # The line is built from its words, so the stored text and the
            # stored words read the same, word for word.
            text = " ".join(word["word"] for word in line_words)
            line_start = segment_start if part_number == 0 else line_words[0]["start"]
            plain_lines.append(text)
            synced_lines.append(f"{format_lrc_timestamp(line_start)}{text}")
            aligned_words.extend(line_words)

    if not plain_lines or not synced_lines:
        logger.warning(
            "%s ASR produced unusable lyric content for %s", provider, song_id
        )
        log_lyrics_event(song_id, "lyrics_asr_empty", provider=provider)
        return None

    mean_score = (
        round(sum(word["score"] for word in aligned_words) / len(aligned_words), 3)
        if aligned_words
        else 0.0
    )
    instrumental_intervals = (
        _build_instrumental_intervals(aligned_words) if aligned_words else []
    )
    aligned_at = datetime.now(timezone.utc).isoformat()

    result: TranscribedLyricsResult = {
        "plain_lyrics": "\n".join(plain_lines),
        "synced_lyrics": "\n".join(synced_lines),
        "alignment": {
            "words": aligned_words,
            "instrumental_intervals": instrumental_intervals,
            "language": language or "unknown",
            "aligned_at": aligned_at,
            "word_count": len(aligned_words),
            "line_count": len(plain_lines),
            "mean_score": mean_score,
            "asr_provider": provider,
            "asr_model": model_name,
        },
        "asr_provider": provider,
        "asr_model": model_name,
    }

    log_lyrics_event(
        song_id,
        "lyrics_asr_finished",
        provider=provider,
        model=model_name,
        elapsed_ms=round((perf_counter() - started_at) * 1000, 1),
        line_count=len(plain_lines),
        word_count=len(aligned_words),
        mean_score=mean_score,
        language=result["alignment"]["language"],
    )
    return result


def _resolve_qwen_language(language: str | None) -> str | None:
    if not language:
        return None

    normalized = language.strip()
    if not normalized:
        return None

    language_map = {
        "en": "English",
        "zh": "Chinese",
        "yue": "Cantonese",
        "ja": "Japanese",
        "ko": "Korean",
        "fr": "French",
        "de": "German",
        "es": "Spanish",
        "it": "Italian",
        "pt": "Portuguese",
    }
    return language_map.get(normalized.lower(), normalized)


def _segment_qwen_timestamps(time_stamps: Any) -> list[dict[str, Any]]:
    words: list[dict[str, Any]] = []
    prev_end: float | None = None
    for entry in time_stamps or []:
        word_text = _normalize_text(
            str(_read_object_value(entry, ["text", "word", "token"]) or "")
        )
        start = _coerce_float(_read_object_value(entry, ["start_time", "start"]))
        end = _coerce_float(_read_object_value(entry, ["end_time", "end"]))
        if not word_text or start is None or end is None:
            continue
        explicit_confidence = _resolve_qwen_confidence(entry)
        confidence = (
            round(explicit_confidence, 3)
            if explicit_confidence is not None
            else _estimate_qwen_confidence(
                word_text=word_text, start=start, end=end, prev_end=prev_end
            )
        )
        words.append(
            {"word": word_text, "start": start, "end": end, "score": confidence}
        )
        prev_end = end

    if not words:
        return []

    return [
        {
            "start": line_words[0]["start"],
            "end": line_words[-1]["end"],
            "text": _clean_segment_text([item["word"] for item in line_words]),
            "words": line_words,
        }
        for line_words in split_words_into_lines(words)
    ]


def _silences(segments: list[dict[str, Any]]) -> list[tuple[float, float]]:
    """Stretches of SKIPPED_MIN_SECONDS or more in which no word starts."""
    starts: list[float] = []
    for segment in segments:
        start = _coerce_float(segment.get("start"))
        if start is None:
            continue
        words = _segment_words(segment.get("words") or [], segment_start=start)
        if words:
            starts.extend(word["start"] for word in words)
        else:
            # No word times: all of it counts as heard.
            end = int(_coerce_float(segment.get("end")) or start)
            starts.extend([start, *map(float, range(int(start) + 1, end + 1))])
    edges = [-SKIPPED_AFTER_SECONDS, *sorted(starts), float("inf")]
    return [(a, b) for a, b in pairwise(edges) if b - a >= SKIPPED_MIN_SECONDS]


def _with_skipped_singing(
    segments: list[dict[str, Any]], others: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    """`segments`, with the words `others` heard where they have none, and how
    many words that added."""
    heard = [
        word
        for segment in others
        if (start := _coerce_float(segment.get("start"))) is not None
        for word in _segment_words(segment.get("words") or [], segment_start=start)
    ]
    merged = list(segments)
    added = 0
    for start, end in _silences(segments):
        run = [
            word
            for word in heard
            if start + SKIPPED_AFTER_SECONDS
            < word["start"]
            < end - SKIPPED_BEFORE_SECONDS
        ]
        if len(run) < SKIPPED_MIN_WORDS:
            continue
        added += len(run)
        run.sort(key=lambda word: word["start"])
        run[-1]["end"] = min(run[-1]["end"], end)
        parts: list[dict[str, Any]] = [{"start": run[0]["start"], "words": run}]
        for segment in merged:
            parts.extend(_cut_at(segment, run[0]["start"]))
        merged = sorted(parts, key=lambda part: _coerce_float(part.get("start")) or 0.0)
    return merged, added


def _cut_at(segment: dict[str, Any], time: float) -> list[dict[str, Any]]:
    """The segment as one part before `time` and one after. A word held past
    `time` ends there."""
    start = _coerce_float(segment.get("start"))
    if start is None or start >= time or not segment.get("words"):
        return [segment]
    words = _segment_words(segment["words"], segment_start=start)
    before = [
        {**word, "end": min(word["end"], time)}
        for word in words
        if word["start"] < time
    ]
    after = [word for word in words if word["start"] >= time]
    parts = [{"start": start, "words": before}] if before else []
    if after:
        parts.append({"start": after[0]["start"], "words": after})
    return parts


def _transcribe_with_whisperx(
    *,
    song_id: str,
    vocals_path: Path,
    resolved_device: str,
    transcription_language: str | None,
    model_name: str,
    batch_size: int,
    started_at: float,
    hear_skipped: bool = False,
) -> TranscribedLyricsResult | None:
    """Transcribe with one model. With `hear_skipped`, the small model then
    listens too, for the singing this one skipped."""

    def hear(model: str, batch: int) -> tuple[list[dict[str, Any]], str] | None:
        return _hear_with_whisperx(
            song_id=song_id,
            vocals_path=vocals_path,
            resolved_device=resolved_device,
            transcription_language=transcription_language,
            model_name=model,
            batch_size=batch,
        )

    try:
        heard = hear(model_name, batch_size)
    except TranscriptionFailedError:
        # Logged where it broke. The small model may still manage.
        if not hear_skipped:
            raise
        heard = None
    if heard is None:
        if not hear_skipped:
            return None
        model_name = DEFAULT_WHISPER_MODEL
        heard = hear(model_name, DEFAULT_BATCH_SIZE)
        if heard is None:
            return None
    elif hear_skipped and _silences(heard[0]):
        try:
            second = hear(DEFAULT_WHISPER_MODEL, DEFAULT_BATCH_SIZE)
        except TranscriptionFailedError:
            # What the first model heard still counts.
            second = None
        if second is not None:
            segments, added = _with_skipped_singing(heard[0], second[0])
            heard = (segments, heard[1])
            log_lyrics_event(
                song_id,
                "lyrics_asr_skipped_singing_heard",
                provider="whisperx",
                added_word_count=added,
            )
    segments, language = heard
    return _build_transcription_result(
        song_id=song_id,
        segments=segments,
        language=language,
        provider="whisperx",
        model_name=model_name,
        started_at=started_at,
    )


def _hear_with_whisperx(
    *,
    song_id: str,
    vocals_path: Path,
    resolved_device: str,
    transcription_language: str | None,
    model_name: str,
    batch_size: int,
) -> tuple[list[dict[str, Any]], str] | None:
    """What one Whisper model hears, as segments with timed words, and the language.

    The models are off the GPU when this returns, so they're never on it
    together with the next pass's, or the next song's.
    """
    models: dict[str, Any] = {}
    try:
        return _hear_with_models(
            models,
            song_id=song_id,
            vocals_path=vocals_path,
            resolved_device=resolved_device,
            transcription_language=transcription_language,
            model_name=model_name,
            batch_size=batch_size,
        )
    finally:
        # WhisperX's imports can fail inside and keep their traceback, which
        # keeps the frames below alive for good. So the models are only ever in
        # this dict, never in a local there.
        models.clear()
        if _is_cuda_device(resolved_device):
            gc.collect()
            free_cached_gpu_memory()


def _hear_with_models(
    models: dict[str, Any],
    *,
    song_id: str,
    vocals_path: Path,
    resolved_device: str,
    transcription_language: str | None,
    model_name: str,
    batch_size: int,
) -> tuple[list[dict[str, Any]], str] | None:
    """_hear_with_whisperx's work. Loads its models into `models`."""
    import whisperx

    compute_type = "float16" if _is_cuda_device(resolved_device) else "int8"
    activity_started = False
    try:
        if _is_cuda_device(resolved_device):
            begin_gpu_activity(
                f"lyrics-asr:whisperx:{transcription_language or 'auto'}"
            )
            activity_started = True

        audio = load_sung_vocals_16k(vocals_path, alignment_mode="asr")

        model_load_started_at = perf_counter()
        models["whisper"] = whisperx.load_model(
            model_name,
            resolved_device,
            compute_type=compute_type,
            language=transcription_language,
        )
        log_lyrics_event(
            song_id,
            "lyrics_asr_model_loaded",
            provider="whisperx",
            elapsed_ms=round((perf_counter() - model_load_started_at) * 1000, 1),
            language=transcription_language,
            device=resolved_device,
            model=model_name,
        )

        transcribe_started_at = perf_counter()
        transcription = models["whisper"].transcribe(
            audio,
            batch_size=batch_size,
            language=transcription_language,
            task="transcribe",
        )
        log_lyrics_event(
            song_id,
            "lyrics_asr_transcribe_finished",
            provider="whisperx",
            elapsed_ms=round((perf_counter() - transcribe_started_at) * 1000, 1),
        )
    except Exception as exc:
        # A full GPU isn't this song's fault: the task waits and tries again.
        if is_cuda_out_of_memory(exc):
            raise
        logger.error(
            "WhisperX ASR transcription failed for %s", vocals_path, exc_info=True
        )
        log_lyrics_event(song_id, "lyrics_asr_failed", provider="whisperx")
        raise TranscriptionFailedError(f"{type(exc).__name__}: {exc}") from exc
    finally:
        if activity_started:
            end_gpu_activity(f"lyrics-asr:whisperx:{transcription_language or 'auto'}")

    raw_segments = (
        transcription.get("segments", []) if isinstance(transcription, dict) else []
    )
    if not raw_segments:
        logger.warning("WhisperX ASR produced no segments for %s", vocals_path)
        log_lyrics_event(song_id, "lyrics_asr_empty", provider="whisperx")
        return None
    raw_segments = [
        {**segment, "text": _shorten_held_sounds(str(segment.get("text", "")))}
        for segment in raw_segments
    ]

    aligned_result: dict[str, Any] | None = None
    align_language = (
        transcription.get("language") if isinstance(transcription, dict) else None
    ) or transcription_language
    align_activity_started = False
    try:
        if _is_cuda_device(resolved_device):
            begin_gpu_activity(f"lyrics-asr-align:whisperx:{align_language or 'auto'}")
            align_activity_started = True
        models["align"], metadata = whisperx.load_align_model(
            language_code=align_language, device=resolved_device
        )

        def align(segments: list[dict[str, Any]]) -> dict[str, Any]:
            return whisperx.align(
                segments,
                models["align"],
                metadata,
                audio,
                resolved_device,
                return_char_alignments=False,
            )

        aligned_result = align(raw_segments)
        looped = _looped_words(aligned_result.get("segments", []))
        if looped:
            raw_segments = _hear_loops_again(
                raw_segments,
                looped,
                _load_lead_vocals_16k(vocals_path),
                models["whisper"],
                batch_size=batch_size,
                language=align_language,
            )
            aligned_result = align(raw_segments) if raw_segments else {}
            # A stretch that loops on the lead too is left blank.
            raw_segments = _without_looped_words(aligned_result.get("segments", []))
            aligned_result = {"segments": raw_segments}
            log_lyrics_event(
                song_id,
                "lyrics_asr_loop_heard_again",
                provider="whisperx",
                looped_word_count=len(looped),
            )
        log_lyrics_event(
            song_id,
            "lyrics_asr_align_finished",
            provider="whisperx",
            segment_count=len(raw_segments),
            language=align_language,
        )
    except Exception as exc:
        # A full GPU isn't this song's fault: the task waits and tries again.
        if is_cuda_out_of_memory(exc):
            raise
        logger.warning(
            "WhisperX ASR alignment failed for %s; using segment timestamps only",
            vocals_path,
            exc_info=True,
        )
        log_lyrics_event(
            song_id,
            "lyrics_asr_align_failed",
            provider="whisperx",
            language=align_language,
        )
    finally:
        if align_activity_started:
            end_gpu_activity(f"lyrics-asr-align:whisperx:{align_language or 'auto'}")

    segments = raw_segments
    if isinstance(aligned_result, dict) and aligned_result.get("segments"):
        segments = aligned_result["segments"]
    return segments, align_language or "unknown"


def _transcribe_with_qwen3(
    *,
    song_id: str,
    vocals_path: Path,
    resolved_device: str,
    transcription_language: str | None,
    model_name: str,
    batch_size: int,
    started_at: float,
) -> TranscribedLyricsResult | None:
    try:
        import torch
        from qwen_asr import Qwen3ASRModel
    except ImportError as exc:
        logger.error("qwen-asr dependency is not installed; cannot run Qwen3 ASR")
        log_lyrics_event(
            song_id, "lyrics_asr_failed", provider="qwen3", reason="missing_dependency"
        )
        raise TranscriptionFailedError("qwen-asr is not installed") from exc

    qwen_language = _resolve_qwen_language(transcription_language)
    aligner_checkpoint = QWEN_FORCED_ALIGNER
    use_aligner = bool(aligner_checkpoint)
    max_new_tokens = QWEN_MAX_NEW_TOKENS

    qwen_dtype = torch.bfloat16 if _is_cuda_device(resolved_device) else torch.float32
    model_kwargs: dict[str, Any] = {
        "dtype": qwen_dtype,
        "device_map": resolved_device if _is_cuda_device(resolved_device) else "cpu",
        "max_inference_batch_size": max(1, int(batch_size)),
        "max_new_tokens": max(128, max_new_tokens),
    }
    if use_aligner:
        model_kwargs["forced_aligner"] = aligner_checkpoint
        model_kwargs["forced_aligner_kwargs"] = {
            "dtype": qwen_dtype,
            "device_map": (
                resolved_device if _is_cuda_device(resolved_device) else "cpu"
            ),
        }

    activity_started = False
    try:
        if _is_cuda_device(resolved_device):
            begin_gpu_activity(f"lyrics-asr:qwen3:{transcription_language or 'auto'}")
            activity_started = True

        model_load_started_at = perf_counter()
        model = Qwen3ASRModel.from_pretrained(model_name, **model_kwargs)
        log_lyrics_event(
            song_id,
            "lyrics_asr_model_loaded",
            provider="qwen3",
            elapsed_ms=round((perf_counter() - model_load_started_at) * 1000, 1),
            language=qwen_language,
            device=resolved_device,
            model=model_name,
            forced_aligner=aligner_checkpoint if use_aligner else None,
        )

        transcribe_started_at = perf_counter()
        results = model.transcribe(
            audio=str(vocals_path),
            language=qwen_language,
            return_time_stamps=use_aligner,
        )
        log_lyrics_event(
            song_id,
            "lyrics_asr_transcribe_finished",
            provider="qwen3",
            elapsed_ms=round((perf_counter() - transcribe_started_at) * 1000, 1),
        )
    except Exception as exc:
        # A full GPU isn't this song's fault: the task waits and tries again.
        if is_cuda_out_of_memory(exc):
            raise
        logger.error(
            "Qwen3 ASR transcription failed for %s", vocals_path, exc_info=True
        )
        log_lyrics_event(song_id, "lyrics_asr_failed", provider="qwen3")
        raise TranscriptionFailedError(f"{type(exc).__name__}: {exc}") from exc
    finally:
        if activity_started:
            end_gpu_activity(f"lyrics-asr:qwen3:{transcription_language or 'auto'}")

    if isinstance(results, list):
        primary_result = results[0] if results else None
    else:
        primary_result = results
    if primary_result is None:
        logger.warning("Qwen3 ASR returned no result for %s", vocals_path)
        log_lyrics_event(song_id, "lyrics_asr_empty", provider="qwen3")
        return None

    text = _normalize_text(str(_read_object_value(primary_result, ["text"]) or ""))
    language = _normalize_text(
        str(
            _read_object_value(primary_result, ["language"])
            or transcription_language
            or "unknown"
        )
    )
    time_stamps = _read_object_value(primary_result, ["time_stamps", "timestamps"])

    segments = _segment_qwen_timestamps(time_stamps)
    if not segments and text:
        segments = [{"start": 0.0, "end": 0.0, "text": text, "words": []}]

    if not segments:
        logger.warning("Qwen3 ASR produced no segments for %s", vocals_path)
        log_lyrics_event(song_id, "lyrics_asr_empty", provider="qwen3")
        return None

    return _build_transcription_result(
        song_id=song_id,
        segments=segments,
        language=language,
        provider="qwen3",
        model_name=model_name,
        started_at=started_at,
    )


def _has_room_for_turbo(device: str) -> bool:
    if not _is_cuda_device(device):
        return False
    import torch

    card = torch.cuda.get_device_properties(torch.device(device))
    return card.total_memory >= GPU_WHISPER_MIN_CARD_BYTES


def transcribe_lyrics_from_vocals(
    vocals_path: Path,
    language: str = "en",
    device: str = "auto",
    model_name: str | None = None,
    batch_size: int | None = None,
    provider: str | None = None,
) -> TranscribedLyricsResult | None:
    """Transcribe vocals and format the result for lyrics storage.

    WhisperX hears the lead and backing vocals together, like alignment: lines
    in the backing stem are silence on the lead. Qwen3 (experiments only) hears
    the file it's given.

    With no `model_name`, a GPU with room for it uses the turbo model, and the
    small one for singing that skips; anything else uses the small one alone.

    Returns None when no words were heard. Raises TranscriptionFailedError when
    transcription itself broke.
    """
    song_id = _song_id_from_vocals_path(vocals_path)
    resolved_provider = _resolve_asr_provider(provider)
    resolved_device = _resolve_alignment_device(device)
    transcription_language = (language or "").strip() or None
    requested_model_name = (model_name or "").strip()
    use_turbo = (
        resolved_provider == "whisperx"
        and not requested_model_name
        and _has_room_for_turbo(resolved_device)
    )
    if use_turbo:
        default_model_name = GPU_WHISPER_MODEL
    elif resolved_provider == "qwen3":
        default_model_name = DEFAULT_QWEN_MODEL
    else:
        default_model_name = DEFAULT_WHISPER_MODEL
    resolved_model_name = requested_model_name or default_model_name
    batch_size = batch_size or (
        GPU_WHISPER_BATCH_SIZE if use_turbo else DEFAULT_BATCH_SIZE
    )

    logger.info(
        "Transcribing vocals for song %s with %s ASR (language=%s, device=%s, model=%s)",
        song_id,
        resolved_provider,
        transcription_language,
        resolved_device,
        resolved_model_name,
    )
    log_lyrics_event(
        song_id,
        "lyrics_asr_started",
        provider=resolved_provider,
        language=transcription_language,
        device=resolved_device,
        model=resolved_model_name,
    )

    started_at = perf_counter()
    if resolved_provider == "qwen3":
        return _transcribe_with_qwen3(
            song_id=song_id,
            vocals_path=vocals_path,
            resolved_device=resolved_device,
            transcription_language=transcription_language,
            model_name=resolved_model_name,
            batch_size=batch_size,
            started_at=started_at,
        )

    return _transcribe_with_whisperx(
        song_id=song_id,
        vocals_path=vocals_path,
        resolved_device=resolved_device,
        transcription_language=transcription_language,
        model_name=resolved_model_name,
        batch_size=batch_size,
        started_at=started_at,
        hear_skipped=use_turbo,
    )
