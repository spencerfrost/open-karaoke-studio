"""
Finding every copy of a song's lyrics.

Each source is asked on its own and in parallel, and everything that comes
back is kept as an option (db model LyricsOption): the one shown is chosen
from the evidence (services/lyrics_confidence.py), and people can switch to
another while the song plays.

- YouTube Music is looked up by the song's own video, so its lyrics belong to
  the recording we downloaded, not to whatever a title search finds. Its copy
  comes from LyricFind or Musixmatch.
- LRCLIB: every result, each with the track length it lists.
- syncedlyrics: one call per provider (Musixmatch, NetEase, Megalobiz synced;
  Genius plain), since one call stops at the first provider that answers.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError, as_completed
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any, Callable, Literal, Optional

from app.services.lyrics_analysis import LRC_LINE_PATTERN
from app.services.lyrics_timing import log_lyrics_event

logger = logging.getLogger(__name__)

OptionKind = Literal["synced", "plain"]

# Sources in the order they win when two return the exact same text.
SOURCE_ORDER = (
    "person",
    "youtube_music",
    "lrclib",
    "musixmatch",
    "stored",
    "netease",
    "megalobiz",
    "genius",
    "transcript",
)

SOURCE_LABELS = {
    "youtube_music": "YouTube Music",
    "lrclib": "LRCLIB",
    "musixmatch": "Musixmatch",
    "netease": "NetEase",
    "megalobiz": "Megalobiz",
    "genius": "Genius",
    "stored": "Saved lyrics",
    "transcript": "Written by AI",
    "person": "Added by someone",
}

# Sources that search by title and artist, asked again when those change.
TITLE_SEARCH_SOURCES = ("lrclib", "musixmatch", "netease", "megalobiz", "genius")

# How long the whole search may take; a provider still busy after that is
# left out of this search.
SEARCH_TIMEOUT_SECONDS = 25.0
# LRCLIB can return dozens of results for a common title; more than this many
# of one kind are near-certain repeats or other versions.
MAX_LRCLIB_RESULTS = 8

SYNCEDLYRICS_PROVIDERS: tuple[tuple[str, str, OptionKind], ...] = (
    ("musixmatch", "Musixmatch", "synced"),
    ("netease", "NetEase", "synced"),
    ("megalobiz", "Megalobiz", "synced"),
    ("genius", "Genius", "plain"),
)


@dataclass
class FoundOption:
    source: str
    kind: OptionKind
    content: str
    provider: Optional[str] = None
    listed_duration: Optional[float] = None
    matched_video: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class SongSearch:
    """What a search needs to know about the song."""

    song_id: str
    title: str
    artist: str
    album: Optional[str] = None
    video_id: Optional[str] = None


def source_rank(source: str) -> int:
    try:
        return SOURCE_ORDER.index(source)
    except ValueError:
        return len(SOURCE_ORDER)


# --- cleaning ---------------------------------------------------------------

# Credit lines some providers put at the top of the lyrics, e.g. NetEase's
# "作词 : Zach Gill/...". Matched against a line's text (LRC time removed).
_CREDIT_LINE = re.compile(
    r"^\s*(?:"
    r"(?:作词|作曲|编曲|作詞|編曲|词|曲|制作人|製作人|监制|監製|混音|录音|錄音|和声|和聲"
    r"|吉他|贝斯|鼓|键盘|弦乐|母带|出品|发行|OP|SP|ISRC|Lyricist|Composer|Arranger"
    r"|Producer|Lyrics|Music)\s*[:：]"
    r"|(?:written|lyrics|music|words|composed|produced|arranged)"
    r"(?:\s+(?:and|&)\s+\w+)?\s+by\b"
    r")",
    re.IGNORECASE,
)


def is_credit_line(text: str) -> bool:
    return bool(_CREDIT_LINE.match(text))


def clean_synced(content: str) -> str:
    """LRC lines only, credit lines and metadata tags ([ar:], [ti:]) dropped."""
    lines: list[str] = []
    for raw in content.strip().splitlines():
        line = raw.strip()
        match = LRC_LINE_PATTERN.match(line)
        if not match:
            continue
        if is_credit_line(match.group(4)):
            continue
        lines.append(line)
    return "\n".join(lines)


def clean_plain(content: str) -> str:
    lines = [line.rstrip() for line in content.strip().splitlines()]
    lines = [line for line in lines if not is_credit_line(line)]
    return "\n".join(lines).strip()


def clean_option(option: FoundOption) -> Optional[FoundOption]:
    """The option with its text cleaned, or None when nothing is left."""
    content = (
        clean_synced(option.content)
        if option.kind == "synced"
        else clean_plain(option.content)
    )
    if option.kind == "synced" and not any(
        (m := LRC_LINE_PATTERN.match(line)) and m.group(4).strip()
        for line in content.splitlines()
    ):
        return None
    if not content.strip():
        return None
    option.content = content
    return option


def _format_lrc_time(seconds: float) -> str:
    minutes, rest = divmod(max(0.0, seconds), 60)
    return f"[{int(minutes):02d}:{rest:05.2f}]"


def _parse_length(value: Any) -> Optional[float]:
    """ "4:11" or "1:02:03" in seconds."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parts = [int(p) for p in value.split(":")]
    except ValueError:
        return None
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + part
    return float(seconds)


# --- sources ----------------------------------------------------------------


def _youtube_music() -> Any:
    from ytmusicapi import YTMusic

    return YTMusic()


