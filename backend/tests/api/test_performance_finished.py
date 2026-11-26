"""
Tests for when a song counts as sung: at FINISHED_FRACTION of its length,
or - unfinished - when the next song replaces it.
"""

from datetime import timedelta

from app.db.models import (
    DbSong,
    KaraokeQueueItem,
    KaraokeSession,
    PerformanceHistory,
    SessionPlaybackState,
)
from app.services.performance_history_service import record_finished_if_due
from app.services.roster_service import resolve_or_create_performer
from app.utils.clock import utc_now

HOST_USER_ID = 1


def _setup(db):
    db.add(
        KaraokeSession(
            session_id="AAAA",
            display_code="AAAA",
            host_device_id="rest_aaaa",
            host_user_id=HOST_USER_ID,
            expires_at=utc_now() + timedelta(hours=8),
            is_active=True,
        )
    )
    for song_id in ("first", "second"):
        db.add(
            DbSong(id=song_id, title=song_id, artist="A", duration=200, source="upload")
        )
    db.commit()
    sam = resolve_or_create_performer(db, "AAAA", "Sam")
    items = []
    for position, song_id in enumerate(("first", "second"), start=1):
        item = KaraokeQueueItem(
            singer_name="Sam",
            song_id=song_id,
            position=position,
            session_id="AAAA",
            performer_id=sam.id,
        )
        db.add(item)
        items.append(item)
    db.commit()
    return items


def _loaded(db, item, current_time, duration=200.0, is_ready=True):
    state = (
        db.query(SessionPlaybackState).filter_by(session_id="AAAA").one_or_none()
    ) or SessionPlaybackState(session_id="AAAA")
    state.current_queue_item_id = item.id
    state.current_song_id = item.song_id
    state.current_time = current_time
    state.duration = duration
    state.is_ready = is_ready
    db.add(state)
    db.commit()
    return state


def test_not_logged_before_ninety_percent(db):
    first, _ = _setup(db)
    state = _loaded(db, first, current_time=179.0)

    assert record_finished_if_due(db, state) is None
    assert db.query(PerformanceHistory).count() == 0


def test_logged_once_at_ninety_percent(db):
    first, _ = _setup(db)
    state = _loaded(db, first, current_time=180.0)

    row = record_finished_if_due(db, state)
    db.commit()
    state.current_time = 195.0
    again = record_finished_if_due(db, state)
    db.commit()

    assert row is not None and row.finished_at is not None
    assert again is None
    assert db.query(PerformanceHistory).count() == 1
    assert first.performance_history_id == row.id


def test_not_logged_until_the_song_is_ready(db):
    """/play clears is_ready, so a late report from the replaced song is ignored."""
    first, _ = _setup(db)
    state = _loaded(db, first, current_time=190.0, is_ready=False)

    assert record_finished_if_due(db, state) is None


def test_not_logged_without_a_duration(db):
    first, _ = _setup(db)
    state = _loaded(db, first, current_time=190.0, duration=0)

    assert record_finished_if_due(db, state) is None


def test_play_after_a_finished_song_writes_no_second_row(client, db):
    first, second = _setup(db)
    state = _loaded(db, first, current_time=190.0)
    record_finished_if_due(db, state)
    db.commit()

    response = client.post(f"/api/karaoke-queue/{second.id}/play?session_code=AAAA")

    assert response.status_code == 200
    rows = db.query(PerformanceHistory).all()
    assert len(rows) == 1
    assert rows[0].song_id == "first"
    assert rows[0].finished_at is not None


def test_play_logs_a_song_cut_short_as_unfinished(client, db):
    first, second = _setup(db)
    _loaded(db, first, current_time=60.0)

    response = client.post(f"/api/karaoke-queue/{second.id}/play?session_code=AAAA")

    assert response.status_code == 200
    row = db.query(PerformanceHistory).one()
    assert row.song_id == "first"
    assert row.finished_at is None
