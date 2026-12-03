import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { useKaraokePlayerStore } from "@/stores/useKaraokePlayerStore";
import { useKaraokePlayer } from "./useKaraokePlayer";

const song = { id: "song-1", title: "Song", artist: "Them", duration: 180 };

vi.mock("@/hooks/api/useSongs", () => ({
  useSongs: () => ({
    useSong: () => ({ data: song, isLoading: false, error: null }),
  }),
}));

describe("useKaraokePlayer", () => {
  const load = vi.fn(async () => {});

  beforeEach(() => {
    load.mockClear();
    act(() => {
      useKaraokePlayerStore.setState({
        songId: "song-1",
        isReady: false,
        isLoading: false,
        error: null,
        connect: vi.fn(),
        load,
      });
    });
  });

  it("loads a song the store has switched to but not loaded", () => {
    renderHook(() => useKaraokePlayer("song-1"));
    expect(load).toHaveBeenCalledTimes(1);
  });

  // Prod: a song with no audio files made the stage ask for them ~180 times
  // a second, because each failed load ending re-ran the load.
  it("doesn't load again after a load failed", () => {
    act(() => {
      useKaraokePlayerStore.setState({ error: "This song didn't load." });
    });
    const { result } = renderHook(() => useKaraokePlayer("song-1"));

    expect(load).not.toHaveBeenCalled();
    expect(result.current.error?.message).toBe("This song didn't load.");
  });
});
