"""Tests for /api/lyrics/songs/{id}/options: listing a song's lyrics options and switching."""

import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.api.dependencies import RequesterContext, require_host_or_session_member
from app.db.database import SessionLocal
from app.db.models import DbSong, LyricsOption, LyricsOptionPick
from app.services.lyrics_analysis import parse_lrc_lines
from app.services.lyrics_retiming import lyrics_words_key

LRC_A = "[00:01.00]hello world\n[00:03.00]second line"
LRC_B = "[00:01.50]hello there\n[00:03.50]other line"


def _alignment_for(lrc: str, score: float) -> dict:
    words = []
    for line_index, line in enumerate(parse_lrc_lines(lrc)):
        for token in line["text"].split():
            words.append(
                {
                    "word": token,
                    "start": line["timestamp"] + len(words) * 0.1,
                    "end": line["timestamp"] + len(words) * 0.1 + 0.1,
                    "score": score,
                    "line_index": line_index,
                }
            )
    return {
        "words": words,
        "instrumental_intervals": [],
        "language": "en",
        "aligned_at": "2026-12-06T00:00:00+00:00",
        "word_count": len(words),
        "line_count": 2,
        "mean_score": score,
    }


def _song(client) -> str:
    resp = client.post("/api/songs", json={"title": "Blackbird", "artist": "Beatles"})
    assert resp.status_code in (200, 201)
    return resp.json()["id"]


def _option(
    song_id, source, kind, content, confidence, *, timed=True, status=None, **fields
):
    with SessionLocal() as db:
        option = LyricsOption(
            song_id=song_id,
            source=source,
            kind=kind,
            content=content,
            words_key=lyrics_words_key(content, kind),
            status=status or ("timed" if timed else "found"),
            confidence=confidence,
            timing=(
                json.dumps(
                    {
                        "found": {
                            "lrc": content,
                            "alignment": _alignment_for(content, 0.7),
                        }
                    }
                )
                if timed
                else None
            ),
            **fields,
        )
        db.add(option)
        db.commit()
        return option.id


def _show(song_id, option_id, lrc):
    with SessionLocal() as db:
        song = db.get(DbSong, song_id)
        song.synced_lyrics = lrc
        song.lyrics_option_id = option_id
        db.commit()


@contextmanager
def _in_session(client, session_id="sess-1"):
    app = client.app
    previous = app.dependency_overrides[require_host_or_session_member]
    guest = SimpleNamespace(display_name="Sam", device_type="performer")
    app.dependency_overrides[require_host_or_session_member] = lambda: RequesterContext(
        device=guest, session_id=session_id
    )
    try:
        yield
    finally:
        app.dependency_overrides[require_host_or_session_member] = previous


def test_options_are_listed_most_confident_first_without_dropped_ones(client):
    song_id = _song(client)
    a = _option(song_id, "lrclib", "synced", LRC_A, 0.5)
    b = _option(song_id, "youtube_music", "synced", LRC_B, 0.7)
    _option(
        song_id, "netease", "synced", LRC_A + "\n[00:05.00]x", 0.9, status="dropped"
    )
    _show(song_id, a, LRC_A)

    resp = client.get(f"/api/lyrics/songs/{song_id}/options")

    assert resp.status_code == 200
    options = resp.json()
    assert [o["id"] for o in options] == [b, a]
    assert options[0]["label"] == "YouTube Music"
    assert options[1]["isCurrent"] is True
    assert options[0]["lrc"] == LRC_B


