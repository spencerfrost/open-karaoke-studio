"""Checking one song's lyrics against what's sung, and switching to a copy that
fits clearly better. See app/services/lyrics_heard.py for how that's measured.

batch_check_lyrics_heard runs it over the library, a song at a time.
check_song_lyrics_heard runs it on one song whose lyrics were just stored.
"""

import json
import logging
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from app.services import lyrics_heard
from app.services.lrc_offset_layer import lrc_md5
from app.services.lyrics_heard import Copy, How
from app.services.processing_versions import LYRICS_HEARD_VERSION, WORD_TIMING_VERSION
from app.utils.clock import utc_now

from .lrc_offset_tasks import (
    GPU_FULL_RETRIES,
    SHIFT_CHECK_MAX_RETRIES,
    SHIFT_CHECK_WAIT_SECONDS,
    SongOnStage,
    _not_on_stage,
    _retrying_full_gpu,
    _vocals,
)
from .task_queue import task_queue

logger = logging.getLogger(__name__)

# Who reports of another song's lyrics are from, on the reports page.
REPORTER_NAME = "Lyrics check"
# Lyrics copies tried per song, most confident first.
MAX_COPIES = 8
# A text with fewer of its words heard than this isn't timed from the recording.
MIN_MATCH_RATIO = 0.3
# Found-step checks a copy may have failed and still be tried: they guess from
# track lengths whether it's this recording, and here it's measured.
LENGTH_DROP_REASONS = ("length_mismatch", "ends_after_audio")


def build_copies(
    now: Mapping[str, Any],
    attempts: Sequence[Mapping[str, Any]],
    words: Sequence[dict[str, Any]],
    vocals: Path,
    language: str,
    between: Callable[[], None] = lambda: None,
) -> list[Copy]:
    """Every way to show the song's lyrics that could be better, measured.

    `now` (the lyrics on screen) and each attempt are {"source", "source_type",
    "content", "option_id", "found_confidence"}. Each synced text is tried as
    found and with the shift the transcript suggests; each different text is
    also timed from the recording. `between` runs before each alignment and
    can raise to stop.
    """
    from app.services.lyrics_alignment import (
        align_line_chunks,
        align_lyrics_to_vocals,
        shared_alignment_inputs,
    )
    from app.services.lyrics_offset import shift_lrc_timestamps
    from app.services.lyrics_retiming import (
        lrc_from_aligned_lines,
        lyrics_text_lines,
        lyrics_words_key,
        plan_retiming,
    )

    from .lyrics_tasks import _format_synced_lyrics_for_storage

    heard = lyrics_heard.clearly_heard(words)
    copies: list[Copy] = []
    tried: set[str] = set()
    timed_texts: set[Optional[str]] = set()

    def add(
        text: Mapping[str, Any], how: How, lrc: str, shift: Optional[float] = None
    ) -> None:
        lrc = _format_synced_lyrics_for_storage(lrc)
        if lrc in tried:
            return
        tried.add(lrc)
        between()
        alignment = align_lyrics_to_vocals(
            lrc, vocals, language=language, alignment_mode="heard_check"
        )
        if alignment:
            copy = Copy(
                source=str(text["source"]),
                how=how,
                lrc=lrc,
                alignment=lyrics_heard.with_every_word(alignment, lrc),
                prior=float(text.get("found_confidence") or 0.5),
                option_id=text.get("option_id"),
                shift=shift,
            )
            copies.append(lyrics_heard.measure(copy, heard))

    with shared_alignment_inputs():
        for text in [now, *attempts]:
            content, kind = text["content"], text["source_type"]
            if kind == "synced" and text is not now:
                add(text, "as_found", content)
            lines = lyrics_text_lines(content, kind)
            plan = plan_retiming(lines, words)
            if plan is None or plan["match_ratio"] < MIN_MATCH_RATIO:
                continue
            if kind == "synced":
                shift = lyrics_heard.heard_shift(content, plan)
                if shift is not None:
                    add(text, "shifted", shift_lrc_timestamps(content, shift), shift)
            key = lyrics_words_key(content, kind)
            if key in timed_texts:
                continue
            timed_texts.add(key)
            between()
            chunked = align_line_chunks(
                lines, plan["chunks"], vocals, language=language
            )
            lrc = lrc_from_aligned_lines(lines, chunked["words"]) if chunked else None
            if lrc is not None:
                add(text, "recording", lrc)
    return copies


