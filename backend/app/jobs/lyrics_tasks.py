"""Lyrics-alignment tasks."""

import json
import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Any, Optional, cast

from app.db.models import JobStatus
from app.services.gpu_memory import (
    free_cached_gpu_memory,
    is_cuda_out_of_memory,
    track_gpu_memory,
)
from app.services.lyrics_analysis import analyze_lyrics, parse_lrc_lines
from app.services.lyrics_line_fixes import apply_fixes_to_attempts
from app.services.lyrics_line_split import split_long_lines
from app.services.lyrics_origin import (
    mark_lyrics_from_source,
    mark_lyrics_not_transcript,
    mark_lyrics_transcript,
)
from app.services.lyrics_selection import SongData, select_initial_lyrics
from app.services.lyrics_timing import log_lyrics_event

from ._shared import (
    TRANSIENT_RETRY_DELAYS,
    _complete_lyrics_alignment_job,
    _get_lyrics_job_id,
    _update_lyrics_alignment_job,
    job_repository,
)
from .lyrics_support import build_alignment_attempts_for_song, run_alignment_attempt
from .metadata_tasks import queue_vocal_range_if_ready
from .task_queue import task_queue

if TYPE_CHECKING:
    from app.services.lyrics_offset import LrcOffsetSweep
    from app.services.lyrics_options import FoundOption

logger = logging.getLogger(__name__)

# An alignment is stored when its mean word score reaches this.
MIN_ALIGNMENT_SCORE = 0.3
# A swept LRC shift is applied only when it beats the unshifted score by this
# much. Measured on known-good songs: a real 1.5–9s offset gains ≥0.058, an
# already-correct LRC gains ≤0.006.
MIN_OFFSET_GAIN = 0.03
# Lyrics are re-timed from an ASR transcript only when at least this share of
# their words matched it. Below it, the text is likely another song or version.
MIN_RETIME_MATCH_RATIO = 0.5
# At most this many synced options are lined up with the vocals in one run,
# most confident first.
MAX_TIMED_OPTIONS = 8
# A run within this long of the last search reuses its options instead of
# asking every source again (the add-time search runs minutes before).
OPTIONS_FRESH_SECONDS = 600


def _format_synced_lyrics_for_storage(content: str, min_confidence: float = 0.3) -> str:
    analysis = analyze_lyrics(content, min_confidence=min_confidence)
    if analysis["candidates"] and analysis["modified_lrc"] != content:
        return analysis["modified_lrc"]
    return content


def _build_alignment_attempts(
    song: SongData,
    include_remote: bool = True,
    max_remote_results: int = 3,
    rejected_keys: Collection[str] = (),
) -> list[dict]:
    """The candidates to line up, most confident first.

    With `include_remote` they're the song's lyrics options, after asking
    every source (unless a search ran moments ago): see
    services/lyrics_options.py. Without it (hand-picked lyrics, a timing-only
    report) only the lyrics on screen are timed.
    """
    if not include_remote:
        return build_alignment_attempts_for_song(
            song,
            include_remote=False,
            max_remote_results=max_remote_results,
            rejected_keys=rejected_keys,
        )
    return _attempts_from_options(song["id"])


def _attempts_from_options(song_id: str, *, search: bool = True) -> list[dict]:
    """Search for the song's lyrics options, store them and turn them into attempts."""
    from datetime import timedelta, timezone

    from sqlalchemy import func

    from app.db.database import get_db_session
    from app.db.models import LyricsOption
    from app.repositories.song_repository import SongRepository
    from app.services import lyrics_option_service as options_service

    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        if song is None:
            return []
        query = options_service.song_search(song)
        last_found = (
            session.query(func.max(LyricsOption.found_at))
            .filter(LyricsOption.song_id == song_id, LyricsOption.source != "stored")
            .scalar()
        )
    if last_found is not None and last_found.tzinfo is None:
        last_found = last_found.replace(tzinfo=timezone.utc)
    fresh = last_found is not None and datetime.now(timezone.utc) - last_found < (
        timedelta(seconds=OPTIONS_FRESH_SECONDS)
    )
    found = options_service.search_options(query) if search and not fresh else []

    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        if song is None:
            return []
        options = options_service.merge_found(session, song, found)
        session.commit()
        return options_service.attempts_from_options(
            options, shown_id=song.lyrics_option_id
        )


def _format_synced_attempts(attempts: list[dict]) -> list[dict]:
    """Format every synced candidate before it's aligned.

    Formatting inserts blank break lines, which renumbers lines, so a candidate
    has to be aligned in the form it will be stored in. Candidates that turn
    out identical after formatting are aligned once.
    """
    formatted: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for attempt in attempts:
        if attempt["source_type"] == "synced":
            attempt = {
                **attempt,
                "content": _format_synced_lyrics_for_storage(attempt["content"]),
            }
        key = (attempt["source_type"], attempt["content"])
        if key in seen:
            continue
        seen.add(key)
        formatted.append(attempt)
    return formatted


def _fit_words_to_lyrics(
    song_id: str,
    alignment: Mapping[str, Any],
    *,
    content: str,
    source: str,
) -> dict[str, Any] | None:
    """Point every word's line_index into `content`, the exact LRC stored beside it.

    Returns the alignment with line indexes and instrumental intervals derived
    from that text, or None when the words don't read as that text word for
    word. Storing those would highlight different words than the screen shows.
    """
    from app.services.lyrics_alignment import (
        _build_instrumental_intervals,
        recompute_alignment_line_indices,
    )

    words = recompute_alignment_line_indices(alignment["words"], content=content)
    if words is None:
        logger.warning(
            "Lyrics words don't match the lyrics text for song %s (source=%s)",
            song_id,
            source,
        )
        log_lyrics_event(
            song_id,
            "lyrics_words_mismatch",
            source=source,
            word_count=len(alignment["words"]),
        )
        return None

    relabelled = sum(
        1
        for old, new in zip(alignment["words"], words)
        if old["line_index"] != new["line_index"]
    )
    if relabelled:
        log_lyrics_event(
            song_id, "lyrics_words_relabelled", source=source, word_count=relabelled
        )
    return {
        **alignment,
        "words": _with_guesses_marked(song_id, words, content=content, source=source),
        "instrumental_intervals": _build_instrumental_intervals(words),
    }


def _with_guesses_marked(
    song_id: str, words: Sequence[Mapping[str, Any]], *, content: str, source: str
) -> list[dict[str, Any]]:
    """Give every word of a line the AI guessed `guess: True`; the TV shows it differently."""
    from app.db.database import get_db_session
    from app.services.lyrics_option_service import guessed_lines

    with get_db_session() as session:
        guesses = guessed_lines(session, song_id, source)
    if not guesses:
        return [dict(word) for word in words]
    guessed = {
        index
        for index, line in enumerate(parse_lrc_lines(content))
        if line["text"].strip() in guesses
    }
    return [
        {**word, "guess": True} if word["line_index"] in guessed else dict(word)
        for word in words
    ]


class LyricsChangedDuringRun(Exception):
    """A person saved or reported the song's lyrics while this run was going."""


def _lyrics_run_token(session, song) -> tuple:
    """What a run must still see before it writes: no new pick, report or line fix.

    A person saving lyrics changes `lyrics_hand_picked_at`; a report adds a
    row or bumps a count; a line fix adds, changes or removes a row. Any of
    them means this run's candidates are out of date.
    """
    from app.db.models import LyricsLineFix, LyricsReport

    reports = (
        session.query(LyricsReport.id, LyricsReport.report_count)
        .filter(LyricsReport.song_id == song.id)
        .order_by(LyricsReport.id)
        .all()
    )
    fixes = (
        session.query(LyricsLineFix.id, LyricsLineFix.new_text)
        .filter(LyricsLineFix.song_id == song.id)
        .order_by(LyricsLineFix.id)
        .all()
    )
    return (
        song.lyrics_hand_picked_at,
        tuple((row.id, row.report_count) for row in reports),
        tuple((row.id, row.new_text) for row in fixes),
    )


def _fetch_song_for_write(session, song_id: str, run_token: tuple | None):
    """The song, about to be written; raises if its lyrics changed since the run started."""
    from app.repositories.song_repository import SongRepository

    song = SongRepository(session).fetch(song_id)
    if (
        song is not None
        and run_token is not None
        and _lyrics_run_token(session, song) != run_token
    ):
        raise LyricsChangedDuringRun(song_id)
    return song


def _persist_initial_lyrics_candidate(
    song_id: str, candidate: dict[str, Any] | None, run_token: tuple | None = None
) -> tuple[bool, bool]:
    """Persist top remote lyrics candidate without overwriting existing lyric fields."""
    if not candidate:
        return (False, False)

    from app.db.database import get_db_session

    persisted_plain_lyrics = False
    persisted_synced_lyrics = False

    with get_db_session() as session:
        song = _fetch_song_for_write(session, song_id, run_token)
        if not song:
            return (False, False)

        if candidate["source_type"] == "synced" and not song.synced_lyrics:
            formatted_synced_lyrics = _format_synced_lyrics_for_storage(
                candidate["content"]
            )
            candidate["content"] = formatted_synced_lyrics
            song.synced_lyrics = formatted_synced_lyrics
            song.word_synced_lyrics = None
            persisted_synced_lyrics = True
        elif (
            candidate["source_type"] == "plain"
            and not song.plain_lyrics
            and not song.synced_lyrics
        ):
            song.plain_lyrics = candidate["content"]
            persisted_plain_lyrics = True

        if persisted_plain_lyrics or persisted_synced_lyrics:
            mark_lyrics_not_transcript(song)
            if candidate.get("option_id") is not None:
                song.lyrics_option_id = candidate["option_id"]
            session.commit()

    return (persisted_plain_lyrics, persisted_synced_lyrics)


