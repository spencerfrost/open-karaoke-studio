"""Whether a song's lyrics are an AI transcript of the recording.

`Song.lyrics_from_transcript` is set when the ASR fallback writes a transcript
as the lyrics, and cleared when real lyrics replace it or a person saves a
whole edit or paste. Re-timing the same stored text (a `db:*` source), a single
line fix, a section-break or offset apply and the long-line split keep it.
"""

from typing import Any


def mark_lyrics_transcript(song: Any) -> None:
    """The song's lyrics are now an AI transcript."""
    song.lyrics_from_transcript = True


def mark_lyrics_not_transcript(song: Any) -> None:
    """The song's lyrics now come from a lyrics site or a person."""
    song.lyrics_from_transcript = False


def mark_lyrics_from_source(song: Any, source: str) -> None:
    """Lyrics stored from a candidate `source` replace a transcript unless the
    candidate is the song's own stored text (`db:*`), only re-timed. A
    transcript kept as a lyrics option (`transcript:<id>`) is still one."""
    if source.startswith("transcript:"):
        mark_lyrics_transcript(song)
    elif not source.startswith("db:"):
        mark_lyrics_not_transcript(song)
