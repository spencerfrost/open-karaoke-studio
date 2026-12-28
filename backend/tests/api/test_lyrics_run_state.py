"""GET /api/lyrics/songs/{id}/align/{task_id}: how a lyrics run is going."""

from unittest.mock import patch


def test_it_reports_the_run_asked_about(client):
    ended = {
        "state": "failed",
        "outcome": "transcription_failed",
        "taskId": "task-1",
    }
    with patch("app.api.lyrics.alignment_run_state", return_value=ended) as run_state:
        resp = client.get("/api/lyrics/songs/song-1/align/task-1")

    assert resp.json() == ended
    run_state.assert_called_once_with("song-1", "task-1")