def _with_long_lines_split(
    content: str, payload: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """The LRC and word payload to store, with lines too long to be one line cut.

    Cut from the words' timing (services/lyrics_line_split), so it runs on
    lyrics just aligned, before they're stored.
    """
    split = split_long_lines(content, payload)
    if split is None:
        return content, payload
    return split["synced_lyrics"], split["word_payload"]


def _build_word_sync_payload(
    result: Mapping[str, Any],
    *,
    source_type: str,
    source: str,
    attempt_index: int,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "words": result["words"],
        "instrumental_intervals": result.get("instrumental_intervals", []),
        "language": result["language"],
        "mean_score": result["mean_score"],
        "word_count": result["word_count"],
        "line_count": result["line_count"],
        "aligned_at": result["aligned_at"],
        "lyrics_source_type": source_type,
        "lyrics_source": source,
        "lyrics_attempt": attempt_index,
        **extra,
    }


def _offset_rejection_reason(sweep: "LrcOffsetSweep") -> str | None:
    if sweep["shift"] == 0.0:
        return "no_shift"
    if sweep["gain"] < MIN_OFFSET_GAIN:
        return "gain_too_small"
    if sweep["score"] < MIN_ALIGNMENT_SCORE:
        return "score_too_low"
    return None


def _apply_offset_correction(
    song_id: str,
    *,
    attempt: dict[str, Any],
    attempt_index: int,
    vocals_path: Path,
    language: str,
    run_token: tuple | None = None,
) -> dict[str, Any] | None:
    """Shift a low-scoring synced LRC to where the vocals actually are.

    Sweeps a range of global shifts (see sweep_lrc_offset), and if one clearly
    beats the LRC as-is, stores the shifted LRC together with its word timings.
    Returns the sweep and final alignment on success, None when the LRC should
    be left alone.

    The sweep can take minutes on a long song, so it stops when the song's
    lyrics change (LyricsChangedDuringRun) or another song is waiting for its
    lyrics (SweepInterrupted).
    """
    from app.services.lyrics_offset import SweepInterrupted, sweep_lrc_offset

    from .lyrics_dispatch import someone_is_waiting_for_lyrics

    def lyrics_changed() -> bool:
        return run_token is not None and _lyrics_changed_since(song_id, run_token)

    sweep_started_at = perf_counter()
    try:
        sweep = sweep_lrc_offset(
            attempt["content"],
            vocals_path,
            language=language,
            should_stop=lambda: lyrics_changed() or someone_is_waiting_for_lyrics(),
        )
    except SweepInterrupted:
        if lyrics_changed():
            raise LyricsChangedDuringRun(song_id) from None
        raise
    if sweep is None:
        log_lyrics_event(
            song_id, "lyrics_offset_sweep_failed", source=attempt["source"]
        )
        return None

    rejection_reason = _offset_rejection_reason(sweep)
    log_lyrics_event(
        song_id,
        "lyrics_offset_sweep_finished",
        source=attempt["source"],
        shift=sweep["shift"],
        score=sweep["score"],
        baseline_score=sweep["baseline_score"],
        gain=sweep["gain"],
        accepted=rejection_reason is None,
        rejection_reason=rejection_reason,
        elapsed_ms=round((perf_counter() - sweep_started_at) * 1000, 1),
    )
    if rejection_reason is not None:
        return None

    result = store_offset_corrected_lrc(
        song_id,
        content=attempt["content"],
        shift=sweep["shift"],
        vocals_path=vocals_path,
        language=language,
        source=attempt["source"],
        attempt_index=attempt_index,
        run_token=run_token,
    )
    if result is None:
        return None
    return {"sweep": sweep, "result": result}


def store_offset_corrected_lrc(
    song_id: str,
    *,
    content: str,
    shift: float,
    vocals_path: Path,
    language: str,
    source: str,
    attempt_index: int,
    run_token: tuple | None = None,
    min_score: float = MIN_ALIGNMENT_SCORE,
    before_write: Callable[[], None] | None = None,
) -> dict[str, Any] | None:
    """Shift the LRC by `shift`, align it, and store both on the song.

    Returns the alignment, or None when it scores below `min_score` or its
    words don't read as the stored text (nothing is written then).
    `before_write` runs just before the write and can raise to stop it.
    """
    from app.db.database import get_db_session
    from app.services.lyrics_alignment import align_lyrics_to_vocals
    from app.services.lyrics_offset import shift_lrc_timestamps

    corrected_lrc = _format_synced_lyrics_for_storage(
        shift_lrc_timestamps(content, shift)
    )
    # Formatting can insert blank break lines, which renumbers lines — align the
    # exact text being stored so every word's line_index points into it.
    result = align_lyrics_to_vocals(
        corrected_lrc, vocals_path, language=language, alignment_mode="offset_corrected"
    )
    if not result or result["mean_score"] < min_score:
        log_lyrics_event(
            song_id,
            "lyrics_offset_realign_rejected",
            source=source,
            shift=shift,
            mean_score=result["mean_score"] if result else None,
        )
        return None

    fitted = _fit_words_to_lyrics(song_id, result, content=corrected_lrc, source=source)
    if fitted is None:
        return None
    result = fitted

    if before_write is not None:
        before_write()
    with get_db_session() as session:
        song = _fetch_song_for_write(session, song_id, run_token)
        if not song:
            return None
        song.synced_lyrics, payload = _with_long_lines_split(
            corrected_lrc,
            _build_word_sync_payload(
                result,
                source_type="synced",
                source=source,
                attempt_index=attempt_index,
                offset_applied=shift,
            ),
        )
        song.word_synced_lyrics = json.dumps(payload)
        mark_lyrics_from_source(song, source)
        session.commit()

    return result


def _resolve_song_language(
    song_id: str,
    *,
    requested: str | None,
    stored: str | None,
    lyrics: str | None,
    vocals_path: Path,
) -> str:
    """The language to align in.

    In order: the one asked for, the song's, the language `lyrics` (the text
    this run aligns) are written in, a guess from the singing, English. The
    aligner times the lyrics' words, so their text decides; a confident reading
    of it is stored on the song. The singing is listened to only for a song
    with no lyrics (its language feeds transcription), and that guess is used
    for this run only: Whisper hears accented English as other languages.
    """
    from app.db.database import get_db_session
    from app.repositories.song_repository import SongRepository
    from app.services.lyrics_language import (
        DEFAULT_LANGUAGE,
        MIN_DETECTION_PROBABILITY,
        MIN_LYRICS_PROBABILITY,
        detect_lyrics_language,
        detect_vocals_language,
    )

    from_lyrics = None if requested or stored else detect_lyrics_language(lyrics)
    if requested:
        language, language_source = requested, "requested"
    elif stored:
        language, language_source = stored, "song"
    elif from_lyrics and from_lyrics["probability"] >= MIN_LYRICS_PROBABILITY:
        language, language_source = from_lyrics["language"], "lyrics"
        with get_db_session() as session:
            SongRepository(session).update(song_id, language=language)
    elif lyrics and lyrics.strip():
        # Too little text, or text that reads as no one language: English is a
        # safer guess for the words than one from the singing.
        language, language_source = DEFAULT_LANGUAGE, "default"
    else:
        _update_lyrics_alignment_job(
            song_id,
            status=JobStatus.PROCESSING,
            progress=15,
            message="Detecting the sung language",
        )
        detected = detect_vocals_language(song_id, vocals_path)
        if detected and detected["probability"] >= MIN_DETECTION_PROBABILITY:
            language, language_source = detected["language"], "detected"
        else:
            language, language_source = DEFAULT_LANGUAGE, "default"

    log_lyrics_event(
        song_id,
        "lyrics_language_resolved",
        language=language,
        language_source=language_source,
        lyrics_detection=from_lyrics,
    )
    return language


def _persist_asr_fallback(
    song_id: str,
    transcription: dict[str, Any],
    fallback_reason: str,
    rejected_keys: Collection[str] = (),
    run_token: tuple | None = None,
) -> bool:
    from app.db.database import get_db_session

    formatted_synced_lyrics = _format_synced_lyrics_for_storage(
        transcription["synced_lyrics"]
    )
    asr_provider = str(
        transcription.get("asr_provider")
        or transcription.get("alignment", {}).get("asr_provider")
        or "whisperx"
    )
    asr_model = str(
        transcription.get("asr_model")
        or transcription.get("alignment", {}).get("asr_model")
        or "unknown"
    )
    alignment = transcription["alignment"]
    if alignment["words"]:
        # Formatting inserted break lines; point the words at the formatted text.
        alignment = _fit_words_to_lyrics(
            song_id,
            alignment,
            content=formatted_synced_lyrics,
            source=f"asr:{asr_provider}",
        )
    alignment_payload = (
        {
            **alignment,
            "lyrics_source_type": "synced",
            "lyrics_source": f"asr:{asr_provider}",
            "lyrics_attempt": 0,
            "fallback_reason": fallback_reason,
            "asr_provider": asr_provider,
            "asr_model": asr_model,
        }
        if alignment is not None
        else None
    )

    with get_db_session() as session:
        song = _fetch_song_for_write(session, song_id, run_token)
        if not song:
            return False

        # Plain lyrics already stored (pasted or fetched) are the real words;
        # keep them, unless someone reported them as wrong.
        from app.services.lyrics_retiming import lyrics_words_key

        if (
            not song.plain_lyrics
            or lyrics_words_key(song.plain_lyrics, "plain") in rejected_keys
        ):
            song.plain_lyrics = transcription["plain_lyrics"]
        song.synced_lyrics = formatted_synced_lyrics
        # Without matching words the lyrics still scroll line by line.
        song.word_synced_lyrics = (
            json.dumps(alignment_payload) if alignment_payload else None
        )
        mark_lyrics_transcript(song)
        session.commit()

    transcription["synced_lyrics"] = formatted_synced_lyrics
    if alignment_payload:
        transcription["alignment"] = alignment_payload
    return True


def _retime_from_asr(
    song_id: str,
    attempts: list[dict[str, Any]],
    *,
    vocals_path: Path,
    language: str,
    reason: str,
    run_token: tuple | None = None,
    transcription: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Time a lyrics candidate's own text from an ASR transcript of the vocals.

    For songs whose lyrics couldn't be aligned as they are: plain lyrics, or
    synced lyrics with bad timestamps. The transcript only supplies the timing;
    the stored words are always the candidate's. Candidates are tried best
    match first. Returns the stored result, or None when ASR is unavailable or
    no candidate matches the singing well enough, leaving the lyrics untimed.
    A caller that already has the transcript passes it as `transcription`.
    """
    from app.services.lyrics_alignment import align_line_chunks
    from app.services.lyrics_retiming import (
        lrc_from_aligned_lines,
        lyrics_text_lines,
        plan_retiming,
    )
    from app.services.lyrics_transcription import (
        TranscriptionFailedError,
        transcribe_lyrics_from_vocals,
    )

    _update_lyrics_alignment_job(
        song_id,
        status=JobStatus.PROCESSING,
        progress=50,
        message="Timing the lyrics from the vocals",
    )
    log_lyrics_event(
        song_id,
        "lyrics_retime_requested",
        reason=reason,
        language=language,
        attempt_count=len(attempts),
    )

    try:
        transcription = transcription or transcribe_lyrics_from_vocals(
            vocals_path=vocals_path, language=language
        )
    except TranscriptionFailedError:
        # Logged where it broke. The song keeps the lyrics it has, untimed.
        transcription = None
    if not transcription:
        log_lyrics_event(song_id, "lyrics_retime_asr_unavailable", reason=reason)
        return None
    asr_source = f"asr:{transcription.get('asr_provider') or 'whisperx'}"
    asr_words = transcription["alignment"]["words"]

    matches = []
    for attempt_index, attempt in enumerate(attempts, 1):
        lines = lyrics_text_lines(attempt["content"], attempt["source_type"])
        plan = plan_retiming(lines, asr_words)
        log_lyrics_event(
            song_id,
            "lyrics_retime_matched",
            source=attempt["source"],
            source_type=attempt["source_type"],
            match_ratio=plan["match_ratio"] if plan else 0.0,
            line_count=len(lines),
            anchor_count=plan["anchor_count"] if plan else 0,
            chunk_count=len(plan["chunks"]) if plan else 0,
        )
        if plan and plan["match_ratio"] >= MIN_RETIME_MATCH_RATIO:
            matches.append((plan, lines, attempt, attempt_index))
    matches.sort(key=lambda match: match[0]["match_ratio"], reverse=True)

    for plan, lines, attempt, attempt_index in matches:
        # ASR only marks the chunks; forced alignment finds each line within
        # them, and the aligned lines become the LRC that is aligned for real.
        chunked = align_line_chunks(
            lines, plan["chunks"], vocals_path, language=language
        )
        retimed_lrc = (
            lrc_from_aligned_lines(lines, chunked["words"]) if chunked else None
        )
        if retimed_lrc is None:
            log_lyrics_event(
                song_id, "lyrics_retime_chunks_failed", source=attempt["source"]
            )
            continue
        retimed = _store_retimed_lrc(
            song_id,
            attempt,
            retimed_lrc,
            vocals_path=vocals_path,
            language=language,
            run_token=run_token,
            asr_source=asr_source,
            match_ratio=plan["match_ratio"],
            attempt_index=attempt_index,
        )
        if retimed:
            return retimed

    log_lyrics_event(
        song_id, "lyrics_retime_no_fit", reason=reason, matched_candidates=len(matches)
    )
    return None


def _store_retimed_lrc(
    song_id: str,
    attempt: dict[str, Any],
    retimed_lrc: str,
    *,
    vocals_path: Path,
    language: str,
    run_token: tuple | None,
    asr_source: str,
    match_ratio: float,
    attempt_index: int = 1,
) -> dict[str, Any] | None:
    """Store a candidate whose line times came from the recording, if it lines up."""
    from app.db.database import get_db_session
    from app.services.lyrics_alignment import align_lyrics_to_vocals

    lrc = _format_synced_lyrics_for_storage(retimed_lrc)
    result = align_lyrics_to_vocals(
        lrc, vocals_path, language=language, alignment_mode="retimed"
    )
    if not result or result["mean_score"] < MIN_ALIGNMENT_SCORE:
        log_lyrics_event(
            song_id,
            "lyrics_retime_rejected",
            source=attempt["source"],
            mean_score=result["mean_score"] if result else None,
        )
        return None
    fitted = _fit_words_to_lyrics(
        song_id, result, content=lrc, source=attempt["source"]
    )
    if fitted is None:
        return None

    with get_db_session() as session:
        song = _fetch_song_for_write(session, song_id, run_token)
        if not song:
            return None
        if attempt["source_type"] == "plain":
            song.plain_lyrics = attempt["content"]
        song.synced_lyrics, payload = _with_long_lines_split(
            lrc,
            _build_word_sync_payload(
                fitted,
                source_type="synced",
                source=attempt["source"],
                attempt_index=attempt_index,
                retimed_from=attempt["source_type"],
                retimed_by=asr_source,
                retime_match_ratio=match_ratio,
            ),
        )
        song.word_synced_lyrics = json.dumps(payload)
        mark_lyrics_from_source(song, attempt["source"])
        session.commit()

    return {
        "attempt": attempt,
        "match_ratio": match_ratio,
        "result": fitted,
        "asr_source": asr_source,
    }


def _is_transcript_attempt(attempt: Mapping[str, Any]) -> bool:
    """The attempt is the song's own AI transcript, stored as an option."""
    return str(attempt.get("source", "")).startswith("transcript:")


def _complete_retimed(
    song_id: str,
    retimed: dict[str, Any],
    *,
    reason: str,
    task_started_at: float,
    queue_wait_ms: float | None,
) -> dict[str, Any]:
    attempt = retimed["attempt"]
    log_lyrics_event(
        song_id,
        "lyrics_task_completed",
        status="retimed",
        reason=reason,
        source=attempt["source"],
        source_type=attempt["source_type"],
        retimed_by=retimed["asr_source"],
        match_ratio=retimed["match_ratio"],
        mean_score=retimed["result"]["mean_score"],
        total_elapsed_ms=round((perf_counter() - task_started_at) * 1000, 1),
        queue_wait_ms=queue_wait_ms,
    )
    _complete_lyrics_alignment_job(
        song_id,
        status=JobStatus.COMPLETED,
        message=f"Lyrics timed from the vocals ({retimed['result']['word_count']} words)",
    )
    completed = {
        "status": "retimed",
        "song_id": song_id,
        "source": attempt["source"],
        "reason": reason,
        "retimed_by": retimed["asr_source"],
    }
    if attempt.get("option_id") is not None:
        completed["option_id"] = attempt["option_id"]
    return completed


def _run_asr_fallback(
    song_id: str,
    vocals_path: Path,
    language: str,
    fallback_reason: str,
    rejected_keys: Collection[str] = (),
    run_token: tuple | None = None,
    find_real_lyrics: Callable[[Mapping[str, Any]], dict | None] | None = None,
) -> dict | None:
    """Store an ASR transcript as the lyrics.

    Only for songs with no lyrics, or only lyrics someone reported as wrong.
    `find_real_lyrics` gets the transcript first; when it returns a result, it
    stored lyrics itself and the transcript isn't.
    """
    from app.services.lyrics_transcription import transcribe_lyrics_from_vocals

    _update_lyrics_alignment_job(
        song_id,
        status=JobStatus.PROCESSING,
        progress=50,
        message="Transcribing vocals with ASR fallback",
    )
    log_lyrics_event(
        song_id,
        "lyrics_asr_fallback_requested",
        fallback_reason=fallback_reason,
        language=language,
    )

    transcription = transcribe_lyrics_from_vocals(
        vocals_path=vocals_path, language=language
    )
    if not transcription:
        log_lyrics_event(
            song_id, "lyrics_asr_fallback_unavailable", fallback_reason=fallback_reason
        )
        return None
    if find_real_lyrics is not None:
        found = find_real_lyrics(transcription)
        if found is not None:
            return found

    asr_provider = str(
        transcription.get("asr_provider")
        or transcription.get("alignment", {}).get("asr_provider")
        or "whisperx"
    )
    asr_model = str(
        transcription.get("asr_model")
        or transcription.get("alignment", {}).get("asr_model")
        or "unknown"
    )

    if not _persist_asr_fallback(
        song_id, transcription, fallback_reason, rejected_keys, run_token
    ):
        return {"status": "not_found", "song_id": song_id}

    log_lyrics_event(
        song_id,
        "lyrics_asr_fallback_persisted",
        fallback_reason=fallback_reason,
        asr_provider=asr_provider,
        asr_model=asr_model,
        line_count=transcription["alignment"]["line_count"],
        word_count=transcription["alignment"]["word_count"],
        mean_score=transcription["alignment"]["mean_score"],
    )
    _complete_lyrics_alignment_job(
        song_id,
        status=JobStatus.COMPLETED,
        message="Lyrics transcribed with ASR fallback",
    )
    return {
        "status": "ok",
        "song_id": song_id,
        "source": f"asr:{asr_provider}",
        "fallback_reason": fallback_reason,
        "asr_provider": asr_provider,
        "asr_model": asr_model,
    }


def _try_web_lyrics(
    song: SongData,
    transcription: Mapping[str, Any],
    *,
    vocals_path: Path,
    requested_language: str | None,
    stored_language: str | None,
    rejected_keys: Collection[str],
    line_fixes: list,
    run_token: tuple | None,
    task_started_at: float,
    queue_wait_ms: float | None,
) -> dict[str, Any] | None:
    """Look for the song's lyrics on the web and store them, timed.

    The last try before its lyrics are an AI transcript. Only text that matches
    the transcript becomes an option: a plain option can go on screen before
    it's timed, so an unchecked web page must never be one. A page that leaves
    out repeated parts gets them filled in and is a synced option. Returns the
    task's result, or None when nothing was found or it couldn't be timed
    (it's then still an option to switch to).
    """
    from app.db.database import get_db_session
    from app.repositories.song_repository import SongRepository
    from app.services import lyrics_option_service as options_service
    from app.services.lyrics_alignment import shared_alignment_inputs
    from app.services.lyrics_language import supports_word_alignment
    from app.services.lyrics_web_search import find_web_lyrics

    song_id = song["id"]
    _update_lyrics_alignment_job(
        song_id,
        status=JobStatus.PROCESSING,
        progress=60,
        message="Looking for the lyrics on the web",
    )
    with get_db_session() as session:
        db_song = SongRepository(session).fetch(song_id)
        if db_song is None:
            return None
        query = options_service.song_search(db_song)
        rejected_keys = {
            *rejected_keys,
            *options_service.rejected_page_keys(session, song_id),
        }
    asr_words = transcription["alignment"]["words"]
    found = find_web_lyrics(query, asr_words, rejected_keys, to_fill=True)
    if not found:
        return None

    # With no lyrics the language was a guess from the singing; now there's text.
    language = _resolve_song_language(
        song_id,
        requested=requested_language,
        stored=stored_language,
        lyrics=found[0].content,
        vocals_path=vocals_path,
    )
    with shared_alignment_inputs():
        found = _fill_web_pages(song_id, found, asr_words, vocals_path, language)
    if not found:
        return None

    with get_db_session() as session:
        db_song = _fetch_song_for_write(session, song_id, run_token)
        if not db_song:
            return None
        options = options_service.merge_found(session, db_song, found)
        session.commit()
        texts = {item.content for item in found}
        attempts = options_service.attempts_from_options(
            [o for o in options if o.source == "web" and o.content in texts]
        )
    attempts = apply_fixes_to_attempts(attempts, line_fixes, rejected_keys)
    if not attempts:
        return None

    if not supports_word_alignment(language):
        return None
    retimed = None
    # Filled-in pages already have every line's time; plain ones still need theirs.
    for attempt in attempts:
        if attempt["source_type"] == "synced":
            retimed = _store_retimed_lrc(
                song_id,
                attempt,
                attempt["content"],
                vocals_path=vocals_path,
                language=language,
                run_token=run_token,
                asr_source=f"asr:{transcription.get('asr_provider') or 'whisperx'}",
                match_ratio=1.0,
            )
            if retimed:
                break
    plain = [a for a in attempts if a["source_type"] == "plain"]
    if not retimed and plain:
        retimed = _retime_from_asr(
            song_id,
            plain,
            vocals_path=vocals_path,
            language=language,
            reason="web_search",
            run_token=run_token,
            transcription=transcription,
        )
    if not retimed:
        return None
    return _complete_retimed(
        song_id,
        retimed,
        reason="web_search",
        task_started_at=task_started_at,
        queue_wait_ms=queue_wait_ms,
    )


def _fill_web_pages(
    song_id: str,
    found: Sequence["FoundOption"],
    asr_words: list[dict[str, Any]],
    vocals_path: Path,
    language: str,
) -> list["FoundOption"]:
    """The pages that cover the song, with the repeats they leave out filled in.

    A filled-in page has to cover the song with its own lines, not guesses. One
    that covers it as it is stays as it is, unless filling it in also adds more
    lines than it loses. Filling is English only.
    """
    from app.services.lyrics_alignment import hear_letters
    from app.services.lyrics_fill import fill_lyrics
    from app.services.lyrics_options import FoundOption
    from app.services.lyrics_retiming import lyrics_words_key
    from app.services.lyrics_web_search import MIN_COVERED_SHARE, covers_the_song
    from app.services.singing_map import measure_singing_map

    whole = [covers_the_song(page.content, asr_words) for page in found]
    unfilled = [page for page, covers in zip(found, whole) if covers]
    if language != "en":
        return unfilled
    try:
        letters = hear_letters(vocals_path)
        singing = measure_singing_map(vocals_path.parent)
        pages: list[FoundOption] = []
        for page, covers in zip(found, whole):
            filled = fill_lyrics(page.content, asr_words, letters, singing)
            use = (
                filled is not None
                and filled.covered_share >= MIN_COVERED_SHARE
                and (not covers or filled.count("repeat") > len(filled.lost))
            )
            log_lyrics_event(
                song_id,
                "lyrics_web_page_filled",
                site=page.provider,
                covers_the_song=covers,
                used=use,
                covered_share=filled.covered_share if filled else None,
                repeats=filled.count("repeat") if filled else 0,
                guesses=filled.count("guess") if filled else 0,
                lost=len(filled.lost) if filled else 0,
            )
            if filled is not None and use:
                pages.append(
                    FoundOption(
                        "web",
                        "synced",
                        filled.lrc,
                        provider=page.provider,
                        filled={
                            "guesses": filled.guesses,
                            "page_key": lyrics_words_key(page.content, "plain"),
                        },
                    )
                )
            elif covers:
                pages.append(page)
        return pages
    except Exception as exc:
        # A full GPU isn't this song's fault: the task waits and tries again.
        if is_cuda_out_of_memory(exc):
            raise
        logger.warning(
            "Couldn't fill in web lyrics for song %s", song_id, exc_info=True
        )
        return unfilled


def _load_song_lyrics_state(song_id: str) -> dict[str, Any] | None:
    """The song's lyrics, and what people said about them, for building candidates.

    `hand_picked_at`: when a person saved the stored lyrics; while set, only
    they are used.
    `rejected_keys`: words keys of lyrics reported as having the wrong words.
    `pending_reports`: (id, kind, report_count) of open reports the app hasn't
    acted on yet; this run acts on them and records what it did.
    `line_fixes`: lines people fixed, oldest first; every candidate gets them.
    """
    from app.db.database import get_db_session
    from app.db.models import LyricsReport
    from app.repositories.lyrics_line_fix_repository import LyricsLineFixRepository
    from app.repositories.lyrics_report_repository import LyricsReportRepository
    from app.repositories.song_repository import SongRepository
    from app.services.lyrics_line_fixes import snapshot_fix

    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        if not song:
            return None
        song_data: SongData = {
            "id": song.id,
            "title": song.title,
            "artist": song.artist,
            "album": song.album,
            "plain_lyrics": song.plain_lyrics,
            "synced_lyrics": song.synced_lyrics,
            "word_synced_lyrics": song.word_synced_lyrics,
        }
        return {
            "song": song_data,
            "language": song.language,
            "hand_picked_at": song.lyrics_hand_picked_at,
            "rejected_keys": LyricsReportRepository(session).rejected_keys(song_id),
            "run_token": _lyrics_run_token(session, song),
            "line_fixes": [
                snapshot_fix(fix, fix.id)
                for fix in LyricsLineFixRepository(session).for_song(song_id)
            ],
            "pending_reports": [
                (row.id, row.kind, row.report_count)
                for row in session.query(
                    LyricsReport.id, LyricsReport.kind, LyricsReport.report_count
                )
                .filter(
                    LyricsReport.song_id == song_id,
                    LyricsReport.resolved_at.is_(None),
                    LyricsReport.outcome.is_(None),
                )
                .order_by(LyricsReport.id)
                .all()
            ],
        }


@task_queue.task(name="refresh_song_lyrics_options")
def refresh_song_lyrics_options(song_id: str) -> dict:
    """Search the title-search sources again under the song's new title or artist.

    Their old results are dropped unless one is on screen. A song that isn't
    hand-picked and has vocals is timed again, picking from the new options.
    """
    from app.db.database import get_db_session
    from app.repositories.song_repository import SongRepository
    from app.services import lyrics_option_service as options_service
    from app.services.file_service import FileService
    from app.services.lyrics_options import TITLE_SEARCH_SOURCES

    from .lyrics_dispatch import enqueue_song_alignment

    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        if song is None:
            return {"status": "not_found", "song_id": song_id}
        query = options_service.song_search(song)
    found = options_service.search_options(query, TITLE_SEARCH_SOURCES)
    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        if song is None:
            return {"status": "not_found", "song_id": song_id}
        options = options_service.merge_found(
            session, song, found, prune_sources=TITLE_SEARCH_SOURCES
        )
        session.commit()
        hand_picked = song.lyrics_hand_picked_at is not None
        realign = (
            not hand_picked and FileService().get_vocals_path(song_id, ".mp3").exists()
        )
        if realign:
            enqueue_song_alignment(song, include_remote=True)
    return {
        "status": "refreshed",
        "song_id": song_id,
        "options": len(options),
        "realigned": realign,
    }


@task_queue.task(name="prefetch_song_lyrics")
def prefetch_song_lyrics(
    song_id: str,
    include_remote: bool = True,
    source: Optional[str] = None,
) -> dict:
    """Fetch and persist top plain/synced lyrics candidate before alignment starts."""
    logger.info("[PIPELINE] prefetch_song_lyrics starting for song %s", song_id)

    if source not in {None, "plain", "synced"}:
        logger.warning(
            "prefetch_song_lyrics: invalid source %s for song %s", source, song_id
        )
        return {"status": "invalid_source", "song_id": song_id, "source": source}

    started_at = perf_counter()
    log_lyrics_event(
        song_id,
        "lyrics_prefetch_started",
        include_remote=include_remote,
        requested_source=source,
    )

    state = _load_song_lyrics_state(song_id)
    if state is None:
        log_lyrics_event(song_id, "lyrics_prefetch_song_missing")
        return {"status": "not_found", "song_id": song_id}
    # Lyrics a person saved are never replaced by a fetched copy.
    if state["hand_picked_at"] is not None:
        include_remote = False

    attempts = _build_alignment_attempts(
        state["song"],
        include_remote=include_remote,
        rejected_keys=state["rejected_keys"],
    )
    if source in {"plain", "synced"}:
        attempts = [attempt for attempt in attempts if attempt["source_type"] == source]
    attempts = apply_fixes_to_attempts(
        attempts, state.get("line_fixes", []), state["rejected_keys"]
    )

    initial_lyrics_attempt = select_initial_lyrics(attempts)
    if not initial_lyrics_attempt:
        log_lyrics_event(
            song_id,
            "lyrics_prefetch_finished",
            status="no_candidate",
            attempt_count=len(attempts),
            elapsed_ms=round((perf_counter() - started_at) * 1000, 1),
            include_remote=include_remote,
            requested_source=source,
        )
        return {
            "status": "no_candidate",
            "song_id": song_id,
            "attempt_count": len(attempts),
        }

    persisted_plain_lyrics, persisted_synced_lyrics = _persist_initial_lyrics_candidate(
        song_id, initial_lyrics_attempt, state["run_token"]
    )

    status = (
        "persisted"
        if (persisted_plain_lyrics or persisted_synced_lyrics)
        else "no_change"
    )
    log_lyrics_event(
        song_id,
        "lyrics_prefetch_finished",
        status=status,
        attempt_count=len(attempts),
        source=initial_lyrics_attempt["source"],
        source_type=initial_lyrics_attempt["source_type"],
        persisted_plain_lyrics=persisted_plain_lyrics,
        persisted_synced_lyrics=persisted_synced_lyrics,
        elapsed_ms=round((perf_counter() - started_at) * 1000, 1),
        include_remote=include_remote,
        requested_source=source,
    )
    return {
        "status": status,
        "song_id": song_id,
        "attempt_count": len(attempts),
        "source": initial_lyrics_attempt["source"],
        "source_type": initial_lyrics_attempt["source_type"],
        "persisted_plain_lyrics": persisted_plain_lyrics,
        "persisted_synced_lyrics": persisted_synced_lyrics,
    }


def _retry_when_gpu_frees_up(task, song_id: str, exc: BaseException) -> dict:
    """The GPU was full: park the job and retry later, or give up after the last wait.

    Raises Retry while retries remain. The song keeps whatever lyrics
    it already has either way.
    """
    retries = task.request.retries
    free_cached_gpu_memory()
    if retries >= task.max_retries:
        logger.error(
            "align_song_lyrics: GPU still full for song %s after %s attempts",
            song_id,
            retries + 1,
        )
        log_lyrics_event(song_id, "lyrics_gpu_full", attempt=retries + 1, gave_up=True)
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.FAILED,
            message="Lyrics timing failed: the GPU stayed full",
            error=str(exc),
        )
        return {"status": "gpu_full", "song_id": song_id}

    delay = TRANSIENT_RETRY_DELAYS[min(retries, len(TRANSIENT_RETRY_DELAYS) - 1)]
    logger.warning(
        "align_song_lyrics: GPU full for song %s, retry %s/%s in %ss: %s",
        song_id,
        retries + 1,
        task.max_retries,
        delay,
        exc,
    )
    log_lyrics_event(
        song_id, "lyrics_gpu_full", attempt=retries + 1, retry_in_seconds=delay
    )
    _update_lyrics_alignment_job(
        song_id,
        status=JobStatus.PENDING,
        progress=0,
        message=f"The server is busy — trying again in {max(1, delay // 60)} min",
    )
    task.retry(countdown=delay, exc=exc)


@task_queue.task(
    bind=True, name="align_song_lyrics", max_retries=len(TRANSIENT_RETRY_DELAYS)
)
def align_song_lyrics(
    self,
    song_id: str,
    include_remote: bool = True,
    source: Optional[str] = None,
    language: Optional[str] = None,
    keep_working: bool = False,
) -> dict:
    """Run WhisperX forced alignment against vocals.mp3 and store word-level timings.

    With `keep_working` (library runs), a song whose lyrics already work keeps
    them: the other options are found and timed, ready to switch to.
    `language` overrides the song's stored language for this run. If a person
    saves or reports the lyrics while it runs, it stops at its next step or
    write (or notices once it's done) and queues a fresh run with the new
    state. A run down to its slow last resort makes way for a song waiting for
    lyrics, and starts again on the low-priority queue.
    """
    from app.services.lyrics_offset import SweepInterrupted

    from .lyrics_dispatch import alignment_is_still_wanted

    if not alignment_is_still_wanted(song_id, self.request.id):
        # Taken off the queue (a paused or stopped library run), or replaced
        # by a newer run for the song, just as it started.
        logger.info(
            "align_song_lyrics: skipping %s, task %s is no longer wanted",
            song_id,
            self.request.id,
        )
        log_lyrics_event(song_id, "lyrics_task_skipped", task_id=self.request.id)
        return {"status": "skipped", "song_id": song_id}

    run: dict[str, Any] = {}
    try:
        with track_gpu_memory("lyrics", song_id):
            result = _align_song_lyrics(
                song_id,
                include_remote=include_remote,
                source=source,
                language=language,
                run=run,
                keep_working=keep_working,
            )
    except LyricsChangedDuringRun:
        log_lyrics_event(song_id, "lyrics_changed_during_run", stopped=True)
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.COMPLETED,
            message="Lyrics changed while aligning; starting again",
        )
        result = {"status": "superseded", "song_id": song_id}
    except SweepInterrupted:
        log_lyrics_event(song_id, "lyrics_run_made_way")
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.COMPLETED,
            message="Letting a waiting song go first; starting again after it",
        )
        _queue_run_again(
            song_id,
            include_remote=include_remote,
            source=source,
            language=language,
            background=True,
        )
        return {"status": "made_way", "song_id": song_id}
    except Exception as exc:
        if is_cuda_out_of_memory(exc):
            return _retry_when_gpu_frees_up(self, song_id, exc)
        # Without this the job would read "aligning" until the next worker
        # start cleared it, and nothing else would be wrong with the worker.
        log_lyrics_event(song_id, "lyrics_task_crashed", error=repr(exc))
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.FAILED,
            message="Lyrics timing failed",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
    else:
        _sync_options_after_run(song_id, result)
        _record_report_outcomes(song_id, result, run.get("pending_reports", []))
        if "token" not in run or not _lyrics_changed_since(song_id, run["token"]):
            _save_word_timing_version(song_id, result)
            # The vocal range reads the lyrics' line times, so it waits for them.
            queue_vocal_range_if_ready(song_id)
            _queue_lyrics_checks(song_id, result)
            return result
        log_lyrics_event(
            song_id,
            "lyrics_changed_during_run",
            stopped=False,
            status=result.get("status"),
        )

    _queue_fresh_run(
        song_id, include_remote=include_remote, source=source, language=language
    )
    return result


