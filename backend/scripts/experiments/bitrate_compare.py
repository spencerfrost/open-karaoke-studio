"""
Can anyone hear the difference between 128k and 320k stems?

Separates each song once with the production three-track engine, keeps each
stem's WAV, and encodes it as MP3 at 128k and 320k with the engine's own
encoder (three_track._export_mp3). Each MP3 is decoded back to FLAC (ffmpeg
trims the encoder delay), so the three versions of a stem line up to the
sample and differ only in what the MP3 encode threw away. The song's library
files and its database row are left alone.

Run from backend/ with the venv:

    python scripts/experiments/bitrate_compare.py <song_id> [<song_id> ...] [--redo]

Results go to the bitrate compare folder (gitignored); a song already done is
skipped unless --redo. The admin Compare bitrates page plays them.
"""

import argparse
import json
import logging
import shutil
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import soundfile as sf  # noqa: E402

from app.config import get_config  # noqa: E402
from app.db.database import get_db_session  # noqa: E402
from app.repositories.song_repository import SongRepository  # noqa: E402
from app.services.bitrate_compare import (  # noqa: E402
    RESULTS_DIR,
    STEMS,
    sample_name,
)
from app.services.separation_engines import three_track  # noqa: E402

logger = logging.getLogger("bitrate_compare")

BITRATES_KBPS = (128, 320)


def to_flac(source: Path, flac_path: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(source),
            "-c:a",
            "flac",
            "-sample_fmt",
            "s16",
            str(flac_path),
        ],
        check=True,
    )


def make_samples(song_id: str, redo: bool) -> None:
    out_dir = RESULTS_DIR / song_id
    if (out_dir / "meta.json").is_file() and not redo:
        logger.info("%s: already done", song_id)
        return

    with get_db_session() as session:
        song = SongRepository(session).fetch(song_id)
        if song is None:
            raise SystemExit(f"No song {song_id}")
        meta = {"id": song_id, "title": song.title, "artist": song.artist}

    original = Path(get_config().BASE_LIBRARY_DIR) / song_id / "original.mp3"
    if not original.is_file():
        raise SystemExit(f"{song_id}: no original.mp3")

    shutil.rmtree(out_dir, ignore_errors=True)
    work = out_dir / ".work"
    wavs = work / "wavs"
    wavs.mkdir(parents=True)

    # The engine hands each finished stem WAV to _export_mp3 just before its
    # temp folder is deleted; keep a copy instead of encoding it.
    def keep_wav(wav_path: Path, mp3_path: Path, bitrate: str) -> None:
        shutil.copyfile(wav_path, wavs / f"{mp3_path.stem}.wav")

    encode = three_track._export_mp3
    three_track._export_mp3 = keep_wav
    try:
        logger.info("%s: separating %s - %s", song_id, meta["artist"], meta["title"])
        ok = three_track.separate_with_three_track(
            original, work, status_callback=lambda message: logger.debug(message)
        )
    finally:
        three_track._export_mp3 = encode
    if not ok:
        raise SystemExit(f"{song_id}: separation failed")

    for stem in STEMS:
        wav = wavs / f"{stem}.wav"
        to_flac(wav, out_dir / sample_name(stem, "lossless"))
        for kbps in BITRATES_KBPS:
            mp3 = work / f"{stem}.{kbps}.mp3"
            encode(wav, mp3, f"{kbps}k")
            to_flac(mp3, out_dir / sample_name(stem, str(kbps)))

    lengths = {path.name: sf.info(str(path)).frames for path in out_dir.glob("*.flac")}
    if len(set(lengths.values())) != 1:
        raise SystemExit(f"{song_id}: versions differ in length: {lengths}")
    meta["duration"] = sf.info(
        str(out_dir / sample_name("instrumental", "lossless"))
    ).duration

    shutil.rmtree(work)
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    logger.info("%s: done", song_id)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("song_ids", nargs="+")
    parser.add_argument("--redo", action="store_true", help="make samples again")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    for song_id in args.song_ids:
        make_samples(song_id, args.redo)


if __name__ == "__main__":
    main()