def search_youtube_music(video_id: str) -> list[FoundOption]:
    """The lyrics YouTube Music shows for this video, timed when it has times."""
    ytmusic = _youtube_music()
    watch = ytmusic.get_watch_playlist(video_id, limit=1)
    browse_id = watch.get("lyrics")
    if not browse_id:
        return []
    tracks = watch.get("tracks") or []
    listed_duration = _parse_length(tracks[0].get("length")) if tracks else None

    result = ytmusic.get_lyrics(browse_id, timestamps=True)
    if not result or not result.get("lyrics"):
        return []
    provider = (result.get("source") or "").replace("Source:", "").strip() or None
    lyrics = result["lyrics"]
    if result.get("hasTimestamps") and isinstance(lyrics, list):
        content = "\n".join(
            f"{_format_lrc_time(line.start_time / 1000)}{line.text.strip()}"
            for line in lyrics
        )
        kind: OptionKind = "synced"
    elif isinstance(lyrics, str):
        content = lyrics
        kind = "plain"
    else:
        return []
    return [
        FoundOption(
            source="youtube_music",
            kind=kind,
            content=content,
            provider=provider,
            listed_duration=listed_duration,
            matched_video=True,
        )
    ]


def search_lrclib(song: SongSearch) -> list[FoundOption]:
    from app.services.lyrics_service import LyricsService

    params = {"track_name": song.title, "artist_name": song.artist}
    if song.album:
        params["album_name"] = song.album
    results = LyricsService().search_lyrics_structured(params)
    if not results and song.album:
        # An album name that doesn't match LRCLIB's hides every result.
        params.pop("album_name")
        results = LyricsService().search_lyrics_structured(params)

    found: list[FoundOption] = []
    synced_count = plain_count = 0
    for result in results:
        if result.get("instrumental"):
            continue
        duration = result.get("duration")
        listed = float(duration) if isinstance(duration, (int, float)) else None
        provider = str(result["id"]) if result.get("id") is not None else None
        if result.get("syncedLyrics") and synced_count < MAX_LRCLIB_RESULTS:
            synced_count += 1
            found.append(
                FoundOption(
                    "lrclib", "synced", result["syncedLyrics"], provider, listed
                )
            )
        elif result.get("plainLyrics") and plain_count < MAX_LRCLIB_RESULTS:
            plain_count += 1
            found.append(
                FoundOption("lrclib", "plain", result["plainLyrics"], provider, listed)
            )
    return found


def search_syncedlyrics_provider(
    song: SongSearch, source: str, provider_name: str, kind: OptionKind
) -> list[FoundOption]:
    import syncedlyrics

    query = f"{song.title} {song.artist}".strip()
    text = syncedlyrics.search(
        query,
        providers=[provider_name],
        synced_only=kind == "synced",
        plain_only=kind == "plain",
    )
    if not text:
        return []
    return [FoundOption(source, kind, text)]


def _searches(
    song: SongSearch, sources: Optional[tuple[str, ...]]
) -> dict[str, Callable[[], list[FoundOption]]]:
    def wanted(source: str) -> bool:
        return sources is None or source in sources

    searches: dict[str, Callable[[], list[FoundOption]]] = {}
    if song.video_id and wanted("youtube_music"):
        video_id = song.video_id
        searches["youtube_music"] = lambda: search_youtube_music(video_id)
    if song.title and song.artist:
        if wanted("lrclib"):
            searches["lrclib"] = lambda: search_lrclib(song)
        for source, provider_name, kind in SYNCEDLYRICS_PROVIDERS:
            if wanted(source):
                searches[source] = (
                    lambda s=source, p=provider_name, k=kind: search_syncedlyrics_provider(
                        song, s, p, k
                    )
                )
    return searches


def find_options(
    song: SongSearch, sources: Optional[tuple[str, ...]] = None
) -> list[FoundOption]:
    """Ask every source (or just `sources`) and return what they found, cleaned.

    A source that fails or is too slow is logged and left out; the others
    still count. Exact repeats of one text keep the higher source.
    """
    searches = _searches(song, sources)
    found: list[FoundOption] = []
    if not searches:
        return found

    started = perf_counter()
    pool = ThreadPoolExecutor(max_workers=len(searches))
    futures = {pool.submit(search): source for source, search in searches.items()}
    try:
        for future in as_completed(futures, timeout=SEARCH_TIMEOUT_SECONDS):
            source = futures[future]
            try:
                results = future.result()
            except Exception as exc:
                log_lyrics_event(
                    song.song_id,
                    "lyrics_remote_fetch_failed",
                    provider=source,
                    exc_type=type(exc).__name__,
                )
                logger.warning(
                    "Lyrics search on %s failed for song %s",
                    source,
                    song.song_id,
                    exc_info=True,
                )
                continue
            log_lyrics_event(
                song.song_id,
                "lyrics_remote_fetch_finished",
                provider=source,
                result_count=len(results),
                elapsed_ms=round((perf_counter() - started) * 1000, 1),
            )
            found.extend(results)
    except TimeoutError:
        slow = [source for future, source in futures.items() if not future.done()]
        log_lyrics_event(song.song_id, "lyrics_remote_fetch_timeout", providers=slow)
        logger.warning(
            "Lyrics search for song %s gave up waiting for %s", song.song_id, slow
        )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return dedupe_options(
        [cleaned for option in found if (cleaned := clean_option(option))]
    )


def dedupe_options(options: list[FoundOption]) -> list[FoundOption]:
    """One option per exact text and kind, from the highest source."""
    best: dict[tuple[str, str], FoundOption] = {}
    for option in sorted(options, key=lambda o: source_rank(o.source)):
        best.setdefault((option.kind, option.content), option)
    return list(best.values())
