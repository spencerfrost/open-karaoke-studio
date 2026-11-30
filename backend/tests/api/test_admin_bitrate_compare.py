"""Tests for the Compare bitrates endpoints: the list, a sample and a blind guess."""

import json

import pytest

from app.services import bitrate_compare

SONG = "0613fad3-3e14-4bd2-a6b6-75817163473c"
UNFINISHED = "a42f4d0b-3466-4e99-a81d-1f95cc2e35ec"


@pytest.fixture
def results(tmp_path, monkeypatch):
    monkeypatch.setattr(bitrate_compare, "RESULTS_DIR", tmp_path)
    song = tmp_path / SONG
    song.mkdir()
    for stem in ("instrumental", "vocals"):
        for version in bitrate_compare.VERSIONS:
            (song / f"{stem}.{version}.flac").write_bytes(f"{stem} {version}".encode())
    # Backing vocals without their lossless version aren't offered.
    (song / "backing_vocals.128.flac").write_bytes(b"x")
    (song / "meta.json").write_text(
        json.dumps(
            {
                "id": SONG,
                "title": "Paranoid Android",
                "artist": "Radiohead",
                "duration": 383.5,
            }
        )
    )
    # Still being made: no meta.json yet.
    (tmp_path / UNFINISHED).mkdir()
    return tmp_path


class TestListBitrateCompareSongs:
    def test_lists_finished_songs_with_their_complete_stems(self, client, results):
        resp = client.get("/api/admin/bitrate-compare/songs")

        assert resp.status_code == 200
        body = resp.json()
        assert body["songs"] == [
            {
                "songId": SONG,
                "title": "Paranoid Android",
                "artist": "Radiohead",
                "duration": 383.5,
                "stems": ["instrumental", "vocals"],
                "trials": {"right": 0, "wrong": 0, "cant_tell": 0},
            }
        ]
        assert body["trials"] == {"right": 0, "wrong": 0, "cant_tell": 0}

    def test_no_folder_is_an_empty_list(self, client, tmp_path, monkeypatch):
        monkeypatch.setattr(bitrate_compare, "RESULTS_DIR", tmp_path / "missing")

        resp = client.get("/api/admin/bitrate-compare/songs")

        assert resp.json()["songs"] == []

    def test_needs_an_admin(self, unauthenticated_client, results):
        resp = unauthenticated_client.get("/api/admin/bitrate-compare/songs")

        assert resp.status_code == 401


class TestGetSample:
    def test_serves_the_version_asked_for(self, client, results):
        resp = client.get(f"/api/admin/bitrate-compare/songs/{SONG}/vocals/320")

        assert resp.status_code == 200
        assert resp.headers["content-type"] == "audio/flac"
        assert resp.content == b"vocals 320"

    @pytest.mark.parametrize(
        "path",
        [
            f"{SONG}/vocals/256",
            f"{SONG}/drums/128",
            f"{SONG}/backing_vocals/lossless",
            f"{UNFINISHED}/vocals/128",
            "..%2F..%2Fetc/vocals/128",
        ],
    )
    def test_anything_else_is_not_found(self, client, results, path):
        resp = client.get(f"/api/admin/bitrate-compare/songs/{path}")

        assert resp.status_code == 404


class TestSaveTrial:
    def test_guesses_add_up_overall_per_stem_and_per_song(self, client, results):
        for answer in ("right", "right", "wrong"):
            resp = client.post(
                "/api/admin/bitrate-compare/trials",
                json={
                    "song_id": SONG,
                    "stem": "instrumental",
                    "answer": answer,
                    "at_seconds": 61.234,
                },
            )
            assert resp.status_code == 200
        resp = client.post(
            "/api/admin/bitrate-compare/trials",
            json={"song_id": SONG, "stem": "vocals", "answer": "cant_tell"},
        )

        body = resp.json()
        assert body["trials"] == {"right": 2, "wrong": 1, "cant_tell": 1}
        assert body["trialsByStem"]["instrumental"] == {
            "right": 2,
            "wrong": 1,
            "cant_tell": 0,
        }
        assert body["trialsByStem"]["vocals"] == {
            "right": 0,
            "wrong": 0,
            "cant_tell": 1,
        }
        assert body["songs"][0]["trials"] == body["trials"]
        saved = json.loads((results / "trials.json").read_text())
        assert saved[0]["atSeconds"] == 61.23
        assert not list(results.glob(".*.part"))

    @pytest.mark.parametrize(
        "body, status",
        [
            ({"song_id": SONG, "stem": "instrumental", "answer": "maybe"}, 400),
            ({"song_id": SONG, "stem": "drums", "answer": "right"}, 400),
            ({"song_id": UNFINISHED, "stem": "vocals", "answer": "right"}, 404),
        ],
    )
    def test_a_bad_guess_saves_nothing(self, client, results, body, status):
        resp = client.post("/api/admin/bitrate-compare/trials", json=body)

        assert resp.status_code == status
        assert not (results / "trials.json").exists()
