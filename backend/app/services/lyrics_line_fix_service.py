"""Saving and undoing a fix to a few lines in a row of a song's lyrics.

The fixed lines go into the stored lyrics straight away, so the TV shows them
on its next read. Only the block's word timing changes: its words are
compared with the old ones as one run (`retime_block`), so a word that is
still there keeps its own times whichever line it is on now, and new words
take the time of the words they replaced. `align_lyrics_words` then times
just those new words properly. The lines are never left without words, so a
timing run that fails or never happens costs accuracy on those words and
nothing else. The song is not marked hand-picked, and no whole-song
alignment is queued.
"""

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Optional, Sequence, cast

from sqlalchemy.orm import Session

from app.db.models import DbSong, LyricsLineFix
from app.exceptions import ValidationError
from app.repositories.lyrics_line_fix_repository import LyricsLineFixRepository
from app.services.lyrics_line_fixes import (
    MAX_LINE_LENGTH,
    MAX_NEW_LINES,
    MAX_OLD_LINES,
    Block,
    BlockTiming,
    LineFixSnapshot,
    anchor_for_block,
    block_words,
    clean_line_text,
    find_shown_block,
    fix_is_shown,
    fix_lines,
    join_lines,
    locate_fix,
    read_word_payload,
    replace_block,
    replace_block_words,
    retime_synced_block,
    synced_line_starts,
    synced_line_texts,
)

logger = logging.getLogger(__name__)


class LineFixError(ValidationError):
    """A fix that can't be saved.

    `reason` is "invalid" (the text or the song can't take a fix) or "stale"
    (the lines on screen are no longer in the stored lyrics).
    """

    def __init__(self, message: str, reason: Literal["invalid", "stale"]):
        super().__init__(message, error_code=f"line_fix_{reason}")
        self.reason = reason


WordsState = Literal["timed", "carried", "none"]


@dataclass
class LineEdit:
    """What a save or an undo changed, for timing the new words."""

    song_id: str
    # The block as it reads now: its first LRC line and its lines.
    first_line: int
    lines: list[str]
    # How the block's words stand: "timed" (every word was sung there and
    # keeps its own timing), "carried" (some words took the time of words
    # they replaced, to be timed again) or "none" (the song has no word
    # timing).
    words: WordsState
    # Runs of words to time again, as (first, count) over the block's words.
    spans: list[tuple[int, int]] = field(default_factory=list)
    # Lines (counting from the block's first) that start when their first
    # word does.
    follow_lines: list[int] = field(default_factory=list)
    # `aligned_at` of the word timing the edit patched: the words are timed
    # again only while the song's word timing is still that one.
    timing_aligned_at: Optional[str] = None

    @property
    def needs_timing(self) -> bool:
        return self.words == "carried" and bool(self.spans)


def _word_timing_aligned_at(song: DbSong) -> Optional[str]:
    payload = read_word_payload(cast(Optional[str], song.word_synced_lyrics))
    aligned_at = payload.get("aligned_at") if payload else None
    return aligned_at if isinstance(aligned_at, str) else None


def _set_block(
    song: DbSong,
    block: Block,
    *,
    from_lines: Sequence[str],
    to_lines: Sequence[str],
    line_start: Optional[float],
) -> tuple[WordsState, BlockTiming]:
    """Write `to_lines` over synced `block` (and its plain twin) and over its words."""
    synced = cast(str, song.synced_lyrics)
    payload = read_word_payload(cast(Optional[str], song.word_synced_lyrics))
    old_words = block_words(payload, block) if payload is not None else None
    new_synced, timing = retime_synced_block(synced, block, to_lines, old_words)

    plain = cast(Optional[str], song.plain_lyrics)
    if plain and plain.strip():
        anchor = anchor_for_block(synced, block, reads=[from_lines, to_lines])
        stand_in = LineFixSnapshot(
            old_text=join_lines(from_lines),
            new_text=join_lines(to_lines),
            line_start=line_start,
            prev_text=anchor.prev_text,
            next_text=anchor.next_text,
            occurrence=anchor.occurrence,
        )
        plain_block = locate_fix(plain, stand_in, "plain")
        if plain_block is not None:
            song.plain_lyrics = replace_block(plain, plain_block, to_lines, "plain")  # type: ignore[assignment]

    song.synced_lyrics = new_synced  # type: ignore[assignment]
    if payload is None:
        return "none", timing
    song.word_synced_lyrics = json.dumps(  # type: ignore[assignment]
        replace_block_words(payload, block, len(to_lines), timing.words)
    )
    return ("carried" if timing.changed else "timed"), timing


