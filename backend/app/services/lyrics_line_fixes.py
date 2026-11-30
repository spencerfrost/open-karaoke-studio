"""Lyrics line fixes: a person's correction of a few lines in a row, kept over every later job.

A fix is stored as a row (`lyrics_line_fixes`), not only as an edit to the LRC.
Every path that stores lyrics runs the text through `apply_line_fixes` first,
so a re-time, a new fetch or a re-alignment puts the fixed text back on its
lines instead of losing it.

A fix is a block: N lines in a row as they read before (`old_text`) and the M
lines they read now (`new_text`), each "\\n"-joined. Fixing one line's words is
1 -> 1; splitting a line is 1 -> 2, joining two is 2 -> 1, and moving a word
to the next line is 2 -> 2.

Finding the lines again
-----------------------
Line numbers and timestamps both move: re-timing rewrites every timestamp,
break formatting inserts blank lines, a fetched LRC may have a line more or
less. So a fix remembers what is stable about its block:

- its lines before and after the fix (sung lines in a row reading either,
  line for line, are a candidate),
- the sung lines either side of the block,
- which of the candidates it was, counting from the start of the song,
- the LRC time of its first line, as the last tie-break.

Candidates are ranked by neighbours matched, then place among candidates, then
closeness in time. A fix with no candidate is "lost": nothing is changed, and
the admin lists it.

Words on a line are compared without case or punctuation (as lyrics words
keys are), so a fix that only changes punctuation or case still finds its line.

Timing
------
Times belong to words, not lines. When a block's text changes, its old words
and its new words are compared as one run, line breaks left out
(`retime_block`): a word that is still there keeps its own times, whichever
line it is on now; new words take the time of the words they replaced, and
only they are listened to again (`span_window` gives each run of them its
stretch of audio). A line starts when its first word does, unless that word
began the same line before, which keeps the line's LRC time.
"""

from __future__ import annotations

import difflib
import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Mapping, Optional, Protocol, Sequence

from app.services.lyrics_analysis import (
    LRC_LINE_PATTERN,
    parse_lrc_lines,
    word_tokens,
)

# A line's text is at most this long; anything longer is not one line.
MAX_LINE_LENGTH = 300
# The editor shows a line and the sung lines either side of it.
MAX_OLD_LINES = 3
# What those lines may become: each of them split in two.
MAX_NEW_LINES = 6

# How close a line's timestamp must be to the one the screen sent, in seconds.
_TIMESTAMP_TOLERANCE = 0.011
# Window edges for words with no word before or after them, in seconds.
_NO_PREVIOUS_LEAD = 5.0
_NO_NEXT_TAIL = 10.0
_MIN_WINDOW = 0.5
# How far before the words' current start their window may open, and how far
# past their current end it may run, in seconds. Opened right at a long gap,
# the aligner stretches a first word back over the silence (or a last word on
# into it).
_OWN_START_LEAD = 1.0
_OWN_END_TAIL = 2.0
# Without word timing, a block's last line is taken to last this long when no
# LRC line follows it, in seconds.
_LAST_LINE_ESTIMATE = 3.0
# Words typed where nothing was sung get at least this long between them.
_MIN_INSERT_SPAN = 0.3
# Lines whose start is worked out are kept at least this far apart, in seconds.
_LINE_GAP = 0.01


class LineFixLike(Protocol):
    """What matching needs from a fix: the model row or a plain stand-in."""

    old_text: str
    new_text: str
    line_start: Optional[float]
    prev_text: Optional[str]
    next_text: Optional[str]
    occurrence: int


@dataclass
class LineAnchor:
    """Where a block sits, as a new fix records it."""

    prev_text: Optional[str]
    next_text: Optional[str]
    occurrence: int


@dataclass(frozen=True)
class Block:
    """Lines `start` .. `start + length - 1` of a lyrics text."""

    start: int
    length: int

    @property
    def end(self) -> int:
        """The position after the block's last line."""
        return self.start + self.length


@dataclass
class _Line:
    """One line of a lyrics text, in the order it appears."""

    text: str
    timestamp: Optional[float]