def _load(song_id: str) -> Optional[dict[str, Any]]:
    """What the check needs, or None for lyrics it leaves alone."""
    from app.db.database import get_db_session
    from app.db.models import DbSong

    from .lyrics_tasks import _lyrics_run_token

    with get_db_session() as session:
        song: Any = session.get(DbSong, song_id)
        if (
            song is None
            or not song.synced_lyrics
            or song.lyrics_hand_picked_at is not None
            or song.lyrics_from_transcript
        ):
            return None
        return {
            "lrc": str(song.synced_lyrics),
            "payload": song.word_synced_lyrics,
            "language": song.language or "en",
            "layer": lyrics_heard.read_layer(song),
            "same_lyrics": lrc_md5(song.synced_lyrics) == song.lyrics_heard_lrc_md5,
            "current": lyrics_heard.is_current(
                song.synced_lyrics, song.lyrics_heard_version, song.lyrics_heard_lrc_md5
            ),
            "run_token": _lyrics_run_token(session, song),
            # Checked against a transcript, and timed from it, when found.
            "from_web": parse_source(song.word_synced_lyrics) == "web",
        }


def parse_source(word_synced_lyrics: Any) -> str:
    """Which source the lyrics with this word timing came from, e.g. "lrclib"."""
    from app.services.lyrics_option_service import parse_alignment

    payload = parse_alignment(word_synced_lyrics) or {}
    return str(payload.get("lyrics_source") or "").split(":")[0]


def _save(song_id: str, layer: dict[str, Any], checked_lrc: Optional[str]) -> None:
    """Store the layer. Without `checked_lrc` only the transcript is kept, and
    the song still counts as not checked."""
    from app.db.database import get_db_session
    from app.db.models import DbSong

    with get_db_session() as session:
        song: Any = session.get(DbSong, song_id)
        if song is None:
            return
        song.lyrics_heard = json.dumps(layer)
        song.lyrics_heard_version = LYRICS_HEARD_VERSION
        song.lyrics_heard_lrc_md5 = lrc_md5(checked_lrc)
        session.commit()


def _other_copies(song_id: str) -> list[dict[str, Any]]:
    """The song's other lyrics, searched for now, as alignment attempts."""
    from app.db.database import get_db_session
    from app.repositories.lyrics_option_repository import LyricsOptionRepository
    from app.services import lyrics_option_service as options_service
    from app.services.lyrics_line_fixes import apply_fixes_to_attempts

    from .lyrics_tasks import _attempts_from_options, _load_song_lyrics_state

    attempts = _attempts_from_options(song_id)
    state = _load_song_lyrics_state(song_id)
    if state is None:
        return []
    with get_db_session() as session:
        attempts += [
            options_service.option_attempt(option)
            for option in LyricsOptionRepository(session).for_song(song_id)
            if option.status == "dropped" and option.drop_reason in LENGTH_DROP_REASONS
        ]
    attempts = [
        a for a in attempts if a["source"].split(":")[0] not in {"transcript", "web"}
    ]
    return apply_fixes_to_attempts(
        attempts, state["line_fixes"], state["rejected_keys"]
    )[:MAX_COPIES]


