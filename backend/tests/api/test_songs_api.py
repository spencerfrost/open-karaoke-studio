import uuid


def unique_song_id():
    return f"test-song-{uuid.uuid4()}"


def test_get_songs_success(client):
    """Test GET /api/songs returns a list of songs (happy path)."""
    response = client.get("/api/songs")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 0  # Should return a list, possibly empty
    # Optionally check for known test data if you expect it to exist


def test_create_song_success(client):
    """Test POST /api/songs creates a new song (happy path)."""
    payload = {
        "title": "Integration Test Song",
        "artist": "Test Artist",
        "album": "Test Album",
        "duration": 123.456,  # Duration in seconds
        "source": "test",
        "video_id": "testvid123",
    }
    response = client.post("/api/songs", json={**payload})
    # Accept 200 or 201 depending on implementation
    assert response.status_code in (200, 201)
    data = response.json()
    assert data["title"] == payload["title"]
    assert data["artist"] == payload["artist"]


def test_create_song_invalid_data(client):
    """Test POST /api/songs with invalid/missing data returns 400 or 422."""
    response = client.post("/api/songs", json={"artist": "No Title"})
    assert response.status_code in (400, 422)


def test_update_song_success(client):
    """Test PATCH /api/songs/<id> updates a song (happy path)."""
    # Create song first
    create_resp = client.post(
        "/api/songs", json={"title": "Old Title", "artist": "Old Artist"}
    )
    assert create_resp.status_code in (200, 201)
    song_id = create_resp.json()["id"]
    # Update
    response = client.patch(f"/api/songs/{song_id}", json={"title": "New Title"})
    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "New Title"


def test_update_song_not_found(client):
    """Test PATCH /api/songs/<id> returns 404 for nonexistent song."""
    response = client.patch(
        f"/api/songs/nonexistent-{uuid.uuid4()}", json={"title": "Doesn't Matter"}
    )
    assert response.status_code == 404


def test_update_song_invalid_data(client):
    """Test PATCH /api/songs/<id> with invalid data returns 400 or 422."""
    create_resp = client.post("/api/songs", json={"title": "Valid", "artist": "Valid"})
    assert create_resp.status_code in (200, 201)
    song_id = create_resp.json()["id"]
    response = client.patch(f"/api/songs/{song_id}", json={"duration": -5})
    assert response.status_code in (400, 422)


def test_delete_song_success(client):
    """Test DELETE /api/songs/<id> deletes a song (happy path)."""
    create_resp = client.post(
        "/api/songs", json={"title": "Delete Me", "artist": "Test"}
    )
    assert create_resp.status_code in (200, 201)
    song_id = create_resp.json()["id"]
    response = client.delete(f"/api/songs/{song_id}")
    assert response.status_code in (200, 204)


def test_delete_song_not_found(client):
    """Test DELETE /api/songs/<id> returns 404 for nonexistent song."""
    response = client.delete(f"/api/songs/nonexistent-{uuid.uuid4()}")
    assert response.status_code == 404


def test_get_songs_pagination(client):
    """Test GET /api/songs with limit/offset parameters."""
    # Create 15 songs so we can test pagination (fetch 10, offset 5)
    song_ids = []
    for i in range(15):
        resp = client.post(
            "/api/songs",
            json={
                "title": f"Pagination Song {i}",
                "artist": f"Artist {i}",
            },
        )
        assert resp.status_code in (200, 201)
        song_ids.append(resp.json()["id"])

    # Fetch 10 songs, skipping the first 5, sorted by title ascending
    response = client.get("/api/songs?limit=10&offset=5&sort_by=title&direction=asc")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) == 10
    # Check that the returned titles are sorted lexicographically (string sort)
    actual_titles = [song["title"] for song in data]
    assert actual_titles == sorted(actual_titles)


def test_get_songs_sorting(client):
    """Test GET /api/songs with sort_by and direction parameters."""
    response = client.get("/api/songs?sort_by=title&direction=asc")
    assert response.status_code == 200
    data = response.json()
    titles = [song["title"] for song in data]
    assert titles == sorted(titles)


def test_search_songs_success(client):
    """Test GET /api/songs/search returns matching songs."""
    # Insert a known song for search
    create_resp = client.post(
        "/api/songs",
        json={"title": "Test Song", "artist": "Test Artist"},
    )
    assert create_resp.status_code in (200, 201)
    song_id = create_resp.json()["id"]
    # Search for the song
    response = client.get("/api/songs/search?q=Test Song")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, dict)
    assert "songs" in data
    assert any("Test Song" in song["title"] for song in data["songs"])


def test_search_songs_empty_query(client):
    """Test GET /api/songs/search with empty query returns empty list."""
    response = client.get("/api/songs/search?q=")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, dict)
    assert "songs" in data
    assert data["songs"] == []


def test_search_songs_no_results(client):
    """Test GET /api/songs/search returns empty list for no matches."""
    response = client.get("/api/songs/search?q=definitelynotarealsongtitle")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, dict)
    assert "songs" in data
    assert data["songs"] == []


def test_get_songs_not_found(client):
    """Test GET /api/songs/<id> returns 404 for nonexistent song."""
    response = client.get(f"/api/songs/nonexistent-{uuid.uuid4()}")
    assert response.status_code == 404


