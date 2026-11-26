"""Tests for re-downloading songs whose audio came out of a 360p video file."""

import json
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from app.db.models import KaraokeQueueItem, KaraokeSession
from app.jobs.audio_source_tasks import (
    STAGING_DIR_NAME,
    song_is_in_a_queue,
    upgrade_song_audio_source,
)
from app.jobs.batch_tasks import batch_upgrade_audio_source
from app.services.batch_jobs import select_ids
from app.services.processing_versions import AUDIO_SOURCE_VERSION
from app.services.youtube_service import is_audio_only_download
from app.utils.clock import utc_now

VIDEO_INFO = {"format_id": "18", "vcodec": "avc1.42001E", "acodec": "mp4a.40.2"}
AUDIO_INFO = {"format_id": "251", "vcodec": "none", "acodec": "opus"}


def _song_files(song_dir, *, backing=True, info=VIDEO_INFO):
    song_dir.mkdir(parents=True, exist_ok=True)
    names = ["original.mp3", "vocals.mp3", "instrumental.mp3"]
    if backing:
        names.append("backing_vocals.mp3")
    for name in names:
        (song_dir / name).write_text(f"old {name}")
    (song_dir / "original.info.json").write_text(json.dumps(info))


def _fake_download(audio_only=True, duration=213):
    def download(video_id, song_id=None, into=None, **_):
        assert into is not None
        (into / "original.mp3").write_text("new original.mp3")
        info = AUDIO_INFO if audio_only else VIDEO_INFO
        (into / "original.info.json").write_text(json.dumps(info))
        return song_id, {"audio_only": audio_only, "duration": duration}

    return download


def _fake_separation(stems=("vocals.mp3", "instrumental.mp3", "backing_vocals.mp3")):
    def separate(engine_type, input_path, song_dir, **_):
        for name in stems:
            (song_dir / name).write_text(f"new {name}")
        return True, engine_type

    return separate


@pytest.fixture
def pipeline():
    """Mock what the task calls out to: YouTube, separation, the GPU, Celery."""
    with (
        patch("librosa.get_duration", return_value=160.1),
        patch("app.services.youtube_service.YouTubeService") as youtube,
        patch("app.jobs.separation.run_separation_with_fallback") as separate,
        patch(
            "app.services.gpu_memory.track_gpu_memory",
            side_effect=lambda *a, **k: nullcontext(),
        ),
        patch("app.jobs.audio_source_tasks.send_song_step") as steps,
    ):
        youtube.return_value.download_video.side_effect = _fake_download()
        separate.side_effect = _fake_separation()
        yield {"youtube": youtube, "separate": separate, "steps": steps}


def _queue_song(db, song_id, *, is_active=True):
    db.add(
        KaraokeSession(
            session_id="AAAA",
            display_code="AAAA",
            host_device_id="rest_aaaa",
            host_user_id=1,
            expires_at=utc_now() + timedelta(hours=8),
            is_active=is_active,
        )
    )
    db.add(
        KaraokeQueueItem(
            singer_name="Sam", song_id=song_id, position=1, session_id="AAAA"
        )
    )
    db.commit()


class TestIsAudioOnlyDownload:
    def test_audio_only_streams(self):
        assert is_audio_only_download(AUDIO_INFO)
        assert is_audio_only_download({"format_id": "234", "vcodec": "none"})

    def test_video_files_and_unknown_info(self):
        assert not is_audio_only_download(VIDEO_INFO)
        assert not is_audio_only_download({"format_id": "18"})


class TestUpgradeSongAudioSource:
    def test_replaces_audio_and_stems_and_keeps_lyrics(
        self, add_song, fetch_song, library, pipeline
    ):
        add_song("s1", video_id="vid1", synced_lyrics="[00:01.00]Hi")
        _song_files(library / "s1")

        assert upgrade_song_audio_source("s1") == "upgraded"

        song_dir = library / "s1"
        for name in (
            "original.mp3",
            "vocals.mp3",
            "instrumental.mp3",
            "backing_vocals.mp3",
        ):
            assert (song_dir / name).read_text() == f"new {name}"
        assert json.loads((song_dir / "original.info.json").read_text()) == AUDIO_INFO
        assert not (song_dir / STAGING_DIR_NAME).exists()

        song = fetch_song("s1")
        assert song.audio_source_version == AUDIO_SOURCE_VERSION
        assert song.engine_type == "three_track"
        assert song.duration == 160.1
        assert song.synced_lyrics == "[00:01.00]Hi"
        sent = {c.args[0] for c in pipeline["steps"].call_args_list}
        assert sent == {"loudness", "singing_map"}

        separation = pipeline["separate"].call_args.kwargs
        assert separation["song_dir"] == song_dir / STAGING_DIR_NAME
        assert separation["input_path"] == song_dir / STAGING_DIR_NAME / "original.mp3"

    def test_a_stem_the_new_separation_lacks_is_removed(
        self, add_song, library, pipeline
    ):
        add_song("s1", video_id="vid1")
        _song_files(library / "s1")
        pipeline["separate"].side_effect = _fake_separation(
            stems=("vocals.mp3", "instrumental.mp3")
        )

        assert upgrade_song_audio_source("s1") == "upgraded"
        assert not (library / "s1" / "backing_vocals.mp3").exists()

    def test_no_audio_only_stream_changes_nothing(
        self, add_song, fetch_song, library, pipeline
    ):
        add_song("s1", video_id="vid1")
        _song_files(library / "s1")
        pipeline["youtube"].return_value.download_video.side_effect = _fake_download(
            audio_only=False
        )

        assert upgrade_song_audio_source("s1") == "no_audio_only"

        assert (library / "s1" / "original.mp3").read_text() == "old original.mp3"
        assert not (library / "s1" / STAGING_DIR_NAME).exists()
        assert fetch_song("s1").audio_source_version is None
        pipeline["separate"].assert_not_called()

    def test_failed_separation_keeps_the_old_files(
        self, add_song, fetch_song, library, pipeline
    ):
        add_song("s1", video_id="vid1")
        _song_files(library / "s1")
        pipeline["separate"].side_effect = None
        pipeline["separate"].return_value = (False, "demucs")

        with pytest.raises(RuntimeError):
            upgrade_song_audio_source("s1")

        for name in ("original.mp3", "vocals.mp3", "backing_vocals.mp3"):
            assert (library / "s1" / name).read_text() == f"old {name}"
        assert not (library / "s1" / STAGING_DIR_NAME).exists()
        assert fetch_song("s1").audio_source_version is None

    def test_a_queued_song_is_left_alone(self, add_song, db, library, pipeline):
        add_song("s1", video_id="vid1")
        _song_files(library / "s1")
        _queue_song(db, "s1")

        assert upgrade_song_audio_source("s1") == "in_queue"
        pipeline["youtube"].return_value.download_video.assert_not_called()

    def test_not_a_youtube_song(self, add_song, library, pipeline):
        add_song("s1", video_id=None)
        assert upgrade_song_audio_source("s1") == "no_video"


