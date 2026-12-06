"""
A song's lyrics options: storing what a search found, keeping the one on
screen among them, timing results, and switching between them.

The search itself is services/lyrics_options.py, the scoring
services/lyrics_confidence.py. The song's lyrics columns stay the copy the
stage reads; `songs.lyrics_option_id` says which option they came from.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from sqlalchemy.orm import Session

from app.db.models import DbSong, LyricsOption
from app.repositories.lyrics_option_repository import LyricsOptionRepository
from app.repositories.lyrics_report_repository import LyricsReportRepository
from app.services.lyrics_confidence import found_confidence, timed_confidence
from app.services.lyrics_options import (
    SOURCE_LABELS,
    FoundOption,
    SongSearch,
    find_options,
)
from app.services.lyrics_retiming import lyrics_words_key, shown_lyrics_key
from app.services.lyrics_timing import log_lyrics_event

logger = logging.getLogger(__name__)

TimingChoice = Literal["found", "shifted"]
# Options that can be put on screen; "dropped" and "rejected" can't.
USABLE_STATUSES = ("found", "timed", "untimed")
# Lyrics the song itself had, a person gave or the recording was transcribed
# into: never dropped by the found-step checks (they're about search results
# for other versions), only ranked.
OWN_SOURCES = ("stored", "person", "transcript")


class OptionNotUsable(Exception):
    """The option was dropped, rejected, or has no such timing."""


def song_search(song: DbSong) -> SongSearch:
    return SongSearch(
        song_id=str(song.id),
        title=str(song.title or "").strip(),
        artist=str(song.artist or "").strip(),
        album=str(song.album) if song.album else None,
        video_id=str(song.video_id) if song.video_id else None,
    )


def option_label(option: LyricsOption) -> str:
    return SOURCE_LABELS.get(str(option.source), str(option.source))


def attempt_source(option: LyricsOption) -> str:
    """The `lyrics_source` an option is stored under, e.g. "youtube_music:12"."""
    return f"{option.source}:{option.id}"


def option_id_from_source(source: Optional[str]) -> Optional[int]:
    """The option id in a `lyrics_source` written by attempt_source, if any."""
    if not source or ":" not in source:
        return None
    tail = source.rsplit(":", 1)[1]
    head = source.rsplit(":", 1)[0]
    if head in SOURCE_LABELS and tail.isdigit():
        return int(tail)
    return None


def read_timing(option: LyricsOption) -> dict[str, Any]:
    if not option.timing:
        return {}
    try:
        timing = json.loads(option.timing)
    except (TypeError, ValueError):
        return {}
    return timing if isinstance(timing, dict) else {}


def read_signals(option: LyricsOption) -> dict[str, Any]:
    if not option.signals:
        return {}
    try:
        signals = json.loads(option.signals)
    except (TypeError, ValueError):
        return {}
    return signals if isinstance(signals, dict) else {}


def _song_duration(song: DbSong) -> Optional[float]:
    return float(song.duration) if song.duration else None


def _score_found(option: LyricsOption, song: DbSong, rejected: set[str]) -> None:
    """Set the option's found-step confidence and status."""
    confidence = found_confidence(
        source=option.source,
        kind=option.kind,
        content=option.content,
        listed_duration=option.listed_duration,
        matched_video=bool(option.matched_video),
        song_duration=_song_duration(song),
    )
    option.confidence = confidence.value
    option.signals = json.dumps(
        {"found": {**confidence.signals, "confidence": confidence.value}}
    )
    if option.words_key and option.words_key in rejected:
        option.status = "rejected"
        option.drop_reason = "rejected_words"
    elif confidence.drop_reason and option.source not in OWN_SOURCES:
        option.status = "dropped"
        option.drop_reason = confidence.drop_reason
    elif option.status in ("dropped", "rejected"):
        option.status = "found"
        option.drop_reason = None


# --- the lyrics on screen as an option -----------------------------------


def capture_current_option(db: Session, song: DbSong) -> Optional[LyricsOption]:
    """Make sure the lyrics on screen are one of the song's options.

    Lyrics the song had before options existed, an AI transcript and lyrics
    re-timed from a transcript are stored without passing through an option;
    this finds the option with the same words, or adds one, and points
    `song.lyrics_option_id` at it. Doesn't commit.
    """
    synced = str(song.synced_lyrics) if song.synced_lyrics else None
    plain = str(song.plain_lyrics) if song.plain_lyrics else None
    if not synced and not plain:
        return None
    kind = "synced" if synced else "plain"
    content = synced or plain or ""
    key = shown_lyrics_key(synced, plain)
    repo = LyricsOptionRepository(db)
    options = repo.for_song(str(song.id), with_timing=True)

    current = next((o for o in options if o.id == song.lyrics_option_id), None)
    if current is None or current.words_key != key:
        current = next(
            (o for o in options if o.words_key == key and o.kind == kind), None
        )
    alignment = _stored_alignment(song)

    if current is None:
        if song.lyrics_from_transcript:
            source = "transcript"
        elif song.lyrics_hand_picked_at is not None:
            source = "person"
        else:
            source = "stored"
        current = repo.add(
            LyricsOption(
                song_id=song.id,
                source=source,
                kind=kind,
                content=content,
                words_key=key,
                status="found",
            )
        )
        _score_found(current, song, set())
    if alignment is not None and synced:
        _set_found_timing(current, synced, alignment)
    song.lyrics_option_id = current.id
    return current


