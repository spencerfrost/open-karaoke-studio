# backend/tests/integration/test_karaoke_queue_websockets.py

import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from tests.conftest import create_test_app

import app.db.models as models
from app.api.dependencies import (
    RequesterContext,
    get_current_user,
    require_host_or_session_member,
)
from app.db.database import SessionLocal
from app.services.auth_service import create_access_token
from app.utils.clock import utc_now


def _make_mock_user():
    u = MagicMock()
    u.id = 1
    u.username = "testuser"
    u.is_admin = True
    u.is_host = True
    return u


def _join(websocket, device_id, token=None):
    """Send the opening authenticate message and return the session_connected greeting."""
    message = {"type": "authenticate", "device_id": device_id}
    if token is not None:
        message["token"] = token
    websocket.send_json(message)
    greeting = websocket.receive_json()
    assert greeting["type"] == "session_connected"
    return greeting


@pytest.fixture(scope="function")
def test_setup():
    """App with auth bypassed, plus factories that seed the shared test database."""
    app = create_test_app()
    app.dependency_overrides[get_current_user] = _make_mock_user
    app.dependency_overrides[require_host_or_session_member] = lambda: (
        RequesterContext(user=_make_mock_user())
    )

    setup_session = SessionLocal()

    def user_factory(username: str):
        user = models.User(username=username, is_host=True, is_admin=False)
        user.set_password("irrelevant-for-these-tests")
        setup_session.add(user)
        setup_session.commit()
        setup_session.refresh(user)
        return user

    def session_factory(session_id: str, host_device_id: str, host_user_id=None):
        session = models.KaraokeSession(
            session_id=session_id,
            display_code=str(uuid.uuid4())[:4].upper(),
            host_device_id=host_device_id,
            host_user_id=host_user_id,
            is_active=True,
            expires_at=utc_now() + timedelta(hours=1),
        )
        setup_session.add(session)
        # Session creation registers the host's device; sockets authenticate with it.
        setup_session.add(
            models.SessionDevice(
                session_id=session_id, device_id=host_device_id, device_type="stage"
            )
        )
        setup_session.commit()
        setup_session.refresh(session)
        return session

    def song_factory():
        song = models.DbSong(
            id=f"song_{uuid.uuid4()}",
            title="Test Song",
            artist="Test Artist",
            duration=180,
        )
        setup_session.add(song)
        setup_session.commit()
        setup_session.refresh(song)
        return song

    try:
        with TestClient(app) as client:
            yield client, session_factory, song_factory, user_factory
    finally:
        setup_session.close()


def test_websocket_queue_update_is_session_specific(test_setup):
    """
    Verify that queue data is isolated per session.
    Each session's WebSocket only returns that session's queue items.
    """
    client, session_factory, song_factory, _ = test_setup

    session_id_1 = f"session_{uuid.uuid4()}"
    session_id_2 = f"session_{uuid.uuid4()}"
    host_device_id_1 = f"host_{uuid.uuid4()}"
    host_device_id_2 = f"host_{uuid.uuid4()}"

    session_factory(session_id_1, host_device_id_1)
    session_factory(session_id_2, host_device_id_2)

    song = song_factory()

    # Add a song to session 1's queue via REST API
    response = client.post(
        f"/api/karaoke-queue?session_code={session_id_1}",
        json={"singer": "Test Singer", "songId": song.id},
    )
    assert response.status_code == 201

    # Add a song to session 2's queue via REST API
    response = client.post(
        f"/api/karaoke-queue?session_code={session_id_2}",
        json={"singer": "Another Singer", "songId": song.id},
    )
    assert response.status_code == 201

    # Connect WebSockets and request queue updates - verify isolation
    with client.websocket_connect(
        f"/ws/session/{session_id_1}"
    ) as websocket1, client.websocket_connect(
        f"/ws/session/{session_id_2}"
    ) as websocket2:

        _join(websocket1, host_device_id_1)
        _join(websocket2, host_device_id_2)

        # Request queue update for session 1
        websocket1.send_json({"type": "request_queue_update"})
        message1_queue = websocket1.receive_json()
        assert message1_queue["type"] == "queue_updated"
        assert message1_queue["current"] is None
        assert len(message1_queue["upcoming"]) == 1
        assert len(message1_queue["items"]) == 1
        assert message1_queue["items"][0]["songId"] == song.id
        assert message1_queue["items"][0]["singer"] == "Test Singer"

        # Request queue update for session 2
        websocket2.send_json({"type": "request_queue_update"})
        message2_queue = websocket2.receive_json()
        assert message2_queue["type"] == "queue_updated"
        assert message2_queue["current"] is None
        assert len(message2_queue["upcoming"]) == 1
        assert len(message2_queue["items"]) == 1
        assert message2_queue["items"][0]["songId"] == song.id
        assert message2_queue["items"][0]["singer"] == "Another Singer"


