"""
Tests for a performer's history - GET /api/sessions/{id}/performers/{pid}/history,
matched by name across every night.
"""

from datetime import timedelta

from tests.api.conftest import _get_mock_requester

from app.api.dependencies import RequesterContext, require_host_or_session_member
from app.db.models import (
    DbSong,
    KaraokeSession,
    PerformanceHistory,
    SessionPerformer,
    User,
)
from app.services.roster_service import resolve_or_create_performer
from app.utils.clock import utc_now

HOST_USER_ID = 1


def _make_session(db, session_id):
    db.add(
        KaraokeSession(
            session_id=session_id,
            display_code=session_id,
            host_device_id=f"rest_{session_id.lower()}",
            host_user_id=HOST_USER_ID,
            expires_at=utc_now() + timedelta(hours=8),
            is_active=True,
        )
    )
    db.commit()


def _make_song(db, song_id, title, status="processed"):
    db.add(
        DbSong(
            id=song_id,
            title=title,
            artist="Test Artist",
            duration=180,
            source="upload",
            status=status,
        )
    )
    db.commit()


def _sang(db, song_id, singer_name, session_id, days_ago, user_id=None, finished=True):
    when = utc_now() - timedelta(days=days_ago)
    db.add(
        PerformanceHistory(
            song_id=song_id,
            singer_name=singer_name,
            session_id=session_id,
            user_id=user_id,
            performed_at=when,
            finished_at=when if finished else None,
        )
    )
    db.commit()


def _history(client, session_id, performer):
    response = client.get(
        f"/api/sessions/{session_id}/performers/{performer.id}/history"
    )
    assert response.status_code == 200
    return response.json()


def test_history_matches_the_name_across_nights(client, db):
    """Sing as "Sam" one night, join as " sam " the next: the song is there."""
    _make_session(db, "AAAA")
    _make_session(db, "BBBB")
    _make_song(db, "song-1", "First")
    _sang(db, "song-1", "Sam", "AAAA", days_ago=7)
    _sang(db, "song-1", "Dan", "AAAA", days_ago=7)

    sam = resolve_or_create_performer(db, "BBBB", " sam ")
    db.commit()

    items = _history(client, "BBBB", sam)

    assert len(items) == 1
    assert items[0]["song"]["id"] == "song-1"
    assert items[0]["song"]["title"] == "First"
    assert items[0]["times_sung"] == 1


def test_history_groups_by_song_and_sorts_newest_first(client, db):
    _make_session(db, "AAAA")
    _make_song(db, "old", "Old favourite")
    _make_song(db, "new", "Tried it once")
    _sang(db, "old", "Sam", "AAAA", days_ago=30)
    _sang(db, "old", "SAM", "AAAA", days_ago=20)
    _sang(db, "new", "Sam", "AAAA", days_ago=2)
    _sang(db, "old", "Sam", "AAAA", days_ago=10)

    sam = resolve_or_create_performer(db, "AAAA", "Sam")
    db.commit()

    items = _history(client, "AAAA", sam)

    assert [(i["song"]["id"], i["times_sung"]) for i in items] == [
        ("new", 1),
        ("old", 3),
    ]


def test_history_matches_a_linked_account(client, db):
    """A row under another spelling still counts when the account matches."""
    _make_session(db, "AAAA")
    user = User(username="sam", password_hash="x", is_host=False)
    db.add(user)
    db.commit()
    _make_song(db, "song-1", "First")
    _sang(db, "song-1", "Sammy", "AAAA", days_ago=3, user_id=user.id)

    sam = resolve_or_create_performer(db, "AAAA", "Sam")
    sam.user_id = user.id
    db.commit()

    items = _history(client, "AAAA", sam)

    assert [i["song"]["id"] for i in items] == ["song-1"]


def test_history_leaves_out_deleted_and_failed_songs(client, db):
    _make_session(db, "AAAA")
    _make_song(db, "broken", "Broken", status="error")
    _sang(db, None, "Sam", "AAAA", days_ago=3)  # its song was deleted
    _sang(db, "broken", "Sam", "AAAA", days_ago=2)

    sam = resolve_or_create_performer(db, "AAAA", "Sam")
    db.commit()

    assert _history(client, "AAAA", sam) == []


def test_history_leaves_out_songs_that_didnt_finish(client, db):
    _make_session(db, "AAAA")
    _make_song(db, "song-1", "Cut short")
    _sang(db, "song-1", "Sam", "AAAA", days_ago=1, finished=False)

    sam = resolve_or_create_performer(db, "AAAA", "Sam")
    db.commit()

    assert _history(client, "AAAA", sam) == []


def test_history_404s_for_a_performer_from_another_session(client, db):
    _make_session(db, "AAAA")
    _make_session(db, "BBBB")
    other = resolve_or_create_performer(db, "BBBB", "Sam")
    db.commit()

    response = client.get(f"/api/sessions/AAAA/performers/{other.id}/history")

    assert response.status_code == 404


def test_guest_cannot_read_another_sessions_history(client, fastapi_app, db):
    _make_session(db, "AAAA")
    _make_session(db, "BBBB")
    other = resolve_or_create_performer(db, "BBBB", "Sam")
    db.commit()

    fastapi_app.dependency_overrides[require_host_or_session_member] = (
        lambda: RequesterContext(session_id="AAAA")
    )
    try:
        response = client.get(f"/api/sessions/BBBB/performers/{other.id}/history")
    finally:
        fastapi_app.dependency_overrides[require_host_or_session_member] = (
            _get_mock_requester
        )

    assert response.status_code == 403
    assert db.query(SessionPerformer).count() == 1


def test_a_demo_session_only_reads_its_own_night(client, db):
    """A stranger in the public demo can't read a regular's private nights."""
    demo_host = User(username="demo-1", password_hash="x", is_host=True, is_demo=True)
    db.add(demo_host)
    db.commit()
    _make_session(db, "PRIV")
    db.add(
        KaraokeSession(
            session_id="DEMO",
            display_code="DEMO",
            host_device_id="rest_demo",
            host_user_id=demo_host.id,
            expires_at=utc_now() + timedelta(hours=8),
            is_active=True,
        )
    )
    db.commit()
    _make_song(db, "private", "Sung at home")
    _make_song(db, "demo", "Sung in the demo")
    _sang(db, "private", "Sam", "PRIV", days_ago=3)
    _sang(db, "demo", "Sam", "DEMO", days_ago=0)

    sam = resolve_or_create_performer(db, "DEMO", "Sam")
    db.commit()

    assert [i["song"]["id"] for i in _history(client, "DEMO", sam)] == ["demo"]
