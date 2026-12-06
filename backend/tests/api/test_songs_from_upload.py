"""POST /api/songs/from-upload: add a song from an uploaded MP3 (admin only)."""

from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.api.dependencies import get_current_user
from app.db.database import SessionLocal
from app.db.models import DbSong, JobStep
from app.db.models.user import User
from app.jobs.celery_app import celery
from app.repositories import JobRepository
from app.services.file_service import FileService

FORM = {"title": "Our Song", "artist": "The Garage Band"}


def _file(name="our-song.mp3", data=b"ID3 fake mp3"):
    return {"audio_file": (name, BytesIO(data), "audio/mpeg")}


@pytest.fixture
def as_user(fastapi_app):
    """Sign the request in as an admin, or as a non-admin with as_user(False)."""

    def sign_in(is_admin=True):
        user = MagicMock(spec=User)
        user.id = 1
        user.username = "admin" if is_admin else "guest"
        user.is_admin = is_admin
        fastapi_app.dependency_overrides[get_current_user] = lambda: user

    sign_in()
    yield sign_in
    fastapi_app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture(autouse=True)
def task_id():
    """The queued task's id; the global Celery mock's would be a MagicMock."""
    celery.send_task.return_value.id = "task-1"


@pytest.fixture
def broadcast():
    with patch("app.api.songs.broadcast_job_created", new_callable=AsyncMock) as mock:
        yield mock


def _songs():
    with SessionLocal() as session:
        return [
            (s.id, s.title, s.artist, s.status, s.source, s.video_id)
            for s in session.query(DbSong).all()
        ]


def _add_song(**fields):
    with SessionLocal() as session:
        session.add(DbSong(id=fields.pop("id"), **fields))
        session.commit()


class TestAddSongFromUpload:
    def test_creates_the_song_saves_the_file_and_queues_separation(
        self, client, as_user, broadcast
    ):
        response = client.post("/api/songs/from-upload", data=FORM, files=_file())

        assert response.status_code == 202
        data = response.json()
        assert data["restarted"] is False

        [(song_id, title, artist, _, source, video_id)] = _songs()
        assert song_id == data["songId"]
        assert (title, artist, source, video_id) == (
            "Our Song",
            "The Garage Band",
            "upload",
            None,
        )

        saved = FileService().get_song_directory(song_id) / "original.mp3"
        assert saved.read_bytes() == b"ID3 fake mp3"

        job = JobRepository().get_by_id(data["jobId"])
        assert job is not None
        assert job.song_id == song_id
        assert job.step == JobStep.SEPARATE
        celery.send_task.assert_called_with(
            "process_audio_job", args=[data["jobId"], "three_track"]
        )

    def test_broadcasts_the_job_at_separation(self, client, as_user, broadcast):
        data = client.post("/api/songs/from-upload", data=FORM, files=_file()).json()

        _, job = broadcast.call_args.args
        assert job["id"] == data["jobId"]
        assert job["song_id"] == data["songId"]
        assert job["step"] == "separate"

    def test_turns_away_a_file_that_is_not_an_mp3(self, client, as_user, broadcast):
        response = client.post(
            "/api/songs/from-upload", data=FORM, files=_file(name="our-song.flac")
        )

        assert response.status_code == 400
        assert _songs() == []

    def test_needs_a_title_and_an_artist(self, client, as_user, broadcast):
        response = client.post(
            "/api/songs/from-upload",
            data={"title": "  ", "artist": "The Garage Band"},
            files=_file(),
        )

        assert response.status_code == 422
        assert _songs() == []

    def test_is_admin_only(self, client, as_user, broadcast):
        as_user(False)

        response = client.post("/api/songs/from-upload", data=FORM, files=_file())

        assert response.status_code == 403
        assert _songs() == []

    def test_409_when_a_working_copy_is_there(self, client, as_user, broadcast):
        _add_song(
            id="song-1", title="our song", artist="the garage band", status="processed"
        )

        response = client.post("/api/songs/from-upload", data=FORM, files=_file())

        assert response.status_code == 409
        assert len(_songs()) == 1

    def test_a_failed_copy_gets_the_upload_instead_of_a_duplicate(
        self, client, as_user, broadcast
    ):
        _add_song(
            id="song-1",
            title="Our Song",
            artist="The Garage Band",
            status="error",
            video_id="dead-video",
        )

        response = client.post("/api/songs/from-upload", data=FORM, files=_file())

        assert response.status_code == 202
        data = response.json()
        assert data["songId"] == "song-1"
        assert data["restarted"] is True
        [(_, _, _, status, _, _)] = _songs()
        assert status == "processing"
        saved = FileService().get_song_directory("song-1") / "original.mp3"
        assert saved.read_bytes() == b"ID3 fake mp3"