def test_queue_rest_state_exposes_current_and_upcoming(test_setup):
    """Verify REST queue endpoint returns explicit current/upcoming state."""
    client, session_factory, song_factory, _ = test_setup

    session_id = f"session_{uuid.uuid4()}"
    host_device_id = f"host_{uuid.uuid4()}"
    session_factory(session_id, host_device_id)

    song = song_factory()

    add_response = client.post(
        f"/api/karaoke-queue?session_code={session_id}",
        json={"singer": "Test Singer", "songId": song.id},
    )
    assert add_response.status_code == 201
    queue_item_id = add_response.json()["id"]

    queue_response = client.get(f"/api/karaoke-queue?session_code={session_id}")
    assert queue_response.status_code == 200
    queue_payload = queue_response.json()

    assert queue_payload["current"] is None
    assert len(queue_payload["upcoming"]) == 1
    assert len(queue_payload["items"]) == 1
    assert queue_payload["upcoming"][0]["songId"] == song.id

    play_response = client.post(
        f"/api/karaoke-queue/{queue_item_id}/play?session_code={session_id}",
    )
    assert play_response.status_code == 200

    queue_response = client.get(f"/api/karaoke-queue?session_code={session_id}")
    assert queue_response.status_code == 200
    queue_payload = queue_response.json()

    assert queue_payload["current"] is not None
    assert queue_payload["current"]["songId"] == song.id
    assert queue_payload["current"]["position"] == 0
    assert queue_payload["upcoming"] == []
    assert len(queue_payload["items"]) == 1

    # Add another song after current is loaded; it should appear in upcoming only
    next_song = song_factory()
    second_add_response = client.post(
        f"/api/karaoke-queue?session_code={session_id}",
        json={"singer": "Next Singer", "songId": next_song.id},
    )
    assert second_add_response.status_code == 201

    queue_response = client.get(f"/api/karaoke-queue?session_code={session_id}")
    assert queue_response.status_code == 200
    queue_payload = queue_response.json()

    assert queue_payload["current"] is not None
    assert queue_payload["current"]["songId"] == song.id
    assert len(queue_payload["upcoming"]) == 1
    assert queue_payload["upcoming"][0]["songId"] == next_song.id
    assert queue_payload["upcoming"][0]["position"] == 1
    assert all(
        item["id"] != queue_payload["current"]["id"]
        for item in queue_payload["upcoming"]
    )


def test_websocket_queue_is_the_rest_queue(test_setup):
    """Both paths send build_queue_state, so the TV sees one queue."""
    client, session_factory, song_factory, _ = test_setup
    session_id = f"session_{uuid.uuid4()}"
    host_device_id = f"host_{uuid.uuid4()}"
    session_factory(session_id, host_device_id)
    song = song_factory()
    client.post(
        f"/api/karaoke-queue?session_code={session_id}",
        json={"singer": "Test Singer", "songId": song.id},
    )
    rest = client.get(f"/api/karaoke-queue?session_code={session_id}").json()

    with client.websocket_connect(f"/ws/session/{session_id}") as websocket:
        _join(websocket, host_device_id)
        websocket.send_json({"type": "request_queue_update"})
        message = websocket.receive_json()

    assert message.pop("type") == "queue_updated"
    assert message == rest
    assert message["turn"]["kind"] == "queued"


def test_a_queue_that_fails_to_build_sends_nothing(test_setup):
    """One failed query (a pool timeout during a stall) used to send an empty
    queue to the whole room, blanking the TV and every phone. Now clients keep
    the last good queue."""
    client, session_factory, _, _ = test_setup
    session_id = f"session_{uuid.uuid4()}"
    host_device_id = f"host_{uuid.uuid4()}"
    session_factory(session_id, host_device_id)

    with client.websocket_connect(f"/ws/session/{session_id}") as websocket:
        _join(websocket, host_device_id)
        with patch(
            "app.ws.queue.build_queue_state", side_effect=RuntimeError("pool timeout")
        ):
            websocket.send_json({"type": "request_queue_update"})
            # The next reply is to this message, not to the failed request.
            websocket.send_json({"type": "join_queue_room"})
            assert websocket.receive_json()["type"] == "queue_joined"