def _stored_alignment(song: DbSong) -> Optional[dict[str, Any]]:
    if not song.word_synced_lyrics:
        return None
    try:
        payload = json.loads(str(song.word_synced_lyrics))
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or not payload.get("words"):
        return None
    return payload


def _set_found_timing(
    option: LyricsOption, lrc: str, alignment: dict[str, Any]
) -> None:
    """Keep the timing on screen as this option's own (it's stored text and words)."""
    timing = read_timing(option)
    timing["found"] = {"lrc": lrc, "alignment": alignment}
    option.timing = json.dumps(timing)
    option.status = "timed"
    option.timed_at = datetime.now(timezone.utc)
    _score_timed(option, float(alignment.get("mean_score") or 0.0))


def found_confidence_of(option: LyricsOption) -> float:
    """The option's found-step confidence, before any alignment score."""
    found = read_signals(option).get("found", {})
    return float(found.get("confidence", option.confidence or 0.5))


def _score_timed(
    option: LyricsOption,
    score: float,
    *,
    shifted_score: Optional[float] = None,
    shift: Optional[float] = None,
) -> None:
    signals = read_signals(option)
    confidence = timed_confidence(
        prior=found_confidence_of(option),
        score=score,
        matched_video=bool(option.matched_video),
        shifted_score=shifted_score,
        shift=shift,
    )
    signals["timed"] = confidence.signals
    option.signals = json.dumps(signals)
    option.confidence = confidence.value


# --- storing what a search found -----------------------------------------


def search_options(
    song: SongSearch, sources: Optional[tuple[str, ...]] = None
) -> list[FoundOption]:
    """Ask the sources. Network only: call it with no database transaction open."""
    return find_options(song, sources)


def merge_found(
    db: Session,
    song: DbSong,
    found: list[FoundOption],
    *,
    prune_sources: tuple[str, ...] = (),
) -> list[LyricsOption]:
    """Store a search's results as the song's options and score them.

    An option found again keeps its row (and any timing). With
    `prune_sources`, options from those sources that weren't found again are
    removed, unless one is on screen: the title or artist changed, so they
    may belong to another song. Doesn't commit.
    """
    repo = LyricsOptionRepository(db)
    rejected = LyricsReportRepository(db).rejected_keys(str(song.id))
    capture_current_option(db, song)
    existing = repo.for_song(str(song.id))
    by_identity = {(o.source, o.kind, o.content): o for o in existing}
    seen: set[int] = set()

    for item in found:
        option = by_identity.get((item.source, item.kind, item.content))
        if option is None:
            option = repo.add(
                LyricsOption(
                    song_id=song.id,
                    source=item.source,
                    kind=item.kind,
                    content=item.content,
                    words_key=lyrics_words_key(item.content, item.kind),
                    status="found",
                )
            )
            by_identity[(item.source, item.kind, item.content)] = option
        option.provider = item.provider
        option.listed_duration = item.listed_duration
        option.matched_video = item.matched_video
        seen.add(option.id)
        if option.status != "timed":
            _score_found(option, song, rejected)
        elif option.words_key and option.words_key in rejected:
            option.status = "rejected"
            option.drop_reason = "rejected_words"

    for option in existing:
        if option.id in seen:
            continue
        if option.words_key and option.words_key in rejected:
            option.status = "rejected"
            option.drop_reason = "rejected_words"
        if option.source in prune_sources and option.id != song.lyrics_option_id:
            repo.delete(option)

    db.flush()
    options = repo.for_song(str(song.id))
    log_lyrics_event(
        str(song.id),
        "lyrics_options_found",
        found=len(found),
        options=[
            {
                "id": o.id,
                "source": o.source,
                "kind": o.kind,
                "status": o.status,
                "drop_reason": o.drop_reason,
                "confidence": o.confidence,
            }
            for o in options
        ],
    )
    return options