# Outcomes where the run never timed the song's lyrics on screen.
_NOT_LOOKED_AT = {
    "no_audio",
    "not_found",
    "invalid_source",
    "options_only",
    "transcription_failed",
}


def _save_word_timing_version(song_id: str, result: Mapping[str, Any]) -> None:
    """Record that this version of alignment reached an answer for the song.

    Any answer counts, "no lyrics found" included, so a song isn't aligned
    again each time it's queued to sing (app.jobs.song_updates). A run with
    nothing to show because its alignment attempts raised isn't an answer.
    """
    status = result.get("status")
    if status in _NOT_LOOKED_AT or (status == "no_result" and result.get("errors")):
        return
    from app.db.database import get_db_session
    from app.repositories.song_repository import SongRepository
    from app.services.processing_versions import WORD_TIMING_VERSION

    with get_db_session() as session:
        SongRepository(session).update(song_id, word_timing_version=WORD_TIMING_VERSION)


def _record_report_outcomes(
    song_id: str, result: Mapping[str, Any], pending_reports: list[tuple]
) -> None:
    """Write what this run did to each report it acted on.

    The lyrics on screen now, against the ones reported: other words were
    "replaced" (or "transcribed" by ASR), the same words newly timed were
    "retimed", and anything else left them "unchanged". A report made again
    during the run is left for the run that report started.
    """
    if not pending_reports:
        return
    from app.db.database import get_db_session
    from app.db.models import LyricsReport
    from app.repositories.song_repository import SongRepository
    from app.services.lyrics_retiming import shown_lyrics_key

    status = result.get("status")
    timed = status in {"ok", "offset_corrected", "retimed"}
    transcribed = status == "ok" and str(result.get("source") or "").startswith("asr:")
    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        if song is None:
            return
        shown_key = shown_lyrics_key(song.synced_lyrics, song.plain_lyrics)
        for report_id, kind, report_count in pending_reports:
            report = session.get(LyricsReport, report_id)
            if (
                report is None
                or report.report_count != report_count
                or report.outcome is not None
            ):
                continue
            if transcribed:
                report.outcome = "transcribed"
            elif shown_key != report.words_key:
                report.outcome = "replaced"
            elif timed:
                report.outcome = "retimed"
            else:
                report.outcome = "unchanged"
            log_lyrics_event(
                song_id,
                "lyrics_report_outcome",
                report_id=report_id,
                kind=kind,
                outcome=report.outcome,
            )
        session.commit()