def test_get_songs_fuzzy_search_equivalence(client):
    """Test GET /api/songs?q=... returns same results as legacy /api/songs/search?q=... (for migration)."""
    # Insert a known song for search
    create_resp = client.post(
        "/api/songs",
        json={"title": "FuzzyTestSong", "artist": "FuzzyArtist"},
    )
    assert create_resp.status_code in (200, 201)
    song_id = create_resp.json()["id"]
    # Fuzzy search via main endpoint
    # Fuzzy search via main endpoint (should match /api/songs/search for migration purposes)
    resp_main = client.get("/api/songs?q=FuzzyTestSong")
    assert resp_main.status_code == 200
    data_main = resp_main.json()
    # /api/songs returns a list, so check for the song in the list
    assert any("FuzzyTestSong" in song["title"] for song in data_main)
    # Also test the /api/songs/search endpoint independently
    resp_search = client.get("/api/songs/search?q=FuzzyTestSong")
    assert resp_search.status_code == 200
    data_search = resp_search.json()
    # /api/songs/search returns a dict with a 'songs' key
    assert any(
        "FuzzyTestSong" in song["title"] for song in data_search.get("songs", [])
    )


def test_get_songs_unicode(client):
    """Test GET /api/songs handles unicode and special characters."""
    # Create songs with unicode artist names
    unicode_songs = [
        {"title": "Jóga", "artist": "Björk"},
        {"title": "模特", "artist": "李荣浩"},
    ]
    song_ids = []
    for song in unicode_songs:
        resp = client.post("/api/songs", json=song)
        assert resp.status_code in (200, 201)
        song_ids.append(resp.json()["id"])

    # Fetch all songs and check for unicode artists
    response = client.get("/api/songs")
    assert response.status_code == 200
    data = response.json()
    assert any("Björk" in song["artist"] for song in data)
    assert any("李荣浩" in song["artist"] for song in data)


# --- ERROR HANDLING ---
# These are best tested with explicit error injection or by simulating errors in the app

# --- SECURITY & EDGE CASES ---
# Add more as needed, e.g. test_download_song_track_security_violation, etc.


def test_update_song_language_sets_and_clears_it(client):
    """PATCH sets the sung language; an empty string clears it so it's detected again."""
    create_resp = client.post(
        "/api/songs", json={"title": "Papaoutai", "artist": "Stromae"}
    )
    song_id = create_resp.json()["id"]

    response = client.patch(f"/api/songs/{song_id}", json={"language": "FR"})
    assert response.status_code == 200
    assert response.json()["language"] == "fr"

    response = client.patch(f"/api/songs/{song_id}", json={"language": ""})
    assert response.status_code == 200
    assert response.json()["language"] is None


def test_update_song_language_rejects_unknown_codes(client):
    create_resp = client.post("/api/songs", json={"title": "Valid", "artist": "Valid"})
    song_id = create_resp.json()["id"]

    response = client.patch(f"/api/songs/{song_id}", json={"language": "french"})
    assert response.status_code == 422


def test_lyrics_languages_lists_whisper_codes(client):
    response = client.get("/api/lyrics/languages")
    assert response.status_code == 200
    assert {"en", "fr", "ja"} <= set(response.json())


def test_saving_lyrics_marks_them_hand_picked_and_times_them(client):
    """Lyrics a person saves (edit, paste, search pick) are only timed from then on."""
    from unittest.mock import patch

    song_id = client.post(
        "/api/songs", json={"title": "Blackbird", "artist": "The Beatles"}
    ).json()["id"]
    assert client.get(f"/api/songs/{song_id}").json()["lyricsHandPicked"] is False

    with patch("app.jobs.lyrics_dispatch.realign_hand_picked_lyrics") as mock_realign:
        response = client.patch(
            f"/api/songs/{song_id}", json={"plainLyrics": "Blackbird singing"}
        )

    assert response.status_code == 200
    assert response.json()["lyricsHandPicked"] is True
    mock_realign.assert_called_once()
    assert mock_realign.call_args.args[0].id == song_id


def test_replaced_lyrics_stay_among_the_songs_options(client, db):
    """Lyrics stored before options existed aren't lost when a person pastes others."""
    from unittest.mock import patch

    from app.db.models import DbSong, LyricsOption

    song_id = client.post(
        "/api/songs", json={"title": "Humming", "artist": "Nobody"}
    ).json()["id"]
    song = db.get(DbSong, song_id)
    song.synced_lyrics = "[00:01.00]la la la"
    db.commit()

    with patch("app.jobs.lyrics_dispatch.realign_hand_picked_lyrics"):
        response = client.patch(
            f"/api/songs/{song_id}", json={"plainLyrics": "dum dum", "syncedLyrics": ""}
        )

    assert response.json()["syncedLyrics"] is None
    kept = db.query(LyricsOption).filter_by(song_id=song_id).all()
    assert {option.content for option in kept} == {"[00:01.00]la la la", "dum dum"}


def test_other_song_edits_dont_mark_lyrics_hand_picked(client):
    from unittest.mock import patch

    song_id = client.post(
        "/api/songs", json={"title": "Blackbird", "artist": "The Beatles"}
    ).json()["id"]

    with patch("app.jobs.lyrics_dispatch.realign_hand_picked_lyrics") as mock_realign:
        response = client.patch(
            f"/api/songs/{song_id}", json={"title": "Blackbird (Remastered)"}
        )

    assert response.json()["lyricsHandPicked"] is False
    mock_realign.assert_not_called()