def best_usable(options: list[LyricsOption], kind: Optional[str] = None):
    """The most confident option that can go on screen (of `kind`)."""
    for option in options:
        if option.status in USABLE_STATUSES and (kind is None or option.kind == kind):
            return option
    return None


# --- the alignment job's side ---------------------------------------------


def attempts_from_options(options: list[LyricsOption]) -> list[dict[str, Any]]:
    """Alignment attempts for the usable options, most confident first."""
    return [
        {
            "content": option.content,
            "source_type": option.kind,
            "source": attempt_source(option),
            "persist": True,
            "option_id": option.id,
            "confidence": option.confidence,
            # What was known before listening: the ranking weighs this with the
            # alignment score, and an option timed before already has that
            # score inside `confidence`.
            "found_confidence": found_confidence_of(option),
            "matched_video": bool(option.matched_video),
        }
        for option in options
        if option.status in USABLE_STATUSES
    ]


def record_found_timing(
    db: Session,
    song_id: str,
    option_id: int,
    *,
    lrc: str,
    alignment: Optional[dict[str, Any]],
) -> Optional[LyricsOption]:
    """Store one option's alignment (None: it couldn't be lined up) and re-score it."""
    option = LyricsOptionRepository(db).get(song_id, option_id, with_timing=True)
    if option is None:
        return None
    if alignment is None:
        option.status = "untimed"
        return option
    timing = read_timing(option)
    timing["found"] = {"lrc": lrc, "alignment": alignment}
    option.timing = json.dumps(timing)
    option.status = "timed"
    option.timed_at = datetime.now(timezone.utc)
    _score_timed(option, float(alignment.get("mean_score") or 0.0))
    return option


def record_shifted_timing(
    db: Session,
    song_id: str,
    option_id: int,
    *,
    shift: float,
    gain: float,
    lrc: str,
    alignment: dict[str, Any],
) -> Optional[LyricsOption]:
    """Store the option's whole-song-shifted timing and re-score with it."""
    option = LyricsOptionRepository(db).get(song_id, option_id, with_timing=True)
    if option is None:
        return None
    timing = read_timing(option)
    timing["shifted"] = {"lrc": lrc, "alignment": alignment}
    timing["shift"] = shift
    timing["gain"] = gain
    option.timing = json.dumps(timing)
    found = timing.get("found") or {}
    score = float((found.get("alignment") or {}).get("mean_score") or 0.0)
    _score_timed(
        option,
        score,
        shifted_score=float(alignment.get("mean_score") or 0.0),
        shift=shift,
    )
    return option


# --- the API's side: listing and switching --------------------------------


def _timing_lrc(timing: dict[str, Any], which: str) -> Optional[str]:
    entry = timing.get(which)
    return entry.get("lrc") if isinstance(entry, dict) else None


def _shown_timing(song: DbSong) -> TimingChoice:
    """Which timing of its option the song shows: with a whole-song shift, or as found."""
    payload = _stored_alignment(song) or {}
    return "shifted" if payload.get("offset_applied") else "found"


def option_to_dict(
    option: LyricsOption,
    current_id: Optional[int],
    shown_timing: Optional[TimingChoice] = None,
) -> dict[str, Any]:
    timing = read_timing(option)
    found_lrc = _timing_lrc(timing, "found")
    shifted_lrc = _timing_lrc(timing, "shifted")
    return {
        "id": option.id,
        "label": option_label(option),
        "source": option.source,
        "provider": option.provider,
        "kind": option.kind,
        "status": option.status,
        "dropReason": option.drop_reason,
        "confidence": option.confidence,
        "wordsKey": option.words_key,
        "matchedVideo": bool(option.matched_video),
        "isCurrent": option.id == current_id,
        # Which of its timings is on screen; null for the other options.
        "shownTiming": shown_timing if option.id == current_id else None,
        "timed": found_lrc is not None,
        # The LRC as found (for a synced option without timing yet, its own
        # line times), and as shifted when a whole-song shift was measured.
        "lrc": found_lrc or (option.content if option.kind == "synced" else None),
        "shiftedLrc": shifted_lrc,
        "shift": timing.get("shift"),
        "plain": option.content if option.kind == "plain" else None,
    }


def list_options(db: Session, song: DbSong) -> list[dict[str, Any]]:
    """Every option that could go on screen, most confident first."""
    if song.lyrics_option_id is None and (song.synced_lyrics or song.plain_lyrics):
        capture_current_option(db, song)
        db.commit()
    options = LyricsOptionRepository(db).for_song(str(song.id), with_timing=True)
    return [
        option_to_dict(option, song.lyrics_option_id, _shown_timing(song))
        for option in options
        if option.status in USABLE_STATUSES
    ]