def _switch(song_id: str, copy: Copy, measured_lrc: str, run_token: tuple) -> bool:
    """Put `copy` on screen, keeping the lyrics it replaces as an option.

    False when its words don't read as its text. Raises LyricsChangedDuringRun
    when the lyrics changed since they were measured, and SongOnStage.
    """
    from app.db.database import get_db_session
    from app.services import lyrics_option_service as options_service
    from app.services.lyrics_origin import mark_lyrics_from_source

    from .lyrics_tasks import (
        LyricsChangedDuringRun,
        _build_word_sync_payload,
        _fetch_song_for_write,
        _fit_words_to_lyrics,
        _with_long_lines_split,
    )

    fitted = _fit_words_to_lyrics(
        song_id, copy.alignment, content=copy.lrc, source=copy.source
    )
    if fitted is None:
        return False
    _not_on_stage(song_id)
    with get_db_session() as session:
        song: Any = _fetch_song_for_write(session, song_id, run_token)
        if song is None or song.synced_lyrics != measured_lrc:
            raise LyricsChangedDuringRun(song_id)
        option = options_service.option_for_replacement(
            session,
            song,
            lrc=copy.lrc,
            alignment=fitted,
            # Times that aren't the source's own make an option of their own.
            option_id=copy.option_id if copy.how == "as_found" else None,
            provider=copy.source.split(":")[0],
        )
        source = options_service.attempt_source(option)
        song.synced_lyrics, payload = _with_long_lines_split(
            copy.lrc,
            _build_word_sync_payload(
                fitted,
                source_type="synced",
                source=source,
                attempt_index=1,
                heard_check=copy.numbers,
            ),
        )
        song.word_synced_lyrics = json.dumps(payload)
        song.lyrics_option_id = option.id
        song.word_timing_version = WORD_TIMING_VERSION
        mark_lyrics_from_source(song, source)
        session.commit()
    return True


def _reject_another_songs_lyrics(
    song_id: str, words: Sequence[dict[str, Any]], measured_lrc: str, run_token: tuple
) -> None:
    """Do what reporting Wrong words does, for lyrics that are another song's.

    They and every other copy that isn't this song are rejected, and the
    song's lyrics are looked for again: on lyrics sites, then the web, then
    written by AI. The report is listed with the others and can be undone.
    """
    from app.db.database import get_db_session
    from app.repositories.lyrics_option_repository import LyricsOptionRepository
    from app.repositories.lyrics_report_repository import LyricsReportRepository
    from app.services.lyrics_retiming import shown_lyrics_key

    from .lyrics_dispatch import enqueue_song_alignment
    from .lyrics_tasks import LyricsChangedDuringRun, _fetch_song_for_write

    _not_on_stage(song_id)
    with get_db_session() as session:
        song: Any = _fetch_song_for_write(session, song_id, run_token)
        if song is None or song.synced_lyrics != measured_lrc:
            raise LyricsChangedDuringRun(song_id)
        plain = song.plain_lyrics
        wrong: dict[str, tuple[Optional[str], Optional[str]]] = {}
        key = shown_lyrics_key(song.synced_lyrics, plain)
        if key:
            wrong[key] = (song.synced_lyrics, plain)
        copies: list[tuple[str, Any]] = [
            (str(option.content), option.kind)
            for option in LyricsOptionRepository(session).for_song(song_id)
            if option.source not in {"transcript", "web"}
        ]
        if plain:
            copies.append((str(plain), "plain"))
        for content, kind in copies:
            key = shown_lyrics_key(
                content if kind == "synced" else None,
                content if kind == "plain" else None,
            )
            if (
                key
                and key not in wrong
                and lyrics_heard.is_another_song(content, kind, words)
            ):
                wrong[key] = (content, None) if kind == "synced" else (None, content)
        reports = LyricsReportRepository(session)
        # The lyrics on screen last, so their report is the newest.
        for key, (synced, plain_text) in reversed(wrong.items()):
            reports.report(
                song_id=song_id,
                kind="words",
                words_key=key,
                reporter_name=REPORTER_NAME,
                user_id=None,
                session_id=None,
                synced_lyrics=synced,
                plain_lyrics=plain_text,
                lyrics_from_transcript=False,
            )
        session.refresh(song)
        enqueue_song_alignment(song, include_remote=True, background=True)


