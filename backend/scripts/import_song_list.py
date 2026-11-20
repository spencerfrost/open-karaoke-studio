#!/usr/bin/env python3
"""
Add a list of songs from a CSV to the library, through the running API.

Each row is searched on YouTube Music and the first result that is the same
song by the same artist is added, exactly as the add-song screen does it: the
song is created and its download + processing job is queued on Celery. Songs
already in the library are skipped; a song whose only copy failed is restarted.

A result counts as the song when:
- its title has the same song key as the row's (featured credits, bracketed
  notes and " - Remastered" style suffixes ignored),
- one of its artists is the row's artist, or one of the names in it
  ("Lady Gaga & Bruno Mars", "Mark Ronson ft. Amy Winehouse"),
- it isn't a live, acoustic, remix, demo or unplugged take, or an extended,
  long, re-recorded or mixed cut, that the row didn't ask for.

Rows with no such result are reported and left out, never guessed.

The CSV needs Song_Title and Artist columns; other columns are ignored. A
bracketed note on the artist, like "Idina Menzel (Frozen)", is ignored too.

Usage (from backend/ with the venv active, API running):
    python scripts/import_song_list.py ../popular_karaoke_songs_starter_pack.csv --dry-run
    python scripts/import_song_list.py ../popular_karaoke_songs_starter_pack.csv
    python scripts/import_song_list.py songs.csv --api http://127.0.0.1:5124 --report out.csv

Signs in with --username (default $ADMIN_USERNAME) and $ADMIN_PASSWORD, or
asks for the password.
"""

import argparse
import csv
import getpass
import importlib.util
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import httpx

# song_titles is stdlib-only. Loaded from its file, since importing it through
# the app package would import the whole FastAPI app.
_spec = importlib.util.spec_from_file_location(
    "song_titles", Path(__file__).resolve().parent.parent / "app/utils/song_titles.py"
)
assert _spec is not None and _spec.loader is not None
song_titles = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(song_titles)

# The search route allows 30 a minute per address
SEARCH_INTERVAL_SECONDS = 2.1
RATE_LIMIT_WAIT_SECONDS = 60
MAX_RATE_LIMIT_RETRIES = 3

_BRACKETED = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")
_BRACKETS = re.compile(r"[\(\)\[\]]")
# A title's notes: "(Extended Version)", "[Long Version]", " - Classic Version"
_NOTES = re.compile(r"[\(\[]([^\)\]]*)[\)\]]|\s[-–—]\s(.*)$")
# Where a credit line splits into names: "A & B", "A ft. B", "A feat. B", "A, B"
_NAME_SEPARATORS = re.compile(
    r"\s*(?:&|,|\bft\.?|\bfeat\.?|\bfeaturing\b|\band\b)\s*", re.IGNORECASE
)

# Phrases in a title's notes that make a recording a poor karaoke pick beyond
# song_titles' strict markers: extended and long cuts, re-recordings ("Classic
# Version"), DJ mixes, covers. Phrases, not words: Rocket Man's note is
# "(I Think It's Going To Be A Long, Long Time)".
UNWANTED_NOTES = re.compile(
    r"\b(extended|long version|long mix|classic version|re ?recorded|rerecorded|"
    r"mix|megamix|club|dub|instrumental|karaoke|cover|tribute|sped up|slowed|"
    r"reprise)\b"
)


def notes(title: str) -> List[str]:
    """A title's bracketed notes and dash suffix, normalized."""
    return [
        song_titles.normalize(bracketed or suffix)
        for bracketed, suffix in _NOTES.findall(title or "")
    ]


def unwanted_cut(result_title: str, title: str) -> bool:
    """Whether the result's notes name a cut the row's title doesn't ask for."""
    asked = " ".join(notes(title))
    return any(
        m.group(1) not in asked
        for note in notes(result_title)
        for m in UNWANTED_NOTES.finditer(note)
    )