def _lyrics_changed_since(song_id: str, run_token: tuple) -> bool:
    from app.db.database import get_db_session
    from app.repositories.song_repository import SongRepository

    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        return song is not None and _lyrics_run_token(session, song) != run_token


def _stop_if_lyrics_changed(song_id: str, run_token: tuple) -> None:
    """Called between slow steps, so a run nobody wants any more ends early."""
    if _lyrics_changed_since(song_id, run_token):
        raise LyricsChangedDuringRun(song_id)


def _queue_run_again(
    song_id: str,
    *,
    include_remote: bool,
    source: Optional[str],
    language: Optional[str],
    background: bool = False,
) -> None:
    from app.db.database import get_db_session
    from app.repositories.song_repository import SongRepository

    from .lyrics_dispatch import enqueue_song_alignment

    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        if song is not None:
            enqueue_song_alignment(
                song,
                include_remote=include_remote,
                source=source,
                language=language,
                background=background,
            )


def _picked_lyrics_are_timed(song_id: str) -> bool:
    """Whether a person picked the lyrics on screen and their timing fits."""
    from app.db.database import get_db_session
    from app.repositories.song_repository import SongRepository
    from app.services.lyrics_repair import lyrics_work

    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        return (
            song is not None
            and song.lyrics_hand_picked_at is not None
            and lyrics_work(session, song)
        )