def check_lyrics_heard(
    song_id: str,
    *,
    again: bool = False,
    should_stop: Callable[[], bool] = lambda: False,
    gpu_retries: int = GPU_FULL_RETRIES,
) -> str:
    """Compare the song's lyrics with the singing; switch if a copy is clearly better.

    Returns "good", "switched", "no_better", "wrong_song" (they're another
    song's: rejected, and being looked for again), "web" (checked when they
    were found), "cant_tell" (too little heard, or a language that can't be
    timed), "skipped" (hand-picked, an AI transcript,
    no synced lyrics, or being aligned now), "checked" (already done; `again`
    does it anyway), "no_audio", "changed" or "error". Raises SongOnStage when
    a better copy is waiting for the song to finish, and SweepInterrupted when
    `should_stop` says so.
    """
    from app.db.models import JobStatus
    from app.jobs._shared import _complete_lyrics_alignment_job
    from app.services.lyrics_alignment import align_lyrics_to_vocals
    from app.services.lyrics_language import supports_word_alignment
    from app.services.lyrics_offset import SweepInterrupted
    from app.services.lyrics_option_service import parse_alignment
    from app.services.lyrics_retiming import lyrics_words_key
    from app.services.lyrics_transcription import (
        TranscriptionFailedError,
        transcribe_lyrics_from_vocals,
    )

    from .lyrics_dispatch import alignment_is_in_flight
    from .lyrics_tasks import LyricsChangedDuringRun, _load_song_lyrics_state
    from .metadata_tasks import queue_vocal_range_if_ready

    def between() -> None:
        if should_stop():
            raise SweepInterrupted()

    if alignment_is_in_flight(song_id):
        return "skipped"
    inputs = _load(song_id)
    if inputs is None:
        return "skipped"
    vocals = _vocals(song_id)
    if vocals is None:
        return "no_audio"
    lrc, language = inputs["lrc"], inputs["language"]
    key = lyrics_heard.vocals_key(vocals)
    words = lyrics_heard.stored_words(inputs["layer"], key)
    if inputs["current"] and words is not None and not again:
        return "checked"
    layer: dict[str, Any] = {
        "version": LYRICS_HEARD_VERSION,
        "checked_at": utc_now().isoformat() + "Z",
        "vocals": key,
        "words": [],
    }

    def finish(outcome: str, **found: Any) -> str:
        _save(song_id, {**layer, "outcome": outcome, **found}, lrc)
        return outcome

    if inputs["from_web"]:
        layer["words"] = inputs["layer"].get("words") or []
        return finish("web")
    if not supports_word_alignment(language):
        return finish("cant_tell")
    if words is None:
        between()
        try:
            transcription = _retrying_full_gpu(
                song_id,
                lambda: transcribe_lyrics_from_vocals(
                    vocals_path=vocals, language=language
                ),
                gpu_retries,
            )
        except TranscriptionFailedError:
            return "error"
        if not transcription:
            return "error"
        words = [
            {"word": w["word"], "start": w["start"], "score": w.get("score") or 0.0}
            for w in transcription["alignment"]["words"]
        ]
    layer["words"] = [
        [w["word"], round(w["start"], 2), round(w["score"], 2)] for w in words
    ]
    if inputs["layer"].get("vocals") != key:
        _save(song_id, layer, None)

    heard = lyrics_heard.clearly_heard(words)
    if len(heard) < lyrics_heard.MIN_HEARD_WORDS:
        return finish("cant_tell")
    alignment = parse_alignment(inputs["payload"]) or _retrying_full_gpu(
        song_id,
        lambda: align_lyrics_to_vocals(lrc, vocals, language=language),
        gpu_retries,
    )
    now = lyrics_heard.measure(Copy("now", "as_found", lrc, alignment or {}), heard)
    if now.heard >= lyrics_heard.GOOD_SHARE:
        return finish("good", now=now.numbers)

    def finish_without_a_better_copy(**found: Any) -> str:
        if (
            now.heard > lyrics_heard.WRONG_SONG_MAX_SHARE
            or not lyrics_heard.is_another_song(lrc, "synced", words)
        ):
            return finish("no_better", now=now.numbers, **found)
        try:
            _reject_another_songs_lyrics(song_id, words, lrc, inputs["run_token"])
        except LyricsChangedDuringRun:
            return "changed"
        logger.info("Lyrics check, song %s: another song's lyrics", song_id)
        return finish("wrong_song", now=now.numbers, **found)

    earlier = inputs["layer"]
    if (
        not again
        and inputs["same_lyrics"]
        and earlier.get("vocals") == key
        and lyrics_heard.still_no_better(earlier)
    ):
        return finish_without_a_better_copy(tried=earlier["tried"])

    others = _other_copies(song_id)
    state = _load_song_lyrics_state(song_id)
    if state is None:
        return "skipped"
    shown = {"source": "now", "source_type": "synced", "content": lrc}
    if lyrics_words_key(lrc, "synced") in state["rejected_keys"]:
        shown["content"] = ""  # reported as the wrong words: don't re-time them
    copies = _retrying_full_gpu(
        song_id,
        lambda: build_copies(shown, others, words, vocals, language, between),
        gpu_retries,
    )
    for copy in lyrics_heard.better_copies(now, copies):
        try:
            if not _switch(song_id, copy, lrc, inputs["run_token"]):
                continue
        except LyricsChangedDuringRun:
            return "changed"
        with_new = _load(song_id)
        _save(
            song_id,
            {
                **layer,
                "outcome": "switched",
                "now": now.numbers,
                "best": copy.numbers,
            },
            with_new["lrc"] if with_new else None,
        )
        logger.info(
            "Lyrics check, song %s: switched, %s -> %s",
            song_id,
            now.numbers,
            copy.numbers,
        )
        # The range reads the lyrics' line times, which just moved.
        queue_vocal_range_if_ready(song_id)
        if not alignment_is_in_flight(song_id):
            # A finished lyrics job is what makes open apps load the new lyrics.
            _complete_lyrics_alignment_job(
                song_id,
                status=JobStatus.COMPLETED,
                message="Switched to lyrics that match the singing better",
            )
        return "switched"
    return finish_without_a_better_copy(tried=[c.numbers for c in copies])