def artist_keys(artist: str) -> set[str]:
    """The keys of an artist credit and of each name in it, spaces dropped.

    The whole credit stays in, so a band like "Earth, Wind & Fire" or
    "Katrina & The Waves" still matches as itself, and "Prince & The
    Revolution" also matches "Prince". Without spaces, "M.C. Hammer" is
    "MC Hammer".
    """
    artist = _BRACKETED.sub("", artist).strip()
    names = [artist] + _NAME_SEPARATORS.split(artist)
    keys = {song_titles.artist_key(n).replace(" ", "") for n in names if n}
    return keys - {""}


def same_title(result_title: str, title: str) -> bool:
    """Same song key, or the same words once brackets are dropped: the row
    may leave out brackets the result has ("Signed, Sealed, Delivered I'm
    Yours" for "... (I'm Yours)")."""
    if song_titles.song_key(result_title) == song_titles.song_key(title):
        return True
    return song_titles.song_key(
        _BRACKETS.sub("", result_title)
    ) == song_titles.song_key(_BRACKETS.sub("", title))


def is_the_song(result: Dict[str, Any], title: str, row_keys: set[str]) -> bool:
    """Whether a search result is the row's song by the row's artist."""
    result_title = result.get("title") or ""
    if not same_title(result_title, title):
        return False

    unasked = (
        song_titles.version_markers(result_title) & song_titles.STRICT_MARKERS
    ) - song_titles.version_markers(title)
    if unasked:
        return False
    if unwanted_cut(result_title, title):
        return False

    result_keys = set().union(
        *(artist_keys(a["name"]) for a in result.get("artists") or [])
    )
    return bool(result_keys & row_keys)


class Api:
    def __init__(self, base_url: str):
        self.client = httpx.Client(base_url=base_url.rstrip("/"), timeout=60)

    def sign_in(self, username: str, password: str) -> None:
        response = self.client.post(
            "/api/users/login", json={"username": username, "password": password}
        )
        if response.status_code != 200:
            sys.exit(f"Sign-in failed ({response.status_code}): {response.text}")
        self.client.headers["Authorization"] = f"Bearer {response.json()['token']}"

    def _send(self, method: str, url: str, **kwargs) -> httpx.Response:
        """Send a request, waiting out the rate limit when it's hit."""
        for _ in range(MAX_RATE_LIMIT_RETRIES):
            response = self.client.request(method, url, **kwargs)
            if response.status_code != 429:
                return response
            wait = int(response.headers.get("Retry-After") or RATE_LIMIT_WAIT_SECONDS)
            print(f"    rate limited, waiting {wait} s")
            time.sleep(wait)
        return self.client.request(method, url, **kwargs)

    def search(self, query: str) -> List[Dict[str, Any]]:
        """Song results, best match first."""
        response = self._send(
            "GET", "/api/youtube-music/search", params={"q": query, "limit": 20}
        )
        response.raise_for_status()
        body = response.json()
        best = [body["bestMatch"]] if body.get("bestMatch") else []
        return best + body.get("otherVersions", []) + body.get("otherSongs", [])

    def add(self, song: Dict[str, Any]) -> httpx.Response:
        return self._send(
            "POST",
            "/api/songs/from-youtube",
            json={
                "video_id": song["videoId"],
                "title": song["title"],
                "artists": [
                    {"name": a["name"], "id": a.get("id")} for a in song["artists"]
                ],
                "album": song.get("album"),
                "duration": song.get("durationSeconds"),
                "source": "youtube_music",
            },
        )