def test_playback_state_persists_across_websocket_reconnect(test_setup):
    """Verify persisted playback state is restored when reconnecting to unified session websocket."""
    client, session_factory, song_factory, user_factory = test_setup

    session_id = f"session_{uuid.uuid4()}"
    host_device_id = f"host_{uuid.uuid4()}"
    host = user_factory("reconnect-host")
    session_factory(session_id, host_device_id, host_user_id=host.id)

    song = song_factory()

    add_response = client.post(
        f"/api/karaoke-queue?session_code={session_id}",
        json={"singer": "Test Singer", "songId": song.id},
    )
    assert add_response.status_code == 201
    queue_item_id = add_response.json()["id"]

    load_response = client.post(
        f"/api/karaoke-queue/{queue_item_id}/play?session_code={session_id}"
    )
    assert load_response.status_code == 200

    host_token = create_access_token(host)
    ws_url = f"/ws/session/{session_id}"
    with client.websocket_connect(ws_url) as websocket:
        # The host token makes player state commands acceptable
        connected_message = _join(websocket, host_device_id, host_token)
        assert connected_message["performance_state"]["current_song_id"] == song.id
        assert connected_message["is_session_owner"] is True

        websocket.send_json(
            {
                "type": "update_player_state",
                "isPlaying": False,
                "currentTime": 42.5,
                "duration": 180,
            }
        )
        websocket.send_json({"type": "playback_play"})
        # Synchronize: request_queue_update returns a response, ensuring
        # the preceding messages have been processed before we disconnect.
        websocket.send_json({"type": "request_queue_update"})
        _ = websocket.receive_json()  # queue_updated response

    with client.websocket_connect(ws_url) as websocket:
        connected_message = _join(websocket, host_device_id)

        state = connected_message["performance_state"]
        assert state["current_song_id"] == song.id
        assert state["is_playing"] is True
        assert state["current_time"] == 42.5
        assert state["duration"] == 180


def test_performance_control_cannot_write_playback_state(test_setup):
    """An unprivileged connection may change mix controls but not playback state."""
    client, session_factory, _song_factory, user_factory = test_setup

    session_id = f"session_{uuid.uuid4()}"
    host_device_id = f"host_{uuid.uuid4()}"
    host = user_factory("controls-host")
    session_factory(session_id, host_device_id, host_user_id=host.id)

    ws_url = f"/ws/session/{session_id}"
    with client.websocket_connect(ws_url) as performer, client.websocket_connect(
        ws_url
    ) as tv:
        # No token on either: both connections are unprivileged members
        _join(performer, host_device_id)
        _join(tv, host_device_id)

        performer.send_json(
            {
                "type": "update_performance_control",
                "control": "is_playing",
                "value": True,
            }
        )
        denied = performer.receive_json()
        assert denied["type"] == "permission_denied"
        assert denied["action"] == "update_performance_control"

        performer.send_json(
            {
                "type": "update_performance_control",
                "control": "vocal_volume",
                "value": 0.25,
            }
        )
        relayed = tv.receive_json()
        assert relayed == {
            "type": "control_updated",
            "control": "vocal_volume",
            "value": 0.25,
        }

        tv.send_json({"type": "join_performance"})
        state = tv.receive_json()["state"]
        assert state["vocal_volume"] == 0.25
        assert state["is_playing"] is False


def test_ending_a_session_closes_its_room_and_cancels_the_grace_timer(test_setup):
    """DELETE /api/sessions/{id} runs in a worker thread; closing the sockets
    and cancelling the host-disconnect timer happen back on the event loop."""
    from app.ws.session_specific import session_termination_tasks

    client, session_factory, _, _ = test_setup
    session_id = f"session_{uuid.uuid4()}"
    host_device_id = f"host_{uuid.uuid4()}"
    session_factory(session_id, host_device_id, host_user_id=1)
    pending = MagicMock()

    with client.websocket_connect(f"/ws/session/{session_id}") as websocket:
        _join(websocket, host_device_id)
        session_termination_tasks[session_id] = pending
        try:
            response = client.delete(f"/api/sessions/{session_id}")
            assert response.status_code == 200
            assert websocket.receive_json()["type"] == "session_ended"
        finally:
            session_termination_tasks.pop(session_id, None)

    pending.cancel.assert_called_once()