def _queue_fresh_run(
    song_id: str,
    *,
    include_remote: bool,
    source: Optional[str],
    language: Optional[str],
) -> None:
    """Start over with the lyrics as they are now, unless someone switched to
    an option that came with its timing: there's nothing left to do for those."""
    if _picked_lyrics_are_timed(song_id):
        log_lyrics_event(song_id, "lyrics_fresh_run_not_needed")
        _save_word_timing_version(song_id, {"status": "ok"})
        queue_vocal_range_if_ready(song_id)
        return
    _queue_run_again(
        song_id, include_remote=include_remote, source=source, language=language
    )


def _align_one_attempt(
    song_id: str,
    attempt: dict[str, Any],
    *,
    index: int,
    total: int,
    vocals_path: Path,
    language: str,
) -> Mapping[str, Any] | str | None:
    """Line one synced candidate up with the vocals.

    Returns the alignment, None when it gave no words, or "error" when it
    raised (a full GPU is raised on, for the task to wait and retry).
    """
    source_type = attempt["source_type"]
    source_label = attempt["source"]
    attempt_started_at = perf_counter()
    logger.info(
        "align_song_lyrics: attempt %d/%d for song %s (source=%s)",
        index,
        total,
        song_id,
        source_label,
    )
    log_lyrics_event(
        song_id,
        "lyrics_attempt_started",
        attempt_index=index,
        attempt_total=total,
        source=source_label,
        source_type=source_type,
        content_length=len(attempt["content"]),
    )
    try:
        result = run_alignment_attempt(
            attempt=attempt, vocals_path=vocals_path, language=language
        )
    except Exception as exc:
        if is_cuda_out_of_memory(exc):
            raise
        log_lyrics_event(
            song_id,
            "lyrics_attempt_failed",
            attempt_index=index,
            source=source_label,
            source_type=source_type,
            elapsed_ms=round((perf_counter() - attempt_started_at) * 1000, 1),
        )
        logger.warning(
            "align_song_lyrics: attempt failed for song %s (source=%s)",
            song_id,
            source_label,
            exc_info=True,
        )
        return "error"

    if not result:
        log_lyrics_event(
            song_id,
            "lyrics_attempt_empty",
            attempt_index=index,
            source=source_label,
            source_type=source_type,
            elapsed_ms=round((perf_counter() - attempt_started_at) * 1000, 1),
        )
        logger.info(
            "align_song_lyrics: no words returned for song %s (source=%s)",
            song_id,
            source_label,
        )
        if attempt.get("option_id") is not None:
            _record_attempt_timing(song_id, attempt, None)
        return None

    log_lyrics_event(
        song_id,
        "lyrics_attempt_finished",
        attempt_index=index,
        source=source_label,
        source_type=source_type,
        elapsed_ms=round((perf_counter() - attempt_started_at) * 1000, 1),
        word_count=result["word_count"],
        line_count=result["line_count"],
        mean_score=result["mean_score"],
        confidence=attempt.get("confidence"),
    )
    return result


