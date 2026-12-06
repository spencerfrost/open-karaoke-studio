"""Finding every copy of a song's lyrics: each source asked on its own, results cleaned."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.services import lyrics_options
from app.services.lyrics_options import (
    FoundOption,
    SongSearch,
    clean_synced,
    dedupe_options,
    find_options,
    search_youtube_music,
)

SONG = SongSearch(
    song_id="s1", title="Girl, I Wanna Lay You Down", artist="ALO", video_id="vid"
)


def test_credit_lines_are_stripped_from_synced_lyrics():
    lrc = "\n".join(
        [
            "[ar:ALO]",
            "[00:00.00] 作词 : Zach Gill/Dan Lebowitz",
            "[00:01.00]Written by Zach Gill",
            "[00:12.30]Girl I wanna lay you down",
        ]
    )
    assert clean_synced(lrc) == "[00:12.30]Girl I wanna lay you down"


def test_youtube_music_timed_lines_become_lrc_with_the_listed_length():
    ytmusic = MagicMock()
    ytmusic.get_watch_playlist.return_value = {
        "lyrics": "MPLYt_x",
        "tracks": [{"length": "4:11"}],
    }
    ytmusic.get_lyrics.return_value = {
        "lyrics": [
            SimpleNamespace(text="Hello there", start_time=16300, end_time=18000),
            SimpleNamespace(text="General", start_time=61250, end_time=63000),
        ],
        "source": "Source: LyricFind",
        "hasTimestamps": True,
    }
    with patch.object(lyrics_options, "_youtube_music", return_value=ytmusic):
        [option] = search_youtube_music("vid")

    ytmusic.get_watch_playlist.assert_called_once_with("vid", limit=1)
    assert option.kind == "synced"
    assert option.content == "[00:16.30]Hello there\n[01:01.25]General"
    assert option.provider == "LyricFind"
    assert option.listed_duration == 251.0
    assert option.matched_video is True


def test_youtube_music_untimed_lyrics_are_plain():
    ytmusic = MagicMock()
    ytmusic.get_watch_playlist.return_value = {"lyrics": "MPLYt_x", "tracks": []}
    ytmusic.get_lyrics.return_value = {
        "lyrics": "Line one\nLine two",
        "source": "Source: Musixmatch",
        "hasTimestamps": False,
    }
    with patch.object(lyrics_options, "_youtube_music", return_value=ytmusic):
        [option] = search_youtube_music("vid")
    assert option.kind == "plain"
    assert option.content == "Line one\nLine two"


def test_every_syncedlyrics_provider_is_asked_on_its_own():
    asked = []

    def search(query, providers, synced_only, plain_only):
        asked.append((providers[0], synced_only, plain_only))
        return f"[00:01.00]from {providers[0]}" if synced_only else "plain words"

    with (
        patch("syncedlyrics.search", side_effect=search),
        patch.object(lyrics_options, "search_youtube_music", return_value=[]),
        patch.object(lyrics_options, "search_lrclib", return_value=[]),
    ):
        found = find_options(SONG)

    assert sorted(asked) == [
        ("Genius", False, True),
        ("Megalobiz", True, False),
        ("Musixmatch", True, False),
        ("NetEase", True, False),
    ]
    assert {(o.source, o.kind) for o in found} == {
        ("musixmatch", "synced"),
        ("netease", "synced"),
        ("megalobiz", "synced"),
        ("genius", "plain"),
    }


def test_a_failing_source_leaves_the_others():
    with (
        patch.object(
            lyrics_options, "search_youtube_music", side_effect=RuntimeError("down")
        ),
        patch.object(
            lyrics_options,
            "search_lrclib",
            return_value=[FoundOption("lrclib", "synced", "[00:01.00]hi")],
        ),
        patch("syncedlyrics.search", return_value=None),
    ):
        found = find_options(SONG)
    assert [o.source for o in found] == ["lrclib"]


def test_the_same_text_from_two_sources_keeps_the_higher_one():
    text = "[00:01.00]same words"
    deduped = dedupe_options(
        [
            FoundOption("netease", "synced", text),
            FoundOption("youtube_music", "synced", text, matched_video=True),
        ]
    )
    assert [o.source for o in deduped] == ["youtube_music"]
