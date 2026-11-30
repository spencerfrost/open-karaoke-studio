"""
Stem bitrates, compared by ear on the admin Compare bitrates page.

The experiment script (backend/scripts/experiments/bitrate_compare.py)
separates a song once, keeps each stem's WAV, and encodes it as MP3 at 128k
and 320k with the pipeline's own encoder. Each MP3 is decoded back to FLAC, so
the page gets three versions of every stem that line up to the sample and
differ only in what the MP3 encode threw away:

    <song_id>/meta.json                 {"id", "title", "artist", "duration"},
                                        written last: a folder without it is unfinished
    <song_id>/<stem>.<version>.flac     stem: instrumental, vocals, backing_vocals
                                        version: 128, 320, lossless
    trials.json                         written here: one entry per blind guess

The folder is gitignored, so samples exist only on the machine that made them.
"""

import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_BACKEND_DIR = Path(__file__).resolve().parents[2]
RESULTS_DIR = Path(
    os.environ.get(
        "BITRATE_COMPARE_DIR",
        _BACKEND_DIR / "scripts" / "experiments" / "bitrate_compare" / "results",
    )
)

STEMS = ("instrumental", "vocals", "backing_vocals")
VERSIONS = ("128", "320", "lossless")
# A blind guess at which of A and B is the 320k one, as the page judged it.
ANSWERS = ("right", "wrong", "cant_tell")

_SONG_ID = re.compile(r"^[0-9a-f-]{36}$")
_TRIALS_FILE = "trials.json"


class NotFound(Exception):
    pass


class BadTrial(Exception):
    pass


def sample_name(stem: str, version: str) -> str:
    return f"{stem}.{version}.flac"


def _song_dir(song_id: str) -> Path:
    """A finished song folder; never a path outside RESULTS_DIR."""
    if not _SONG_ID.match(song_id):
        raise NotFound(f"No samples for song {song_id}")
    path = RESULTS_DIR / song_id
    if not (path / "meta.json").is_file():
        raise NotFound(f"No samples for song {song_id}")
    return path


def _read_trials() -> list[dict[str, Any]]:
    try:
        with (RESULTS_DIR / _TRIALS_FILE).open(encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def _tally(trials: list[dict[str, Any]]) -> dict[str, int]:
    counts = Counter(trial["answer"] for trial in trials)
    return {answer: counts.get(answer, 0) for answer in ANSWERS}


def list_songs() -> dict[str, Any]:
    """Every finished song with the stems it has, plus the blind guesses so
    far: overall, per stem and per song."""
    trials = _read_trials()
    songs = []
    if RESULTS_DIR.is_dir():
        for path in sorted(RESULTS_DIR.iterdir()):
            meta_path = path / "meta.json"
            if not (_SONG_ID.match(path.name) and meta_path.is_file()):
                continue
            with meta_path.open(encoding="utf-8") as f:
                meta = json.load(f)
            stems = [
                stem
                for stem in STEMS
                if all((path / sample_name(stem, v)).is_file() for v in VERSIONS)
            ]
            songs.append(
                {
                    "songId": path.name,
                    "title": meta.get("title") or path.name,
                    "artist": meta.get("artist") or "",
                    "duration": meta.get("duration") or 0,
                    "stems": stems,
                    "trials": _tally([t for t in trials if t["songId"] == path.name]),
                }
            )
    songs.sort(key=lambda song: (song["artist"].lower(), song["title"].lower()))
    return {
        "songs": songs,
        "trials": _tally(trials),
        "trialsByStem": {
            stem: _tally([t for t in trials if t["stem"] == stem]) for stem in STEMS
        },
    }


def sample_path(song_id: str, stem: str, version: str) -> Path:
    if stem not in STEMS or version not in VERSIONS:
        raise NotFound(f"No {stem} {version} sample")
    path = _song_dir(song_id) / sample_name(stem, version)
    if not path.is_file():
        raise NotFound(f"No {stem} {version} sample for song {song_id}")
    return path


def save_trial(song_id: str, stem: str, answer: str, at_seconds: float) -> None:
    """Add one blind guess. The page knows which of A and B was 320k, so it
    sends whether the guess was right."""
    _song_dir(song_id)
    if stem not in STEMS:
        raise BadTrial(f"Unknown stem: {stem}")
    if answer not in ANSWERS:
        raise BadTrial(f"Unknown answer: {answer}")
    trials = _read_trials()
    trials.append(
        {
            "songId": song_id,
            "stem": stem,
            "answer": answer,
            "atSeconds": round(float(at_seconds), 2),
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    )
    path = RESULTS_DIR / _TRIALS_FILE
    part = path.with_name(f".{_TRIALS_FILE}.part")
    part.write_text(json.dumps(trials, indent=1), encoding="utf-8")
    os.replace(part, path)