def _trim(old: Sequence[str], new: Sequence[str]) -> tuple[int, int]:
    """How many lines at the top and bottom are the same in both, leaving
    at least one line on each side."""
    top = 0
    while top < min(len(old), len(new)) - 1 and clean_line_text(
        old[top]
    ) == clean_line_text(new[top]):
        top += 1
    bottom = 0
    while top + bottom < min(len(old), len(new)) - 1 and clean_line_text(
        old[len(old) - 1 - bottom]
    ) == clean_line_text(new[len(new) - 1 - bottom]):
        bottom += 1
    return top, bottom


def _same(a: Sequence[str], b: Sequence[str]) -> bool:
    return [clean_line_text(x) for x in a] == [clean_line_text(y) for y in b]


_STATUS_AFTER_EDIT = {"timed": "aligned", "carried": "pending", "none": "no_timing"}


def save_line_fix(
    db: Session,
    song: DbSong,
    *,
    line_start: float,
    old_text: str,
    new_text: str,
    fixed_by: Optional[str],
    user_id: Optional[int],
) -> tuple[Optional[LyricsLineFix], LineEdit]:
    """Fix the lines the screen showed, the first at `line_start`, reading `old_text`.

    `old_text` and `new_text` are lines joined by "\\n": up to three lines
    in, and they may become more or fewer (a split, a join, a word moved to
    the next line). Lines that didn't change at the top and bottom are left
    out of the fix. A fix touching lines another fix covers is merged with
    it, so a stretch of lyrics keeps one row with its first text. Typing that
    first text back removes the fix, and None is returned in its place.
    """
    from app.services.lyrics_retiming import shown_lyrics_key

    synced = cast(Optional[str], song.synced_lyrics)
    song_id = cast(str, song.id)
    if not synced or not synced.strip():
        raise LineFixError("This song has no timed lyrics to fix", "invalid")
    shown_lines = fix_lines(old_text)
    if not shown_lines or len(shown_lines) > MAX_OLD_LINES:
        raise LineFixError(
            f"Fix from one to {MAX_OLD_LINES} lines at a time", "invalid"
        )
    typed = fix_lines(new_text)
    if not typed:
        raise LineFixError("Type the words of the line", "invalid")
    if len(typed) > MAX_NEW_LINES:
        raise LineFixError(f"That's more than {MAX_NEW_LINES} lines", "invalid")
    if any(len(line) > MAX_LINE_LENGTH for line in typed):
        raise LineFixError(f"A line is at most {MAX_LINE_LENGTH} characters", "invalid")

    start = find_shown_block(synced, line_start=line_start, lines=shown_lines)
    if start is None:
        raise LineFixError(
            "The lyrics changed since these lines were shown. Try again.", "stale"
        )
    current = synced_line_texts(synced)
    shown = current[start : start + len(shown_lines)]
    if _same(shown, typed):
        raise LineFixError("That's what the lines already say", "invalid")

    top, bottom = _trim(shown, typed)
    edit = Block(start + top, len(shown) - top - bottom)
    edit_from = shown[top : len(shown) - bottom]
    edit_to = typed[top : len(typed) - bottom]

    # Fixes on lines this edit touches merge with it into one row.
    repo = LyricsLineFixRepository(db)
    # Anchored: a fix whose own lines are gone must not be taken for these
    # lines' fix just because they read the same words.
    overlapping: list[tuple[LyricsLineFix, Block]] = []
    for existing in repo.for_song(song_id):
        block = locate_fix(synced, existing, anchored=True)
        if block is not None and block.start < edit.end and edit.start < block.end:
            overlapping.append((existing, block))
    overlapping.sort(key=lambda item: item[1].start)
    union_start = min([edit.start] + [block.start for _, block in overlapping])
    union_end = max([edit.end] + [block.end for _, block in overlapping])

    # The stretch as it read before anyone fixed it, and as it reads now.
    first: list[str] = []
    position = union_start
    for existing, block in overlapping:
        first.extend(current[position : block.start])
        first.extend(fix_lines(existing.old_text))
        position = block.end
    first.extend(current[position:union_end])
    after = current[union_start : edit.start] + edit_to + current[edit.end : union_end]

    words_key = shown_lyrics_key(synced, cast(Optional[str], song.plain_lyrics))
    aligned_at = _word_timing_aligned_at(song)
    words, timing = _set_block(
        song, edit, from_lines=edit_from, to_lines=edit_to, line_start=line_start
    )
    new_synced = cast(str, song.synced_lyrics)
    now = datetime.now(timezone.utc)

    fix: Optional[LyricsLineFix] = None
    keep = overlapping[0][0] if overlapping else None
    for existing, _ in overlapping[1:]:
        repo.delete(existing)
    if _same(first, after):
        if keep is not None:
            repo.delete(keep)
    else:
        top, bottom = _trim(first, after)
        first_lines = [clean_line_text(t) for t in first[top : len(first) - bottom]]
        fixed_lines = [clean_line_text(t) for t in after[top : len(after) - bottom]]
        fix_block = Block(union_start + top, len(fixed_lines))
        anchor = anchor_for_block(
            new_synced, fix_block, reads=[first_lines, fixed_lines]
        )
        fix_start = synced_line_starts(new_synced)[fix_block.start]
        fields = {
            "old_text": join_lines(first_lines),
            "new_text": join_lines(fixed_lines),
            "line_start": fix_start,
            "prev_text": anchor.prev_text,
            "next_text": anchor.next_text,
            "occurrence": anchor.occurrence,
            "words_key": words_key,
            "word_timing_aligned_at": aligned_at,
            "fixed_by": fixed_by,
            "user_id": user_id,
            "updated_at": now,
        }
        if keep is not None:
            for name, value in fields.items():
                setattr(keep, name, value)
            fix = keep
        else:
            fix = repo.add(LyricsLineFix(song_id=song_id, created_at=now, **fields))
        fix.align_status = _STATUS_AFTER_EDIT[words]
        fix.aligned_at = None
    db.commit()
    if fix is not None:
        db.refresh(fix)
    logger.info(
        "Lyrics lines %s-%s of song %s fixed by %s (%d line(s) now)%s",
        edit.start,
        edit.end - 1,
        song_id,
        fixed_by,
        len(edit_to),
        " (fix removed: back to its first text)" if fix is None else "",
    )
    return fix, LineEdit(
        song_id=song_id,
        first_line=edit.start,
        lines=list(edit_to),
        words=words,
        spans=timing.changed,
        follow_lines=timing.follow_lines,
        timing_aligned_at=aligned_at,
    )