def line_key(text: Optional[str]) -> str:
    """A line's words for comparing: lowercase, no punctuation, single spaces."""
    return " ".join(word_tokens(text)) if text else ""


def clean_line_text(text: str) -> str:
    """What a person typed, as one stored line: trimmed, inner spaces collapsed."""
    return " ".join(text.split())


def fix_lines(text: Optional[str]) -> list[str]:
    """A fix text's lines, cleaned, empty lines left out."""
    if not text:
        return []
    return [
        line for line in (clean_line_text(raw) for raw in text.splitlines()) if line
    ]


def join_lines(lines: Sequence[str]) -> str:
    """Lines as a fix stores them."""
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Lines of a lyrics text
# ---------------------------------------------------------------------------


def _synced_lines(content: str) -> list[_Line]:
    """LRC lines, positioned as word timings' `line_index` counts them."""
    return [_Line(line["text"], line["timestamp"]) for line in parse_lrc_lines(content)]


def _plain_lines(content: str) -> list[_Line]:
    return [_Line(text.strip(), None) for text in content.splitlines()]


def _lines(content: str, source_type: Literal["plain", "synced"]) -> list[_Line]:
    return _synced_lines(content) if source_type == "synced" else _plain_lines(content)


def synced_line_texts(content: str) -> list[str]:
    """Every LRC line's text, positioned as word timings count lines."""
    return [line.text for line in _synced_lines(content)]


def synced_line_starts(content: str) -> list[float]:
    """Every LRC line's time in seconds, positioned as word timings count lines."""
    return [line["timestamp"] for line in parse_lrc_lines(content)]


def _neighbour_index(lines: Sequence[_Line], index: int, step: int) -> Optional[int]:
    """The nearest sung line before (step -1) or after (step 1) `index`."""
    i = index + step
    while 0 <= i < len(lines):
        if line_key(lines[i].text):
            return i
        i += step
    return None


def _neighbour_keys(lines: Sequence[_Line], block: Block) -> tuple[str, str]:
    """The words of the sung lines before and after `block` ("" if none)."""
    prev_index = _neighbour_index(lines, block.start, -1)
    next_index = _neighbour_index(lines, block.end - 1, 1)
    return (
        line_key(lines[prev_index].text) if prev_index is not None else "",
        line_key(lines[next_index].text) if next_index is not None else "",
    )


def _block_keys(lines: Sequence[_Line], start: int, length: int) -> Optional[list[str]]:
    """The words of each line in the block, or None when one isn't a sung line."""
    if start < 0 or start + length > len(lines):
        return None
    keys = [line_key(line.text) for line in lines[start : start + length]]
    return None if any(not key for key in keys) else keys


def _candidates(lines: Sequence[_Line], shapes: Sequence[Sequence[str]]) -> list[Block]:
    """Blocks of sung lines in a row reading one of `shapes` (lines' words), line for line."""
    found: set[Block] = set()
    for keys in shapes:
        wanted = list(keys)
        if not wanted or not all(wanted):
            continue
        for start in range(len(lines) - len(wanted) + 1):
            if _block_keys(lines, start, len(wanted)) == wanted:
                found.add(Block(start, len(wanted)))
    return sorted(found, key=lambda block: (block.start, block.length))


def _shapes(*texts: Sequence[str]) -> list[list[str]]:
    return [[line_key(line) for line in lines] for lines in texts]


# ---------------------------------------------------------------------------
# Finding a block
# ---------------------------------------------------------------------------


def find_shown_block(
    content: str, *, line_start: float, lines: Sequence[str]
) -> Optional[int]:
    """Where the LRC lines the screen showed are, if they're still there.

    The first line was shown at `line_start`; the block is `lines` in a row.
    Returns the first line's position as word timings count lines.
    """
    wanted = [clean_line_text(text) for text in lines]
    if not wanted:
        return None
    parsed = _synced_lines(content)
    for index, line in enumerate(parsed):
        if line.timestamp is None or abs(line.timestamp - line_start) > (
            _TIMESTAMP_TOLERANCE
        ):
            continue
        block = parsed[index : index + len(wanted)]
        if len(block) == len(wanted) and all(
            clean_line_text(shown.text) == text for shown, text in zip(block, wanted)
        ):
            return index
    return None


