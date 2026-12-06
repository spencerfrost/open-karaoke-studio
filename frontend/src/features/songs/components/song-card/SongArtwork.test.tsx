import { describe, expect, it } from "vitest";
import { render, screen } from "@/test/utils";
import type { Song } from "@/types/Song";
import { SongArtwork } from "./SongArtwork";

const song = (fields: Partial<Song> = {}): Song => ({
  id: "song-1",
  title: "Bohemian Rhapsody",
  artist: "Queen",
  status: "processed",
  ...fields,
});

const renderArtwork = (fields: Partial<Song>) =>
  render(
    <SongArtwork
      song={song(fields)}
      artworkUrl={null}
      onPlay={() => {}}
      enablePreview={false}
    />,
  );

describe("SongArtwork", () => {
  it("says when the lyrics were written by AI", () => {
    renderArtwork({ lyricsFromTranscript: true });

    expect(screen.getByText("Lyrics by AI")).toBeInTheDocument();
  });

  it("says nothing about the lyrics when they came from a lyrics site", () => {
    renderArtwork({
      lyricsFromTranscript: false,
      syncedLyrics: "[00:01.00] Is this the real life?",
    });

    expect(screen.queryByText("Lyrics by AI")).not.toBeInTheDocument();
    expect(screen.queryByText("Synced")).not.toBeInTheDocument();
  });
});
