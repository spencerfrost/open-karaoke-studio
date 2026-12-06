import { describe, expect, it } from "vitest";
import { render, screen } from "@/test/utils";
import type { Song } from "@/types/Song";
import { SongInfo } from "./SongInfo";

const song = (fields: Partial<Song> = {}): Song => ({
  id: "song-1",
  title: "Bohemian Rhapsody",
  artist: "Queen",
  status: "processed",
  ...fields,
});

describe("SongInfo", () => {
  it("says when the lyrics were written by AI", () => {
    render(<SongInfo song={song({ lyricsFromTranscript: true })} />);

    expect(screen.getByText("Lyrics by AI")).toBeInTheDocument();
  });

  it("says nothing about AI for lyrics from a lyrics site", () => {
    render(<SongInfo song={song({ lyricsFromTranscript: false })} />);

    expect(screen.queryByText("Lyrics by AI")).not.toBeInTheDocument();
  });
});