def anchor_for_block(
    content: str, block: Block, *, reads: Sequence[Sequence[str]]
) -> LineAnchor:
    """What a fix on synced `block` remembers about where it is.

    `reads` are the fix's line lists, old and new: every block reading either
    is counted for its place, the same way matching counts them later.
    """
    lines = _synced_lines(content)
    current = [line.text for line in lines[block.start : block.end]]
    candidates = _candidates(lines, _shapes(current, *reads))
    prev_index = _neighbour_index(lines, block.start, -1)
    next_index = _neighbour_index(lines, block.end - 1, 1)
    return LineAnchor(
        prev_text=lines[prev_index].text if prev_index is not None else None,
        next_text=lines[next_index].text if next_index is not None else None,
        occurrence=candidates.index(block) if block in candidates else 0,
    )


def _locate(
    lines: Sequence[_Line], fix: LineFixLike, *, anchored: bool = False
) -> Optional[Block]:
    """The best candidate block for `fix`.

    With `anchored`, the best candidate only counts when something besides
    its words ties it to the fix: a neighbour that matches, or the same LRC
    time. Without that, lines that merely read the same are not the fix's.
    """
    candidates = _candidates(
        lines, _shapes(fix_lines(fix.old_text), fix_lines(fix.new_text))
    )
    if not candidates:
        return None
    want_prev, want_next = line_key(fix.prev_text), line_key(fix.next_text)

    def rank(position: int) -> tuple[int, int, float]:
        block = candidates[position]
        prev_key, next_key = _neighbour_keys(lines, block)
        neighbours = int(prev_key == want_prev) + int(next_key == want_next)
        same_place = int(position == fix.occurrence)
        timestamp = lines[block.start].timestamp
        distance = (
            abs(timestamp - fix.line_start)
            if timestamp is not None and fix.line_start is not None
            else 0.0
        )
        return (neighbours, same_place, -distance)

    best = max(range(len(candidates)), key=rank)
    if anchored:
        timestamp = lines[candidates[best].start].timestamp
        same_time = (
            timestamp is not None
            and fix.line_start is not None
            and abs(timestamp - fix.line_start) <= _TIMESTAMP_TOLERANCE
        )
        if not rank(best)[0] and not same_time:
            return None
    return candidates[best]


def locate_fix(
    content: Optional[str],
    fix: LineFixLike,
    source_type: Literal["plain", "synced"] = "synced",
    *,
    anchored: bool = False,
) -> Optional[Block]:
    """The lines `fix` belongs on in `content`, or None when it's lost.

    `anchored` asks for more than matching words (see `_locate`).
    """
    if not content or not content.strip():
        return None
    return _locate(_lines(content, source_type), fix, anchored=anchored)


def _block_shows(lines: Sequence[_Line], block: Block, wanted: Sequence[str]) -> bool:
    return block.length == len(wanted) and all(
        clean_line_text(line.text) == text
        for line, text in zip(lines[block.start : block.end], wanted)
    )


def fixes_shown(content: Optional[str], fixes: Sequence[LineFixLike]) -> list[bool]:
    """For each fix, whether the synced lyrics show its new lines where it belongs.

    The lyrics are parsed once for all of them.
    """
    if not content or not content.strip():
        return [False] * len(fixes)
    lines = _synced_lines(content)
    shown = []
    for fix in fixes:
        block = _locate(lines, fix)
        shown.append(
            block is not None and _block_shows(lines, block, fix_lines(fix.new_text))
        )
    return shown


def fix_is_shown(content: Optional[str], fix: LineFixLike) -> bool:
    """Whether the synced lyrics show the fixed lines where the fix belongs."""
    return fixes_shown(content, [fix])[0]


# ---------------------------------------------------------------------------
# Rewriting a block
# ---------------------------------------------------------------------------