@task_queue.task(
    bind=True, name="check_song_lyrics_heard", max_retries=SHIFT_CHECK_MAX_RETRIES
)
def check_song_lyrics_heard(self, song_id: str) -> dict:
    """check_lyrics_heard, out of the way of new songs and singers, the same
    way as check_song_lyrics_shift. The transcript is kept on the song, so
    looking again doesn't listen again."""
    from app.services.gpu_memory import free_cached_gpu_memory, is_cuda_out_of_memory
    from app.services.lyrics_offset import SweepInterrupted
    from app.services.lyrics_timing import log_lyrics_event

    from .lyrics_dispatch import someone_is_waiting_for_lyrics

    started = time.perf_counter()
    countdown = SHIFT_CHECK_WAIT_SECONDS
    try:
        outcome = check_lyrics_heard(
            song_id, should_stop=someone_is_waiting_for_lyrics, gpu_retries=0
        )
    except SweepInterrupted:
        outcome, countdown = "made_way", 0
    except SongOnStage:
        outcome = "on_stage"
    except Exception as exc:
        if not is_cuda_out_of_memory(exc):
            raise
        free_cached_gpu_memory()
        outcome = "gpu_full"

    log_lyrics_event(
        song_id,
        "lyrics_heard_checked",
        outcome=outcome,
        elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
    )
    if (
        outcome in {"made_way", "on_stage", "gpu_full"}
        and self.request.retries < self.max_retries
    ):
        self.retry(countdown=countdown)
    return {"status": outcome, "song_id": song_id}