def undo_line_fix(db: Session, fix: LyricsLineFix) -> Optional[LineEdit]:
    """Remove a fix, putting its first lines back when the lyrics still show the fix.

    A lost fix, or one whose lines have since been changed by hand, is only
    removed. Returns what changed on screen, or None when nothing did.
    """
    song: Optional[DbSong] = fix.song
    edit: Optional[LineEdit] = None
    synced = cast(Optional[str], song.synced_lyrics) if song else None
    if song is not None and synced and fix_is_shown(synced, fix):
        block = locate_fix(synced, fix)
        assert block is not None  # fix_is_shown found it
        old_lines = fix_lines(fix.old_text)
        aligned_at = _word_timing_aligned_at(song)
        words, timing = _set_block(
            song,
            block,
            from_lines=fix_lines(fix.new_text),
            to_lines=old_lines,
            line_start=fix.line_start,
        )
        edit = LineEdit(
            song_id=cast(str, song.id),
            first_line=block.start,
            lines=old_lines,
            words=words,
            spans=timing.changed,
            follow_lines=timing.follow_lines,
            timing_aligned_at=aligned_at,
        )
    LyricsLineFixRepository(db).delete(fix)
    db.commit()
    logger.info(
        "Lyrics line fix %s on song %s undone (lines restored: %s)",
        fix.id,
        fix.song_id,
        edit is not None,
    )
    return edit


def queue_line_timing(
    edit: LineEdit, *, fix: Optional[LyricsLineFix] = None
) -> Optional[str]:
    """Time the edit's new words, when the song has vocals to listen to.

    Returns the Celery task id, or None when nothing was queued: no word
    needs new timing, or there are no vocals (the caller then marks the fix
    "no_timing").
    """
    from app.jobs.celery_app import celery
    from app.jobs.lyrics_dispatch import LYRICS_QUEUE
    from app.services.file_service import FileService

    if (
        not edit.needs_timing
        or not FileService().get_vocals_path(edit.song_id, ".mp3").exists()
    ):
        return None
    task = celery.send_task(
        "align_lyrics_words",
        args=[
            edit.song_id,
            edit.first_line,
            edit.lines,
            [list(span) for span in edit.spans],
            edit.follow_lines,
            edit.timing_aligned_at,
        ],
        kwargs={
            "fix_id": fix.id if fix is not None else None,
            "fix_text": fix.new_text if fix is not None else None,
        },
        queue=LYRICS_QUEUE,
    )
    return task.id