def use_option(
    db: Session,
    song: DbSong,
    option_id: int,
    *,
    timing: Optional[TimingChoice] = None,
    via: str,
    user_id: Optional[int] = None,
    session_id: Optional[str] = None,
) -> dict[str, Any]:
    """Put an option on screen for the song, saved as a person's pick.

    Without `timing`, an option with a whole-song shift goes up shifted.

    A timed option goes up with its timing at once. One with no timing yet
    goes up as it is (a plain one still, a synced one by its line times) and
    gets timed in the background. Returns the option shown before and its
    timing, for undo, and whether timing was queued. Commits.
    """
    from app.jobs.lyrics_tasks import (
        _build_word_sync_payload,
        _fit_words_to_lyrics,
        _with_long_lines_split,
    )
    from app.services.lyrics_origin import (
        mark_lyrics_not_transcript,
        mark_lyrics_transcript,
    )

    repo = LyricsOptionRepository(db)
    option = repo.get(str(song.id), option_id, with_timing=True)
    if option is None or option.status not in USABLE_STATUSES:
        raise OptionNotUsable("option_not_usable")
    previous_id = song.lyrics_option_id
    previous_timing = _shown_timing(song)
    if timing is None:
        timing = "shifted" if read_timing(option).get("shifted") else "found"

    stored = read_timing(option).get(timing)
    if timing == "shifted" and not stored:
        raise OptionNotUsable("no_shifted_timing")

    needs_timing = False
    payload: Optional[dict[str, Any]] = None
    lrc: Optional[str] = None
    if isinstance(stored, dict) and stored.get("alignment") and stored.get("lrc"):
        lrc = str(stored["lrc"])
        fitted = _fit_words_to_lyrics(
            str(song.id),
            stored["alignment"],
            content=lrc,
            source=attempt_source(option),
        )
        if fitted is not None:
            extra: dict[str, Any] = {}
            if timing == "shifted":
                extra["offset_applied"] = read_timing(option).get("shift")
            lrc, payload = _with_long_lines_split(
                lrc,
                _build_word_sync_payload(
                    fitted,
                    source_type="synced",
                    source=attempt_source(option),
                    attempt_index=1,
                    **extra,
                ),
            )

    if payload is not None and lrc is not None:
        song.synced_lyrics = lrc
        song.word_synced_lyrics = json.dumps(payload)
    elif option.kind == "synced":
        song.synced_lyrics = option.content
        song.word_synced_lyrics = None
        needs_timing = True
    else:
        song.synced_lyrics = None
        song.plain_lyrics = option.content
        song.word_synced_lyrics = None
        needs_timing = True

    if option.source == "transcript":
        mark_lyrics_transcript(song)
    else:
        mark_lyrics_not_transcript(song)
    song.lyrics_option_id = option.id
    song.lyrics_hand_picked_at = datetime.now(timezone.utc)
    repo.record_pick(
        song_id=str(song.id),
        from_option_id=previous_id,
        to_option_id=option.id,
        via=via,
        timing=timing,
        user_id=user_id,
        session_id=session_id,
    )
    db.commit()
    log_lyrics_event(
        str(song.id),
        "lyrics_option_picked",
        option_id=option.id,
        source=option.source,
        from_option_id=previous_id,
        via=via,
        timing=timing,
        needs_timing=needs_timing,
    )

    queued = False
    if needs_timing:
        from app.jobs.lyrics_dispatch import realign_hand_picked_lyrics

        db.refresh(song)
        queued = realign_hand_picked_lyrics(song) is not None
    return {
        "option": option_to_dict(option, option.id, shown_timing=timing),
        "previousOptionId": previous_id,
        "previousTiming": previous_timing,
        "timingQueued": queued,
    }


def next_option_id(db: Session, song: DbSong) -> Optional[int]:
    """The option after the one on screen, by confidence, wrapping round.

    Timed synced options come first; untimed and plain ones only when there's
    nothing else. None when the song has no other option.
    """
    if song.lyrics_option_id is None and (song.synced_lyrics or song.plain_lyrics):
        capture_current_option(db, song)
        db.commit()
    options = [
        o
        for o in LyricsOptionRepository(db).for_song(str(song.id))
        if o.status in USABLE_STATUSES
    ]
    timed = [o for o in options if o.status == "timed" and o.kind == "synced"]
    pool = (
        timed if len([o for o in timed if o.id != song.lyrics_option_id]) else options
    )
    others = [o for o in pool if o.id != song.lyrics_option_id]
    if not others:
        return None
    ids = [o.id for o in pool]
    if song.lyrics_option_id in ids:
        index = ids.index(song.lyrics_option_id)
        return ids[(index + 1) % len(ids)]
    return others[0].id