def format_lrc_timestamp(seconds: float) -> str:
    total_centiseconds = max(0, int(round(seconds * 100)))
    minutes, centiseconds = divmod(total_centiseconds, 6000)
    secs, centis = divmod(centiseconds, 100)
    return f"[{minutes:02d}:{secs:02d}.{centis:02d}]"


def _replace_synced_block(
    content: str,
    block: Block,
    new_lines: Sequence[str],
    timestamps: Optional[Sequence[float]],
) -> str:
    """LRC `block` rewritten as `new_lines`.

    A line keeps the raw stamp of the old line at its place when its time is
    that line's (or no times are given); others get `timestamps`.
    """
    raw_lines = content.strip().splitlines()
    parsed = parse_lrc_lines(content)
    old = parsed[block.start : block.end]
    if timestamps is None and len(new_lines) != len(old):
        raise ValueError("New lines in a different number need their timestamps")

    rewritten: list[str] = []
    for position, text in enumerate(new_lines):
        stamp: Optional[str] = None
        if position < len(old):
            stripped = raw_lines[old[position]["line_index"]].strip()
            match = LRC_LINE_PATTERN.match(stripped)
            keeps_time = timestamps is None or (
                abs(timestamps[position] - old[position]["timestamp"]) < 0.005
            )
            if match is not None and keeps_time:
                stamp = stripped[: match.start(4)]
        if stamp is None:
            assert timestamps is not None
            stamp = format_lrc_timestamp(timestamps[position])
        rewritten.append(stamp + text)

    first_raw = old[0]["line_index"]
    last_raw = old[-1]["line_index"]
    taken = {line["line_index"] for line in old}
    # Raw lines inside the block that aren't LRC lines (none in practice) stay.
    kept = [
        raw_lines[raw]
        for raw in range(first_raw, last_raw + 1)
        if raw not in taken and raw_lines[raw].strip()
    ]
    raw_lines[first_raw : last_raw + 1] = rewritten + kept
    return "\n".join(raw_lines)


def replace_block(
    content: str,
    block: Block,
    new_lines: Sequence[str],
    source_type: Literal["plain", "synced"],
    timestamps: Optional[Sequence[float]] = None,
) -> str:
    """`content` with `block` reading `new_lines` (LRC lines at `timestamps`)."""
    if source_type == "synced":
        return _replace_synced_block(content, block, new_lines, timestamps)
    raw_lines = content.splitlines()
    raw_lines[block.start : block.end] = list(new_lines)
    return "\n".join(raw_lines)


def _block_bounds(starts: Sequence[float], block: Block) -> tuple[float, float]:
    """The times the block's lines must stay between: the LRC lines either side."""
    low = starts[block.start - 1] + _LINE_GAP if block.start > 0 else 0.0
    high = starts[block.end] - _LINE_GAP if block.end < len(starts) else float("inf")
    return low, high


def keep_lines_in_order(
    starts: Sequence[float], bounds: tuple[float, float]
) -> list[float]:
    """Line times inside `bounds`, each after the one before."""
    low, high = bounds
    ordered: list[float] = []
    for start in starts:
        value = min(max(start, low), high)
        if ordered:
            value = max(value, ordered[-1] + _LINE_GAP)
        ordered.append(round(value, 3))
    return ordered


@dataclass
class BlockTiming:
    """A block's new words on the timing its old words had."""

    # The new words, in order, each with the `line_index` of its new line.
    words: list[dict[str, Any]]
    # When each new line starts, in seconds.
    line_starts: list[float]
    # Runs of words nobody heard sung, as (first, count) over the block's
    # words: they need timing again.
    changed: list[tuple[int, int]] = field(default_factory=list)
    # New lines (counting from the block's first) that start when their first
    # word does, so move when that word is timed again.
    follow_lines: list[int] = field(default_factory=list)