def _record_attempt_timing(
    song_id: str, attempt: dict[str, Any], result: Mapping[str, Any] | None
) -> None:
    """Keep an option's alignment on it, so switching to it later is instant."""
    option_id = attempt.get("option_id")
    if option_id is None:
        return
    from app.db.database import get_db_session
    from app.services.lyrics_option_service import record_found_timing

    try:
        with get_db_session() as session:
            record_found_timing(
                session,
                song_id,
                option_id,
                lrc=attempt["content"],
                alignment=dict(result) if result else None,
            )
            session.commit()
    except Exception:
        logger.warning(
            "Couldn't store the timing of lyrics option %s for song %s",
            option_id,
            song_id,
            exc_info=True,
        )


def _timed_rank(attempt: Mapping[str, Any], result: Mapping[str, Any]) -> float:
    """How an option that lined up ranks: its score, weighed with what was known before."""
    from app.services.lyrics_confidence import timed_confidence

    return timed_confidence(
        prior=float(
            attempt.get("found_confidence") or attempt.get("confidence") or 0.5
        ),
        score=float(result["mean_score"]),
        matched_video=bool(attempt.get("matched_video")),
    ).value


def _lyrics_work(song_id: str) -> bool:
    from app.db.database import get_db_session
    from app.repositories.song_repository import SongRepository
    from app.services.lyrics_repair import lyrics_work

    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        return song is not None and lyrics_work(session, song)


def _time_other_options(
    song_id: str, attempts: list[dict], *, vocals_path: Path, language: str
) -> dict[str, Any]:
    """Time the options not on screen, so they can be switched to. The lyrics
    on screen and their timing aren't touched."""
    from app.db.database import get_db_session
    from app.repositories.song_repository import SongRepository
    from app.services.lyrics_alignment import shared_alignment_inputs

    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        shown_id = song.lyrics_option_id if song is not None else None
    others = [
        attempt
        for attempt in attempts
        if attempt["source_type"] == "synced" and attempt.get("option_id") != shown_id
    ][:MAX_TIMED_OPTIONS]
    with shared_alignment_inputs():
        for index, attempt in enumerate(others, 1):
            result = _align_one_attempt(
                song_id,
                attempt,
                index=index,
                total=len(others),
                vocals_path=vocals_path,
                language=language,
            )
            if result is not None and not isinstance(result, str):
                _record_attempt_timing(song_id, attempt, result)

    log_lyrics_event(
        song_id, "lyrics_task_completed", status="options_only", attempted=len(others)
    )
    _complete_lyrics_alignment_job(
        song_id,
        status=JobStatus.COMPLETED,
        message="Other lyrics found; the ones on screen already work",
    )
    return {"status": "options_only", "song_id": song_id}


def _store_known_shift(
    song_id: str,
    *,
    attempt: dict[str, Any],
    attempt_index: int,
    found_score: float,
    vocals_path: Path,
    language: str,
    run_token: tuple | None,
) -> dict[str, Any] | None:
    """Store the winner with the whole-song shift an earlier check found for it.

    Without this, running a shifted song again would put its lyrics back out
    of sync until the next check. The shift must still line up better than the
    lyrics as found (the audio may have been replaced since). Returns
    {"shift", "gain", "result"} when stored, else None.
    """
    from app.db.database import get_db_session
    from app.repositories.lyrics_option_repository import LyricsOptionRepository
    from app.services.lyrics_option_service import read_timing

    option_id = attempt.get("option_id")
    if option_id is None:
        return None
    with get_db_session() as session:
        option = LyricsOptionRepository(session).get(
            song_id, option_id, with_timing=True
        )
        timing = read_timing(option) if option is not None else {}
    if not timing.get("shifted") or not timing.get("shift"):
        return None

    shift = float(timing["shift"])
    result = store_offset_corrected_lrc(
        song_id,
        content=attempt["content"],
        shift=shift,
        vocals_path=vocals_path,
        language=language,
        source=attempt["source"],
        attempt_index=attempt_index,
        run_token=run_token,
        min_score=max(MIN_ALIGNMENT_SCORE, found_score + MIN_OFFSET_GAIN),
    )
    if result is None:
        return None
    return {
        "shift": shift,
        "gain": result["mean_score"] - found_score,
        "result": result,
    }


def _queue_lyrics_checks(song_id: str, result: Mapping[str, Any]) -> None:
    """Queue the checks of lyrics a search found, now they're stored.

    Lyrics stored with their own line times get the whole-song shift check,
    which queues the check against the singing once it's done. Shifted and
    re-timed ones only get the second. A transcript, whose words and times
    come from this recording, and hand-picked lyrics get neither.
    """
    status = result.get("status")
    if (
        status not in {"ok", "offset_corrected", "retimed"}
        or result.get("option_id") is None
        or _is_transcript_attempt(result)
    ):
        return
    from .lyrics_dispatch import queue_lyrics_heard_check, queue_lyrics_shift_check

    if status == "ok":
        queue_lyrics_shift_check(song_id)
    else:
        queue_lyrics_heard_check(song_id)


def _sync_options_after_run(song_id: str, result: Mapping[str, Any]) -> None:
    """Point the song at the option now on screen, keeping that option's timing.

    A run that stored an option says which; a shifted one keeps its shifted
    timing beside the timing as found. Lyrics stored any other way (re-timed
    from a transcript, the transcript itself, hand-picked lyrics re-timed)
    are matched to an option by their words, or become one.
    """
    if result.get("status") not in {"ok", "offset_corrected", "retimed"}:
        return
    from app.db.database import get_db_session
    from app.repositories.song_repository import SongRepository
    from app.services import lyrics_option_service as options_service

    try:
        with get_db_session() as session:
            song = SongRepository(session).fetch(song_id)
            if song is None:
                return
            option_id = result.get("option_id")
            if result.get("status") == "retimed":
                # Its words, timed from the recording: that timing becomes the option's.
                if option_id is not None:
                    song.lyrics_option_id = option_id
                options_service.capture_current_option(session, song)
            elif option_id is None:
                options_service.capture_current_option(session, song)
            else:
                song.lyrics_option_id = option_id
                payload = options_service._stored_alignment(song)
                lrc = cast(Optional[str], song.synced_lyrics)
                if result.get("offset") is not None and payload and lrc:
                    options_service.record_shifted_timing(
                        session,
                        song_id,
                        option_id,
                        shift=float(result["offset"]),
                        gain=float(result.get("gain") or 0.0),
                        lrc=lrc,
                        alignment=payload,
                    )
            session.commit()
    except Exception:
        logger.warning(
            "Couldn't record the lyrics option on screen for song %s",
            song_id,
            exc_info=True,
        )