def test_using_a_timed_option_shows_it_at_once_and_saves_it_for_the_song(client):
    song_id = _song(client)
    a = _option(song_id, "lrclib", "synced", LRC_A, 0.5)
    b = _option(song_id, "youtube_music", "synced", LRC_B, 0.7)
    _show(song_id, a, LRC_A)

    with _in_session(client), patch(
        "app.api.lyrics.broadcast_lyrics_changed", new_callable=AsyncMock
    ) as broadcast:
        resp = client.post(
            f"/api/lyrics/songs/{song_id}/options/{b}/use",
            json={"via": "panel_words"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["previousOptionId"] == a
    assert body["timingQueued"] is False
    with SessionLocal() as db:
        song = db.get(DbSong, song_id)
        assert song.lyrics_option_id == b
        assert song.synced_lyrics == LRC_B
        assert json.loads(song.word_synced_lyrics)["words"][0]["word"] == "hello"
        assert song.lyrics_hand_picked_at is not None
        pick = db.query(LyricsOptionPick).filter_by(song_id=song_id).one()
        assert (pick.from_option_id, pick.to_option_id, pick.via) == (
            a,
            b,
            "panel_words",
        )
    broadcast.assert_awaited_once()
    assert broadcast.await_args.args[1:] == ("sess-1", song_id)


def test_using_a_plain_option_shows_it_and_queues_its_timing(client):
    song_id = _song(client)
    a = _option(song_id, "lrclib", "synced", LRC_A, 0.5)
    p = _option(
        song_id, "genius", "plain", "hello world\nsecond line", 0.4, timed=False
    )
    _show(song_id, a, LRC_A)

    with patch(
        "app.jobs.lyrics_dispatch.realign_hand_picked_lyrics",
        return_value={"dispatched": True},
    ) as realign:
        resp = client.post(f"/api/lyrics/songs/{song_id}/options/{p}/use", json={})

    assert resp.status_code == 200
    assert resp.json()["timingQueued"] is True
    realign.assert_called_once()
    with SessionLocal() as db:
        song = db.get(DbSong, song_id)
        assert song.synced_lyrics is None
        assert song.plain_lyrics == "hello world\nsecond line"


def test_a_dropped_option_cant_be_used(client):
    song_id = _song(client)
    d = _option(song_id, "netease", "synced", LRC_A, 0.5, status="dropped")

    resp = client.post(f"/api/lyrics/songs/{song_id}/options/{d}/use", json={})

    assert resp.status_code == 409


def test_next_goes_to_the_next_timed_option_and_wraps(client):
    song_id = _song(client)
    a = _option(song_id, "youtube_music", "synced", LRC_A, 0.7)
    b = _option(song_id, "lrclib", "synced", LRC_B, 0.5)
    _option(song_id, "genius", "plain", "plain words\nhere", 0.4, timed=False)
    _show(song_id, a, LRC_A)

    first = client.post(f"/api/lyrics/songs/{song_id}/options/next")
    second = client.post(f"/api/lyrics/songs/{song_id}/options/next")

    assert first.json()["option"]["id"] == b
    assert second.json()["option"]["id"] == a


def test_next_says_so_when_there_is_no_other_option(client):
    song_id = _song(client)
    a = _option(song_id, "youtube_music", "synced", LRC_A, 0.7)
    _show(song_id, a, LRC_A)

    resp = client.post(f"/api/lyrics/songs/{song_id}/options/next")

    assert resp.json() == {"none": True}


def test_pasted_lyrics_become_an_option(client):
    song_id = _song(client)

    with patch("app.api.lyrics.realign_hand_picked_lyrics"):
        client.post(f"/api/lyrics/songs/{song_id}?type=synced", json={"content": LRC_A})

    options = client.get(f"/api/lyrics/songs/{song_id}/options").json()
    assert [(o["source"], o["isCurrent"]) for o in options] == [("person", True)]


def test_switching_away_and_back_keeps_the_whole_song_shift(client):
    shifted = LRC_A.replace("01.00", "03.00").replace("03.00]second", "05.00]second")
    song_id = _song(client)
    a = _option(song_id, "youtube_music", "synced", LRC_A, 0.7)
    b = _option(song_id, "lrclib", "synced", LRC_B, 0.5)
    with SessionLocal() as db:
        option = db.get(LyricsOption, a)
        option.timing = json.dumps(
            {
                **json.loads(option.timing),
                "shifted": {"lrc": shifted, "alignment": _alignment_for(shifted, 0.8)},
                "shift": 2.0,
            }
        )
        db.commit()
    use = f"/api/lyrics/songs/{song_id}/options"

    assert client.post(f"{use}/{a}/use", json={}).json()["option"]["shownTiming"] == (
        "shifted"
    )
    assert client.post(f"{use}/{b}/use", json={}).json()["previousTiming"] == "shifted"
    client.post(f"{use}/{a}/use", json={"via": "undo"})
    with SessionLocal() as db:
        assert db.get(DbSong, song_id).synced_lyrics == shifted

    client.post(f"{use}/{a}/use", json={"timing": "found"})
    with SessionLocal() as db:
        assert db.get(DbSong, song_id).synced_lyrics == LRC_A