def estimate_block_words(content: str, block: Block) -> list[dict[str, Any]]:
    """The block's words spread over its LRC lines, for a song without word timing.

    Each line's words share the time from the line's start to the next LRC
    line's (or a few seconds, after the last line). Score 0: nobody heard them.
    """
    starts = synced_line_starts(content)
    texts = synced_line_texts(content)
    words: list[dict[str, Any]] = []
    for index in range(block.start, block.end):
        tokens = texts[index].split()
        if not tokens:
            continue
        start = starts[index]
        end = (
            starts[index + 1]
            if index + 1 < len(starts)
            else start + _LAST_LINE_ESTIMATE
        )
        step = max(end - start, _MIN_INSERT_SPAN) / len(tokens)
        words.extend(
            {
                "word": token,
                "start": round(start + i * step, 3),
                "end": round(start + (i + 1) * step, 3),
                "score": 0.0,
                "line_index": index,
            }
            for i, token in enumerate(tokens)
        )
    return words


def _spread(
    tokens: Sequence[tuple[int, str]], start: float, end: float
) -> list[dict[str, Any]]:
    step = max(end - start, 0.0) / len(tokens)
    return [
        {
            "word": token,
            "start": round(start + i * step, 3),
            "end": round(start + (i + 1) * step, 3),
            "score": 0.0,
            "line_index": line,
        }
        for i, (line, token) in enumerate(tokens)
    ]


def _runs(flags: Sequence[bool]) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    for position, flag in enumerate(flags):
        if not flag:
            continue
        if runs and runs[-1][0] + runs[-1][1] == position:
            runs[-1] = (runs[-1][0], runs[-1][1] + 1)
        else:
            runs.append((position, 1))
    return runs


