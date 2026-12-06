"""Which saves clear a song's "lyrics are an AI transcript" flag, and which keep it.

A person saving a whole edit or paste clears it; one fixed line doesn't, since
the rest of the transcript hasn't been checked. Undoing a report puts back the
flag along with the lyrics.
"""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from app.api.dependencies import RequesterContext, require_host_or_session_member
from app.db.database import SessionLocal
from app.db.models import DbSong

LRC = "[00:10.00]Is this the real life\n[00:14.00]Is this just fantasty"


def _transcribed_song(client) -> str:
    song_id = client.post(
        "/api/songs", json={"title": "Bohemian", "artist": "Queen"}
    ).json()["id"]
    db = SessionLocal()
    song = db.get(DbSong, song_id)
    song.synced_lyrics = LRC
    song.plain_lyrics = "Is this the real life\nIs this just fantasty"
    song.lyrics_from_transcript = True
    db.commit()
    db.close()
    return song_id


def _flag(client, song_id) -> bool:
    return client.get(f"/api/songs/{song_id}").json()["lyricsFromTranscript"]


def test_the_song_shape_says_when_lyrics_are_a_transcript(client):
    song_id = _transcribed_song(client)

    assert _flag(client, song_id) is True


def test_saving_edited_lyrics_on_the_song_clears_the_flag(client):
    song_id = _transcribed_song(client)

    with patch("app.jobs.lyrics_dispatch.realign_hand_picked_lyrics"):
        resp = client.patch(
            f"/api/songs/{song_id}", json={"plainLyrics": "Is this the real life"}
        )

    assert resp.json()["lyricsFromTranscript"] is False


def test_other_song_edits_keep_the_flag(client):
    song_id = _transcribed_song(client)

    resp = client.patch(f"/api/songs/{song_id}", json={"title": "Bohemian Rhapsody"})

    assert resp.json()["lyricsFromTranscript"] is True


def test_pasting_lyrics_clears_the_flag(client):
    song_id = _transcribed_song(client)

    with patch("app.api.lyrics.realign_hand_picked_lyrics"):
        resp = client.post(
            f"/api/lyrics/songs/{song_id}?type=synced",
            json={"content": "[00:10.00]Is this the real life"},
        )

    assert resp.status_code == 200
    assert _flag(client, song_id) is False


def test_clearing_one_kind_keeps_the_flag_until_both_are_gone(client):
    song_id = _transcribed_song(client)

    client.delete(f"/api/lyrics/songs/{song_id}/plain")
    assert _flag(client, song_id) is True

    client.delete(f"/api/lyrics/songs/{song_id}/synced")
    assert _flag(client, song_id) is False


def test_fixing_one_line_keeps_the_flag(client):
    song_id = _transcribed_song(client)

    with patch("app.services.file_service.FileService.get_vocals_path") as path, patch(
        "app.jobs.celery_app.celery.send_task"
    ):
        path.return_value.exists.return_value = False
        resp = client.post(
            f"/api/lyrics/songs/{song_id}/line-fixes",
            json={
                "line_start": 14.0,
                "old_text": "Is this just fantasty",
                "new_text": "Is this just fantasy",
            },
        )

    assert resp.status_code == 200
    assert _flag(client, song_id) is True


@contextmanager
def _as_guest(client):
    app = client.app
    previous = app.dependency_overrides[require_host_or_session_member]
    guest = SimpleNamespace(
        display_name="Sam", device_type="performer", session_id=None
    )
    app.dependency_overrides[require_host_or_session_member] = lambda: RequesterContext(
        device=guest
    )
    try:
        yield
    finally:
        app.dependency_overrides[require_host_or_session_member] = previous


def test_undoing_a_report_puts_the_flag_back_with_the_lyrics(client):
    song_id = _transcribed_song(client)
    with _as_guest(client), patch("app.api.lyrics.FileService") as files, patch(
        "app.api.lyrics.enqueue_song_alignment", return_value={"dispatched": True}
    ):
        files.return_value.get_vocals_path.return_value.exists.return_value = True
        report_id = client.post(
            f"/api/lyrics/songs/{song_id}/reports", json={"kind": "words"}
        ).json()["report"]["id"]
    # The fix replaced the transcript with a lyrics site's text.
    db = SessionLocal()
    song = db.get(DbSong, song_id)
    song.synced_lyrics = "[00:10.00]Is this the real life?"
    song.lyrics_from_transcript = False
    db.commit()
    db.close()

    with patch("app.api.lyrics.realign_hand_picked_lyrics"):
        resp = client.post(f"/api/lyrics/reports/{report_id}/undo")

    assert resp.json()["restored"] is True
    assert _flag(client, song_id) is True