class TestSongIsInAQueue:
    def test_active_session_only(self, add_song, db):
        add_song("s1")
        add_song("s2")
        _queue_song(db, "s1", is_active=False)

        assert not song_is_in_a_queue("s1")
        assert not song_is_in_a_queue("s2")

    def test_queued_in_an_active_session(self, add_song, db):
        add_song("s1")
        _queue_song(db, "s1")
        assert song_is_in_a_queue("s1")


class TestBatchUpgradeAudioSource:
    def test_selects_youtube_songs_behind(self, add_song, db):
        add_song("video", video_id="v1")
        add_song("done", video_id="v2", audio_source_version=AUDIO_SOURCE_VERSION)
        add_song("upload", video_id=None)

        assert select_ids(db, "audio_source", "missing") == ["video"]

    def test_marks_audio_only_downloads_and_sends_the_rest(
        self, add_song, fetch_song, library
    ):
        add_song("audio", video_id="v1")
        add_song("video", video_id="v2")
        add_song("no-info", video_id="v3")
        _song_files(library / "audio", info=AUDIO_INFO)
        _song_files(library / "video", info=VIDEO_INFO)

        with patch(
            "app.jobs.batch_tasks._upgrade_on_audio_worker", return_value="upgraded"
        ) as upgrade:
            result = batch_upgrade_audio_source(mode="missing")

        assert sorted(c.args[0] for c in upgrade.call_args_list) == [
            "no-info",
            "video",
        ]
        assert fetch_song("audio").audio_source_version == AUDIO_SOURCE_VERSION
        assert result == {"processed": 3, "already_audio_only": 1, "upgraded": 2}

    def test_a_failing_song_counts_as_an_error(self, add_song, library):
        add_song("video", video_id="v2")
        with patch(
            "app.jobs.batch_tasks._upgrade_on_audio_worker",
            side_effect=RuntimeError("boom"),
        ):
            result = batch_upgrade_audio_source(mode="missing")
        assert result == {"processed": 1, "error": 1}


class TestDownloadVideoFallback:
    """YouTube can list an audio-only stream and then refuse it (HTTP 403)."""

    def _download(self, tmp_path, steps):
        """Each call to yt-dlp takes the next step: an error to raise, or a
        function that writes the file and returns the info."""
        from app.services.youtube_service import YouTubeService

        steps = iter(steps)

        def next_step(opts, url):
            step = next(steps)
            if isinstance(step, Exception):
                raise step
            return step(opts, url)

        with patch.object(
            YouTubeService, "_download_with", side_effect=next_step
        ) as download:
            _, details = YouTubeService(file_service=object()).download_video(
                "vid1", song_id="s1", into=tmp_path
            )
        return download, details

    @staticmethod
    def _writes(info):
        def write(opts, url):
            (Path(opts["outtmpl"]).parent / "original.mp3").write_text("audio")
            return {**info, "duration": 200}

        return write

    def test_a_refused_audio_only_stream_falls_back_to_the_video_file(self, tmp_path):
        from yt_dlp.utils import DownloadError

        (tmp_path / "original.webm.part").write_text("half")
        download, details = self._download(
            tmp_path, [DownloadError("HTTP Error 403"), self._writes(VIDEO_INFO)]
        )

        formats = [c.args[0]["format"] for c in download.call_args_list]
        assert formats == ["bestaudio/best", "best"]
        assert details["audio_only"] is False
        assert not (tmp_path / "original.webm.part").exists()

    def test_audio_only_download(self, tmp_path):
        download, details = self._download(tmp_path, [self._writes(AUDIO_INFO)])

        assert download.call_count == 1
        assert details["audio_only"] is True