def retime_block(
    old_words: Sequence[Mapping[str, Any]],
    old_line_starts: Sequence[float],
    new_lines: Sequence[str],
    *,
    first_line: int,
    bounds: tuple[float, float],
    heard: bool = True,
) -> BlockTiming:
    """The block's new lines' words, on the times its old words had.

    `old_words` are the block's words in order, each with the absolute
    `line_index` of its old line (the first old line is `first_line`).
    Compared as one run of words, line breaks left out: a word that is still
    there keeps its times, whichever line it is on now; replaced words' time
    is shared by the words that replace them; typed-in words share the gap
    they were typed into. Only those count as changed, unless `heard` is
    False (the old times are an estimate), when every word does.

    A new line keeps an old line's LRC time when its first word was the first
    word of that old line still there (words before it on that line were
    deleted, not moved). Every other line starts when its first word does.
    """
    tokens = [
        (first_line + j, token)
        for j, line in enumerate(new_lines)
        for token in line.split()
    ]
    old_keys = [line_key(str(word.get("word", ""))) for word in old_words]
    new_keys = [line_key(token) for _, token in tokens]

    words: list[dict[str, Any]] = []
    changed: list[bool] = []
    # For each new word, the old word it stands on (kept or first replaced).
    anchors: list[Optional[int]] = []
    consumed: set[int] = set()
    matcher = difflib.SequenceMatcher(None, old_keys, new_keys, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "delete":
            continue
        run = tokens[j1:j2]
        if tag == "equal":
            for offset, (line, token) in enumerate(run):
                old = old_words[i1 + offset]
                words.append(
                    {
                        "word": token,
                        "start": old["start"],
                        "end": old["end"],
                        "score": old.get("score", 0.0),
                        "line_index": line,
                    }
                )
                changed.append(not heard)
                anchors.append(i1 + offset)
            consumed.update(range(i1, i2))
            continue
        if tag == "replace":
            start = float(old_words[i1]["start"])
            end = float(old_words[i2 - 1]["end"])
            consumed.update(range(i1, i2))
            anchors.extend([i1] + [None] * (len(run) - 1))
        else:  # insert
            prev_end = float(old_words[i1 - 1]["end"]) if i1 > 0 else None
            next_start = float(old_words[i1]["start"]) if i1 < len(old_words) else None
            least = _MIN_INSERT_SPAN * len(run)
            if prev_end is None and next_start is None:
                start = old_line_starts[0] if old_line_starts else bounds[0]
                end = start + least
            elif prev_end is None:
                assert next_start is not None
                start, end = max(next_start - least, 0.0), next_start
            elif next_start is None or next_start - prev_end < least:
                start, end = prev_end, prev_end + least
            else:
                start, end = prev_end, next_start
            anchors.extend([None] * len(run))
        words.extend(_spread(run, start, end))
        changed.extend([True] * len(run))

    old_line_of = [int(word["line_index"]) - first_line for word in old_words]
    first_of_old_line: dict[int, int] = {}
    for position, old_line in enumerate(old_line_of):
        first_of_old_line.setdefault(old_line, position)

    starts: list[float] = []
    follow_lines: list[int] = []
    position = 0
    for j, line in enumerate(new_lines):
        count = len(line.split())
        anchor = anchors[position] if count else None
        kept_line: Optional[int] = None
        if anchor is not None:
            # The old line this one starts on keeps its time when every word
            # of it before this one was deleted, not moved elsewhere.
            owner = old_line_of[anchor]
            if all(
                earlier not in consumed
                for earlier in range(first_of_old_line[owner], anchor)
            ):
                kept_line = owner
        if kept_line is not None and 0 <= kept_line < len(old_line_starts):
            starts.append(old_line_starts[kept_line])
        else:
            starts.append(float(words[position]["start"]) if count else bounds[0])
            follow_lines.append(j)
        position += count

    return BlockTiming(
        words=words,
        line_starts=keep_lines_in_order(starts, bounds),
        changed=_runs(changed),
        follow_lines=follow_lines,
    )


def retime_synced_block(
    content: str,
    block: Block,
    new_lines: Sequence[str],
    old_words: Optional[Sequence[Mapping[str, Any]]] = None,
) -> tuple[str, BlockTiming]:
    """`content` with `block` rewritten as `new_lines`, each line at its new time.

    `old_words` are the block's stored timed words; without any, the words'
    times are estimated from the LRC lines and count as unheard.
    """
    heard = bool(old_words)
    words = list(old_words) if old_words else estimate_block_words(content, block)
    starts = synced_line_starts(content)
    timing = retime_block(
        words,
        starts[block.start : block.end],
        new_lines,
        first_line=block.start,
        bounds=_block_bounds(starts, block),
        heard=heard,
    )
    return (
        replace_block(content, block, new_lines, "synced", timing.line_starts),
        timing,
    )


def apply_line_fixes(
    content: Optional[str],
    fixes: Iterable[LineFixLike],
    source_type: Literal["plain", "synced"] = "synced",
) -> Optional[str]:
    """`content` with every fix's lines where they belong, oldest fix first.

    Returns `content` itself (the same object) when nothing changes. Lost
    fixes change nothing. Lyrics stored this way are timed as a whole song
    afterwards, so a line a fix adds starts at an estimate until then.
    """
    if not content or not content.strip():
        return content
    result = content
    for fix in fixes:
        lines = _lines(result, source_type)
        block = _locate(lines, fix)
        if block is None:
            continue
        new_lines = fix_lines(fix.new_text)
        if [line.text for line in lines[block.start : block.end]] == new_lines:
            continue
        if source_type == "synced":
            result, _ = retime_synced_block(result, block, new_lines)
        else:
            result = replace_block(result, block, new_lines, "plain")
    return result


# ---------------------------------------------------------------------------
# Word timing
# ---------------------------------------------------------------------------


def block_words(payload: Mapping[str, Any], block: Block) -> list[dict[str, Any]]:
    """The stored words on the block's lines, in order."""
    return [
        word
        for word in payload.get("words", [])
        if block.start <= int(word.get("line_index", -1)) < block.end
    ]


def block_word_positions(payload: Mapping[str, Any], block: Block) -> list[int]:
    """Where the block's words are in the payload's word list."""
    return [
        position
        for position, word in enumerate(payload.get("words", []))
        if block.start <= int(word.get("line_index", -1)) < block.end
    ]


def replace_block_words(
    payload: dict[str, Any],
    block: Block,
    new_length: int,
    new_words: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """The word-timing payload with `block`'s words replaced by `new_words`.

    The block is `new_length` lines now, so every later word's `line_index`
    moves by the difference. Words stay in line order (the order the token
    walk expects), and the breaks, counts and mean score are worked out again
    from the new words.
    """
    from app.services.lyrics_alignment import _build_instrumental_intervals

    shift = new_length - block.length
    before: list[dict[str, Any]] = []
    after: list[dict[str, Any]] = []
    for word in payload.get("words", []):
        index = int(word.get("line_index", -1))
        if index < block.start:
            before.append(word)
        elif index >= block.end:
            after.append({**word, "line_index": index + shift})
    added = [dict(word) for word in new_words]
    # sorted() is stable, so each line's words keep their order.
    words = sorted(before + added + after, key=lambda w: w["line_index"])
    mean_score = (
        round(sum(w.get("score", 0.0) for w in words) / len(words), 3) if words else 0.0
    )
    return {
        **payload,
        "words": words,
        "instrumental_intervals": _build_instrumental_intervals(words),  # type: ignore[arg-type]
        "word_count": len(words),
        "mean_score": mean_score,
    }


def span_window(
    words: Sequence[Mapping[str, Any]],
    first: int,
    last: int,
    song_duration: Optional[float] = None,
) -> tuple[float, float]:
    """Where words `first` .. `last` (of the song's word list) may be sung.

    From the end of the word before to the start of the word after, but
    never more than a second before the words' current start or a couple of
    seconds past their current end: a window opened right at a long gap lets
    the aligner stretch a first word back over the silence. With no word
    before, it opens a few seconds early; with none after, it runs on a few
    seconds (never past the song).
    """
    own_start = float(words[first]["start"])
    own_end = float(words[last]["end"])
    if first > 0:
        start = max(float(words[first - 1]["end"]), own_start - _OWN_START_LEAD)
    else:
        start = max(0.0, own_start - _NO_PREVIOUS_LEAD)
    if last + 1 < len(words):
        end = min(float(words[last + 1]["start"]), own_end + _OWN_END_TAIL)
    else:
        end = own_end + _NO_NEXT_TAIL
        if song_duration:
            end = min(end, song_duration)
    if end - start < _MIN_WINDOW:
        end = start + _MIN_WINDOW
    return round(start, 3), round(end, 3)


def read_word_payload(raw: Optional[str]) -> Optional[dict[str, Any]]:
    """The stored word-timing JSON, or None when there's none or it's unreadable."""
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("words"), list):
        return None
    return payload


@dataclass
class LineFixSnapshot:
    """A fix's matching fields on their own: a row read out of the database
    for use after its session is closed, or a stand-in for an edit being made."""

    old_text: str
    new_text: str
    line_start: Optional[float]
    prev_text: Optional[str]
    next_text: Optional[str]
    occurrence: int
    id: Optional[int] = None


def snapshot_fix(fix: LineFixLike, fix_id: int) -> LineFixSnapshot:
    return LineFixSnapshot(
        id=fix_id,
        old_text=fix.old_text,
        new_text=fix.new_text,
        line_start=fix.line_start,
        prev_text=fix.prev_text,
        next_text=fix.next_text,
        occurrence=fix.occurrence,
    )


def apply_fixes_to_attempts(
    attempts: Sequence[dict[str, Any]],
    fixes: Sequence[LineFixLike],
    rejected_keys: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Alignment candidates with every fix on its lines.

    A candidate whose fixed words were reported as wrong is dropped, and
    candidates that read the same once fixed are kept once.
    """
    if not fixes:
        return list(attempts)
    from app.services.lyrics_retiming import lyrics_words_key

    rejected = set(rejected_keys)
    fixed: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for attempt in attempts:
        source_type = attempt["source_type"]
        content = apply_line_fixes(attempt["content"], fixes, source_type)
        if content is not attempt["content"]:
            if content and lyrics_words_key(content, source_type) in rejected:
                continue
            attempt = {**attempt, "content": content}
        key = (source_type, attempt["content"])
        if key in seen:
            continue
        seen.add(key)
        fixed.append(attempt)
    return fixed
