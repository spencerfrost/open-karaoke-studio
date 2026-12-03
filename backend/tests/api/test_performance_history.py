"""Tests for performance history endpoint."""


class TestPerformanceHistoryEndpoint:
    def test_get_performance_history_returns_ok(self, client):
        response = client.get("/api/performance-history")
        assert response.status_code == 200

    def test_get_performance_history_response_shape(self, client):
        response = client.get("/api/performance-history")
        data = response.json()
        assert "items" in data
        assert "total" in data
        assert "limit" in data
        assert "offset" in data

    def test_get_performance_history_default_pagination(self, client):
        response = client.get("/api/performance-history")
        data = response.json()
        assert data["limit"] == 50
        assert data["offset"] == 0

    def test_get_performance_history_custom_pagination(self, client):
        response = client.get("/api/performance-history?limit=10&offset=5")
        data = response.json()
        assert data["limit"] == 10
        assert data["offset"] == 5

    def test_get_performance_history_empty_initially(self, client):
        response = client.get("/api/performance-history")
        data = response.json()
        assert data["total"] == 0
        assert data["items"] == []


class TestAllPerformances:
    """GET /api/performance-history/all - the History page's data."""

    def _seed(self, db):
        from datetime import timedelta

        from app.db.models import DbSong, KaraokeSession, PerformanceHistory
        from app.utils.clock import utc_now

        now = utc_now()
        for code, host in (("AAAA", 1), ("BBBB", 2)):
            db.add(
                KaraokeSession(
                    session_id=code,
                    display_code=code,
                    host_device_id=f"rest_{code}",
                    host_user_id=host,
                    expires_at=now + timedelta(hours=8),
                    is_active=True,
                )
            )
        db.add(
            DbSong(
                id="s1", title="Song One", artist="Band", duration=200, source="upload"
            )
        )
        db.commit()
        db.add_all(
            [
                PerformanceHistory(
                    song_id="s1",
                    singer_name="Sam",
                    session_id="AAAA",
                    performed_at=now - timedelta(days=2),
                    finished_at=now - timedelta(days=2),
                ),
                # Newest: comes first.
                PerformanceHistory(
                    song_id="s1",
                    singer_name="Jo",
                    session_id="BBBB",
                    performed_at=now,
                    finished_at=now,
                ),
                # Deleted song: kept, with no title.
                PerformanceHistory(
                    song_id=None,
                    singer_name="Sam",
                    session_id="AAAA",
                    performed_at=now - timedelta(days=1),
                    finished_at=now - timedelta(days=1),
                ),
                # Skipped before 90%: not a performance.
                PerformanceHistory(
                    song_id="s1",
                    singer_name="Sam",
                    session_id="AAAA",
                    performed_at=now - timedelta(hours=1),
                    finished_at=None,
                ),
            ]
        )
        db.commit()

    def test_admin_sees_every_finished_performance_newest_first(self, client, db):
        self._seed(db)
        items = client.get("/api/performance-history/all").json()["items"]

        assert [(i["singer_name"], i["song_title"]) for i in items] == [
            ("Jo", "Song One"),
            ("Sam", None),
            ("Sam", "Song One"),
        ]
        assert items[0]["artist"] == "Band"
        assert items[0]["session_code"] == "BBBB"

    def test_host_sees_only_their_own_sessions(self, client, db, fastapi_app):
        from unittest.mock import MagicMock

        from app.api.dependencies import get_current_user

        self._seed(db)
        host = MagicMock(id=2, is_admin=False, is_host=True, is_demo=False)
        fastapi_app.dependency_overrides[get_current_user] = lambda: host
        try:
            items = client.get("/api/performance-history/all").json()["items"]
        finally:
            del fastapi_app.dependency_overrides[get_current_user]
        assert [i["singer_name"] for i in items] == ["Jo"]