def read_rows(path: Path) -> List[Dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = {"Song_Title", "Artist"} - set(reader.fieldnames or [])
        if missing:
            sys.exit(f"{path} has no {', '.join(sorted(missing))} column")
        return [r for r in reader if r["Song_Title"].strip() and r["Artist"].strip()]


def import_row(api: Api, row: Dict[str, str], dry_run: bool) -> Dict[str, Any]:
    """Search for one row and add its song. Returns the report line."""
    title, artist = row["Song_Title"].strip(), row["Artist"].strip()
    report: Dict[str, Any] = {"Song_Title": title, "Artist": artist}

    query = f"{title} {_BRACKETED.sub('', artist).strip()}"
    try:
        results = api.search(query)
    except httpx.HTTPError as e:
        return {**report, "outcome": "search failed", "detail": str(e)}

    keys = artist_keys(artist)
    match = next((r for r in results if is_the_song(r, title, keys)), None)
    if match is None:
        top = results[0] if results else None
        detail = (
            f"top result: {top['title']} - {top.get('artist')}" if top else "no results"
        )
        return {**report, "outcome": "no match", "detail": detail}

    report.update(
        matched_title=match["title"],
        matched_artist=match.get("artist"),
        album=match.get("album"),
        video_id=match["videoId"],
    )

    library = match.get("library")
    if library and library["status"] != "failed":
        return {**report, "outcome": "already in library", "song_id": library["songId"]}
    if dry_run:
        outcome = "would restart failed copy" if library else "would add"
        return {**report, "outcome": outcome}

    response = api.add(match)
    if response.status_code == 409:
        return {
            **report,
            "outcome": "already in library",
            "detail": response.json().get("detail"),
        }
    if response.status_code != 202:
        return {
            **report,
            "outcome": "add failed",
            "detail": f"{response.status_code}: {response.text}",
        }
    body = response.json()
    return {
        **report,
        "outcome": "restarted failed copy" if body["restarted"] else "added",
        "song_id": body["songId"],
        "job_id": body["jobId"],
    }


REPORT_COLUMNS = [
    "Song_Title",
    "Artist",
    "outcome",
    "matched_title",
    "matched_artist",
    "album",
    "video_id",
    "song_id",
    "job_id",
    "detail",
]


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("csv", type=Path, help="CSV with Song_Title and Artist columns")
    parser.add_argument(
        "--api", default="http://localhost:5123", help="API base URL (default: dev)"
    )
    parser.add_argument("--username", default=os.environ.get("ADMIN_USERNAME"))
    parser.add_argument(
        "--dry-run", action="store_true", help="Search and show matches, add nothing"
    )
    parser.add_argument("--limit", type=int, help="Only the first N rows")
    parser.add_argument("--report", type=Path, help="Write one CSV line per row here")
    args = parser.parse_args()

    rows = read_rows(args.csv)[: args.limit]
    # Opened up front, so a bad path fails before anything is added, and
    # written row by row, so an interrupted run still says what it did
    report_file = (
        args.report.open("w", newline="", encoding="utf-8") if args.report else None
    )
    report = (
        csv.DictWriter(report_file, fieldnames=REPORT_COLUMNS) if report_file else None
    )
    if report:
        report.writeheader()
    username = args.username or input("Username: ")
    password = os.environ.get("ADMIN_PASSWORD") or getpass.getpass(
        f"Password for {username}: "
    )

    api = Api(args.api)
    api.sign_in(username, password)
    print(
        f"{'Dry run: ' if args.dry_run else ''}{len(rows)} songs against {args.api}\n"
    )

    lines = []
    for i, row in enumerate(rows, 1):
        if i > 1:
            time.sleep(SEARCH_INTERVAL_SECONDS)
        line = import_row(api, row, args.dry_run)
        lines.append(line)
        found = (
            f" -> {line['matched_title']} - {line['matched_artist']}"
            if line.get("matched_title")
            else ""
        )
        detail = f" ({line['detail']})" if line.get("detail") and not found else ""
        print(
            f"[{i}/{len(rows)}] {line['outcome']:<24} {line['Song_Title']} - {line['Artist']}{found}{detail}",
            flush=True,
        )
        if report and report_file:
            report.writerow(line)
            report_file.flush()

    if report_file:
        report_file.close()

    counts: Dict[str, int] = {}
    for line in lines:
        counts[line["outcome"]] = counts.get(line["outcome"], 0) + 1
    print("\n" + ", ".join(f"{n} {outcome}" for outcome, n in counts.items()))

    left_out = [
        l for l in lines if l["outcome"] in ("no match", "search failed", "add failed")
    ]
    if left_out:
        print("\nLeft out (add these by hand from the add-song screen):")
        for line in left_out:
            print(
                f"  {line['Song_Title']} - {line['Artist']}: {line['outcome']}, {line.get('detail', '')}"
            )
    if args.report:
        print(f"\nReport: {args.report}")


if __name__ == "__main__":
    main()