def _align_song_lyrics(
    song_id: str,
    *,
    include_remote: bool,
    source: Optional[str],
    language: Optional[str],
    run: dict[str, Any],
    keep_working: bool = False,
) -> dict:
    logger.info("[PIPELINE] align_song_lyrics starting for song %s", song_id)
    from app.config import get_config
    from app.db.database import get_db_session

    task_started_at = perf_counter()
    lyrics_job = job_repository.get_by_id(_get_lyrics_job_id(song_id))
    queue_wait_ms = None
    if lyrics_job and lyrics_job.created_at:
        now = (
            datetime.now(lyrics_job.created_at.tzinfo)
            if lyrics_job.created_at.tzinfo
            else datetime.now()
        )
        queue_wait_ms = round((now - lyrics_job.created_at).total_seconds() * 1000, 1)
    log_lyrics_event(
        song_id,
        "lyrics_task_started",
        lyrics_job_id=_get_lyrics_job_id(song_id),
        queue_wait_ms=queue_wait_ms,
        task_started_at=datetime.now(),
    )

    config = get_config()
    vocals_path = Path(config.BASE_LIBRARY_DIR) / song_id / "vocals.mp3"

    _update_lyrics_alignment_job(
        song_id,
        status=JobStatus.PROCESSING,
        progress=10,
        message=(
            "Fetching lyrics candidates"
            if include_remote
            else "Loading stored lyrics candidates"
        ),
    )

    if source not in {None, "plain", "synced"}:
        logger.warning(
            "align_song_lyrics: invalid source %s for song %s", source, song_id
        )
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.FAILED,
            message="Lyrics alignment failed: invalid source",
            error=f"invalid source: {source}",
        )
        return {"status": "invalid_source", "song_id": song_id, "source": source}

    if not vocals_path.exists():
        logger.warning("align_song_lyrics: vocals.mp3 not found for song %s", song_id)
        log_lyrics_event(song_id, "lyrics_vocals_missing", vocals_path=vocals_path)
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.COMPLETED,
            message="Lyrics alignment skipped: vocals not ready",
        )
        return {"status": "no_audio", "song_id": song_id}

    state = _load_song_lyrics_state(song_id)
    if state is None:
        logger.warning("align_song_lyrics: song %s not found", song_id)
        log_lyrics_event(song_id, "lyrics_song_missing")
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.FAILED,
            message="Lyrics alignment failed: song not found",
            error="song not found",
        )
        return {"status": "not_found", "song_id": song_id}
    song_data: SongData = state["song"]
    stored_language = state["language"]
    rejected_keys = state["rejected_keys"]
    run_token = state["run_token"]
    run["token"] = run_token
    run["pending_reports"] = state["pending_reports"]
    # Lyrics a person saved are only timed, never replaced by a fetched copy.
    if state["hand_picked_at"] is not None:
        include_remote = False
    # Someone said the words are right but out of sync: keep them, re-time them.
    pending_kinds = {kind for _id, kind, _count in state["pending_reports"]}
    retime_only = pending_kinds == {"timing"}
    if retime_only:
        include_remote = False
    keep_shown = keep_working and include_remote and _lyrics_work(song_id)

    log_lyrics_event(
        song_id,
        "lyrics_source_snapshot",
        has_plain_lyrics=bool(song_data["plain_lyrics"]),
        plain_lyrics_length=len(song_data["plain_lyrics"] or ""),
        has_synced_lyrics=bool(song_data["synced_lyrics"]),
        synced_lyrics_length=len(song_data["synced_lyrics"] or ""),
        has_word_synced_lyrics=bool(song_data["word_synced_lyrics"]),
        artist=song_data["artist"],
        title=song_data["title"],
        include_remote=include_remote,
        requested_source=source,
        hand_picked=state["hand_picked_at"] is not None,
        rejected_count=len(rejected_keys),
    )

    attempts_started_at = perf_counter()
    attempts = _build_alignment_attempts(
        song_data, include_remote=include_remote, rejected_keys=rejected_keys
    )
    if source in {"plain", "synced"}:
        attempts = [attempt for attempt in attempts if attempt["source_type"] == source]
    attempts = _format_synced_attempts(attempts)
    # Lines people fixed go on every candidate, so whichever is stored keeps them.
    attempts = apply_fixes_to_attempts(
        attempts, state.get("line_fixes", []), rejected_keys
    )
    attempts_elapsed_ms = round((perf_counter() - attempts_started_at) * 1000, 1)
    requested_language = language
    # Every attempt is the same song's words, so the first one's text decides.
    language = _resolve_song_language(
        song_id,
        requested=language,
        stored=stored_language,
        lyrics=attempts[0]["content"] if attempts else None,
        vocals_path=vocals_path,
    )
    logger.info(
        "align_song_lyrics: built %d attempts for song %s in %.2fs",
        len(attempts),
        song_id,
        attempts_elapsed_ms / 1000,
    )
    log_lyrics_event(
        song_id,
        "lyrics_attempts_built",
        elapsed_ms=attempts_elapsed_ms,
        attempt_count=len(attempts),
        sources=[
            {
                "source": attempt["source"],
                "source_type": attempt["source_type"],
                "persist": attempt["persist"],
            }
            for attempt in attempts
        ],
        include_remote=include_remote,
        requested_source=source,
        language=language,
    )

    initial_lyrics_attempt = None if keep_shown else select_initial_lyrics(attempts)
    if initial_lyrics_attempt:
        immediate_persist_started_at = perf_counter()
        persisted_plain_lyrics, persisted_synced_lyrics = (
            _persist_initial_lyrics_candidate(
                song_id,
                initial_lyrics_attempt,
                run_token,
            )
        )
        if persisted_plain_lyrics or persisted_synced_lyrics:
            log_lyrics_event(
                song_id,
                "lyrics_initial_persisted",
                source=initial_lyrics_attempt["source"],
                source_type=initial_lyrics_attempt["source_type"],
                persist_elapsed_ms=round(
                    (perf_counter() - immediate_persist_started_at) * 1000, 1
                ),
                persisted_plain_lyrics=persisted_plain_lyrics,
                persisted_synced_lyrics=persisted_synced_lyrics,
                total_elapsed_ms=round((perf_counter() - task_started_at) * 1000, 1),
            )

    _update_lyrics_alignment_job(
        song_id,
        status=JobStatus.PROCESSING,
        progress=35,
        message=(
            "Lyrics fetched, aligning to vocals"
            if include_remote
            else "Stored lyrics loaded, aligning to vocals"
        ),
    )

    from app.services.lyrics_language import supports_word_alignment
    from app.services.lyrics_web_search import can_search_web

    web_search = (
        include_remote
        and source != "synced"
        and supports_word_alignment(language)
        and can_search_web(song_data["title"], song_data["artist"])
    )

    def try_web_lyrics(transcription: Mapping[str, Any]) -> dict[str, Any] | None:
        return _try_web_lyrics(
            song_data,
            transcription,
            vocals_path=vocals_path,
            requested_language=requested_language,
            stored_language=stored_language,
            rejected_keys=rejected_keys,
            line_fixes=state.get("line_fixes", []),
            run_token=run_token,
            task_started_at=task_started_at,
            queue_wait_ms=queue_wait_ms,
        )

    if not attempts:
        logger.debug("align_song_lyrics: no lyrics available for song %s", song_id)
        from app.services.lyrics_transcription import TranscriptionFailedError

        log_lyrics_event(song_id, "lyrics_no_candidates")
        try:
            asr_result = _run_asr_fallback(
                song_id,
                vocals_path,
                language,
                "no_candidates",
                rejected_keys,
                run_token,
                find_real_lyrics=try_web_lyrics if web_search else None,
            )
        except TranscriptionFailedError as exc:
            _complete_lyrics_alignment_job(
                song_id,
                status=JobStatus.FAILED,
                message="Transcribing the lyrics failed",
                error=str(exc),
            )
            return {"status": "transcription_failed", "song_id": song_id}
        if asr_result:
            return asr_result
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.COMPLETED,
            message="No lyrics found, and no words heard in the singing",
        )
        return {"status": "no_lyrics", "song_id": song_id}

    if not supports_word_alignment(language):
        # The lyrics fetched above still scroll line by line.
        log_lyrics_event(
            song_id,
            "lyrics_task_completed",
            status="no_alignment_model",
            language=language,
            total_elapsed_ms=round((perf_counter() - task_started_at) * 1000, 1),
            queue_wait_ms=queue_wait_ms,
        )
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.COMPLETED,
            message=f"Lyrics ready without word timing (no alignment model for '{language}')",
        )
        return {
            "status": "no_alignment_model",
            "song_id": song_id,
            "language": language,
        }

    if retime_only:
        retimed = _retime_from_asr(
            song_id,
            attempts,
            vocals_path=vocals_path,
            language=language,
            reason="timing_reported",
            run_token=run_token,
        )
        if retimed:
            return _complete_retimed(
                song_id,
                retimed,
                reason="timing_reported",
                task_started_at=task_started_at,
                queue_wait_ms=queue_wait_ms,
            )
        log_lyrics_event(
            song_id,
            "lyrics_task_completed",
            status="retime_failed",
            total_elapsed_ms=round((perf_counter() - task_started_at) * 1000, 1),
            queue_wait_ms=queue_wait_ms,
        )
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.COMPLETED,
            message="Couldn't re-time the lyrics to the singing",
        )
        return {"status": "retime_failed", "song_id": song_id}

    if keep_shown:
        return _time_other_options(
            song_id, attempts, vocals_path=vocals_path, language=language
        )

    # Plain lyrics have no timestamps for WhisperX to search around, so forcing
    # them onto the audio puts words in made-up places. They're timed from an
    # ASR transcript instead, and show untimed if that doesn't work.
    synced_attempts = [
        attempt for attempt in attempts if attempt["source_type"] == "synced"
    ]
    if not synced_attempts:
        log_lyrics_event(song_id, "lyrics_plain_only", attempt_count=len(attempts))
        retimed = _retime_from_asr(
            song_id,
            attempts,
            vocals_path=vocals_path,
            language=language,
            reason="plain_only",
            run_token=run_token,
        )
        if retimed:
            return _complete_retimed(
                song_id,
                retimed,
                reason="plain_only",
                task_started_at=task_started_at,
                queue_wait_ms=queue_wait_ms,
            )
        log_lyrics_event(
            song_id,
            "lyrics_task_completed",
            status="plain_only",
            total_elapsed_ms=round((perf_counter() - task_started_at) * 1000, 1),
            queue_wait_ms=queue_wait_ms,
        )
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.COMPLETED,
            message="Plain lyrics ready without word timing",
        )
        return {"status": "plain_only", "song_id": song_id}

    # The song's own AI transcript is synced, so it would win here over real
    # lyrics a source found as plain text, which never reach the loop below.
    # Those are timed from the recording first; the transcript stays only if
    # none of them fits the singing.
    if all(_is_transcript_attempt(attempt) for attempt in synced_attempts):
        found_plain = [
            attempt
            for attempt in attempts
            if attempt["source_type"] == "plain" and not _is_transcript_attempt(attempt)
        ]
        if found_plain:
            log_lyrics_event(
                song_id, "lyrics_plain_over_transcript", attempt_count=len(found_plain)
            )
            retimed = _retime_from_asr(
                song_id,
                found_plain,
                vocals_path=vocals_path,
                language=language,
                reason="plain_over_transcript",
                run_token=run_token,
            )
            if retimed:
                return _complete_retimed(
                    song_id,
                    retimed,
                    reason="plain_over_transcript",
                    task_started_at=task_started_at,
                    queue_wait_ms=queue_wait_ms,
                )
        # Web lyrics found before were just tried; searching would find them again.
        if web_search and not any(a["source"].startswith("web:") for a in found_plain):
            from app.services.lyrics_transcription import (
                TranscriptionFailedError,
                transcribe_lyrics_from_vocals,
            )

            try:
                transcription = transcribe_lyrics_from_vocals(
                    vocals_path=vocals_path, language=language
                )
            except TranscriptionFailedError:
                # Logged where it broke. The lyrics the song has are still timed.
                transcription = None
            web_result = try_web_lyrics(transcription) if transcription else None
            if web_result:
                return web_result

    best_result = None
    best_attempt = None
    best_attempt_index = 0
    align_error_count = 0
    # (index, attempt, result) of every option that lined up.
    timed: list[tuple[int, dict[str, Any], Mapping[str, Any]]] = []
    timed_attempts = synced_attempts[:MAX_TIMED_OPTIONS]

    from app.services.lyrics_alignment import shared_alignment_inputs

    with shared_alignment_inputs():
        for idx, attempt in enumerate(timed_attempts):
            _stop_if_lyrics_changed(song_id, run_token)
            result = _align_one_attempt(
                song_id,
                attempt,
                index=idx + 1,
                total=len(timed_attempts),
                vocals_path=vocals_path,
                language=language,
            )
            if result is None:
                continue
            if isinstance(result, str):
                align_error_count += 1
                continue
            timed.append((idx + 1, attempt, result))
            _record_attempt_timing(song_id, attempt, result)
            if not best_result or result["mean_score"] > best_result["mean_score"]:
                best_result = result
                best_attempt = attempt
                best_attempt_index = idx + 1

        # The most confident option that passes goes on screen, not the
        # first: every option's alignment score and what was known before
        # (source, length, matched to the video) are weighed together.
        passing = [
            entry for entry in timed if entry[2]["mean_score"] >= MIN_ALIGNMENT_SCORE
        ]
        # Web lyrics were checked against a transcript when they were found, so
        # the song's own transcript doesn't win them back with its better score.
        if any(entry[1]["source"].startswith("web:") for entry in passing):
            passing = [e for e in passing if not _is_transcript_attempt(e[1])]
        passing.sort(key=lambda entry: _timed_rank(entry[1], entry[2]), reverse=True)

        # A whole-song shift found before is kept. Looking for a new one takes
        # about 25 alignments, so that waits until these lyrics are stored
        # (_queue_lyrics_checks).
        if passing:
            idx, attempt, result = passing[0]
            shifted = _store_known_shift(
                song_id,
                attempt=attempt,
                attempt_index=idx,
                found_score=float(result["mean_score"]),
                vocals_path=vocals_path,
                language=language,
                run_token=run_token,
            )
            if shifted:
                log_lyrics_event(
                    song_id,
                    "lyrics_task_completed",
                    status="offset_corrected",
                    source=attempt["source"],
                    source_type=attempt["source_type"],
                    offset=shifted["shift"],
                    baseline_score=result["mean_score"],
                    best_score=shifted["result"]["mean_score"],
                    attempted=len(timed_attempts),
                    errors=align_error_count,
                    total_elapsed_ms=round(
                        (perf_counter() - task_started_at) * 1000, 1
                    ),
                    queue_wait_ms=queue_wait_ms,
                )
                _complete_lyrics_alignment_job(
                    song_id,
                    status=JobStatus.COMPLETED,
                    message=(
                        f"Lyrics ready, shifted {shifted['shift']:+.1f}s to match the vocals"
                        f" ({shifted['result']['word_count']} words)"
                    ),
                )
                return {
                    "status": "offset_corrected",
                    "song_id": song_id,
                    "offset": shifted["shift"],
                    "gain": shifted["gain"],
                    "source": attempt["source"],
                    "option_id": attempt.get("option_id"),
                    "attempted": len(timed_attempts),
                    "errors": align_error_count,
                }

    for idx, attempt, result in passing:
        source_type = attempt["source_type"]
        source_label = attempt["source"]
        fitted = _fit_words_to_lyrics(
            song_id, result, content=attempt["content"], source=source_label
        )
        if fitted is None:
            continue

        persist_started_at = perf_counter()
        with get_db_session() as session:
            song = _fetch_song_for_write(session, song_id, run_token)
            if not song:
                return {"status": "not_found", "song_id": song_id}

            # The words index into this candidate's text, so its text is
            # stored with them, replacing whatever was there before.
            stored_lyrics, payload = _with_long_lines_split(
                attempt["content"],
                _build_word_sync_payload(
                    fitted,
                    source_type=source_type,
                    source=source_label,
                    attempt_index=idx,
                ),
            )
            should_persist_synced_lyrics = song.synced_lyrics != stored_lyrics
            song.synced_lyrics = stored_lyrics
            song.word_synced_lyrics = json.dumps(payload)
            mark_lyrics_from_source(song, source_label)
            if attempt.get("option_id") is not None:
                song.lyrics_option_id = attempt["option_id"]

            session.commit()

        persist_elapsed_ms = round((perf_counter() - persist_started_at) * 1000, 1)
        log_lyrics_event(
            song_id,
            "lyrics_persisted",
            attempt_index=idx,
            source=source_label,
            source_type=source_type,
            persist_elapsed_ms=persist_elapsed_ms,
            total_elapsed_ms=round((perf_counter() - task_started_at) * 1000, 1),
            word_count=result["word_count"],
            line_count=result["line_count"],
            mean_score=result["mean_score"],
            persisted_synced_lyrics=should_persist_synced_lyrics,
            attempted=len(timed_attempts),
        )

        logger.info(
            "align_song_lyrics: stored %d words (mean_score=%.3f, source=%s) for song %s",
            result["word_count"],
            result["mean_score"],
            source_label,
            song_id,
        )
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.COMPLETED,
            message=(
                "Lyrics ready"
                f" ({result['word_count']} words, {perf_counter() - task_started_at:.1f}s)"
            ),
        )
        log_lyrics_event(
            song_id,
            "lyrics_task_completed",
            status="ok",
            source=source_label,
            source_type=source_type,
            total_elapsed_ms=round((perf_counter() - task_started_at) * 1000, 1),
            queue_wait_ms=queue_wait_ms,
        )
        stored_result: dict[str, Any] = {
            "status": "ok",
            "song_id": song_id,
            "source": source_label,
        }
        if attempt.get("option_id") is not None:
            stored_result["option_id"] = attempt["option_id"]
        return stored_result

    if best_result and best_attempt:
        logger.info(
            "align_song_lyrics: low confidence best=%.3f (source=%s) for song %s",
            best_result["mean_score"],
            best_attempt["source"],
            song_id,
        )

        correction = _apply_offset_correction(
            song_id,
            attempt=best_attempt,
            attempt_index=best_attempt_index,
            vocals_path=vocals_path,
            language=language,
            run_token=run_token,
        )
        if correction:
            sweep = correction["sweep"]
            corrected_result = correction["result"]
            log_lyrics_event(
                song_id,
                "lyrics_task_completed",
                status="offset_corrected",
                source=best_attempt["source"],
                source_type=best_attempt["source_type"],
                offset=sweep["shift"],
                baseline_score=sweep["baseline_score"],
                best_score=corrected_result["mean_score"],
                attempted=len(synced_attempts),
                errors=align_error_count,
                total_elapsed_ms=round((perf_counter() - task_started_at) * 1000, 1),
                queue_wait_ms=queue_wait_ms,
            )
            _complete_lyrics_alignment_job(
                song_id,
                status=JobStatus.COMPLETED,
                message=(
                    f"Synced lyrics shifted {sweep['shift']:+.1f}s to match the vocals"
                    f" ({corrected_result['word_count']} words)"
                ),
            )
            return {
                "status": "offset_corrected",
                "song_id": song_id,
                "offset": sweep["shift"],
                "gain": sweep["gain"],
                "option_id": best_attempt.get("option_id"),
                "source": best_attempt["source"],
                "attempted": len(synced_attempts),
                "errors": align_error_count,
            }

        _stop_if_lyrics_changed(song_id, run_token)
        # The song has lyrics, so a transcript never replaces them; it can only time them.
        retimed = _retime_from_asr(
            song_id,
            attempts,
            vocals_path=vocals_path,
            language=language,
            reason="low_confidence",
            run_token=run_token,
        )
        if retimed:
            return _complete_retimed(
                song_id,
                retimed,
                reason="low_confidence",
                task_started_at=task_started_at,
                queue_wait_ms=queue_wait_ms,
            )
        _complete_lyrics_alignment_job(
            song_id,
            status=JobStatus.COMPLETED,
            message=(
                "Lyrics alignment finished with low confidence"
                f" ({best_result['mean_score']:.3f})"
            ),
        )
        log_lyrics_event(
            song_id,
            "lyrics_task_completed",
            status="low_confidence",
            source=best_attempt["source"],
            source_type=best_attempt["source_type"],
            best_score=best_result["mean_score"],
            attempted=len(synced_attempts),
            errors=align_error_count,
            total_elapsed_ms=round((perf_counter() - task_started_at) * 1000, 1),
            queue_wait_ms=queue_wait_ms,
        )
        return {
            "status": "low_confidence",
            "song_id": song_id,
            "best_score": best_result["mean_score"],
            "source": best_attempt["source"],
            "attempted": len(synced_attempts),
            "errors": align_error_count,
        }

    logger.warning("align_song_lyrics: no result produced for song %s", song_id)
    retimed = _retime_from_asr(
        song_id,
        attempts,
        vocals_path=vocals_path,
        language=language,
        reason="no_result",
        run_token=run_token,
    )
    if retimed:
        return _complete_retimed(
            song_id,
            retimed,
            reason="no_result",
            task_started_at=task_started_at,
            queue_wait_ms=queue_wait_ms,
        )
    log_lyrics_event(
        song_id,
        "lyrics_task_completed",
        status="no_result",
        attempted=len(synced_attempts),
        errors=align_error_count,
        total_elapsed_ms=round((perf_counter() - task_started_at) * 1000, 1),
        queue_wait_ms=queue_wait_ms,
    )
    _complete_lyrics_alignment_job(
        song_id,
        status=JobStatus.COMPLETED,
        message="Lyrics alignment finished without a usable result",
    )
    return {
        "status": "no_result",
        "song_id": song_id,
        "attempted": len(synced_attempts),
        "errors": align_error_count,
    }
