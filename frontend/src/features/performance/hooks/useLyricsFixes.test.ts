import { renderHook } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { useLyricsFixes } from "./useLyricsFixes";

const mutate = vi.hoisted(() => vi.fn());
vi.mock("@/stores/useKaraokePlayerStore", () => ({
  selectCurrentSongId: () => "s1",
  useKaraokePlayerStore: (pick: (state: object) => unknown) =>
    pick({ lyricsOffset: 0, setLyricsOffset: vi.fn() }),
}));
vi.mock("@/hooks/api/useSongs", () => ({
  useSongs: () => ({
    useSong: () => ({ data: { id: "s1", title: "Humming", artist: "Nobody" } }),
    useUpdateSong: () => ({ mutate, isPending: false }),
  }),
}));
vi.mock("@/hooks/api/useLyricsReports", () => ({
  useReportLyrics: () => ({ mutate: vi.fn(), isPending: false }),
}));

beforeEach(() => mutate.mockClear());
const sent = () => JSON.parse(JSON.stringify(mutate.mock.calls[0][0]));

it("replaces a song's timed lyrics when words are pasted", () => {
  const { result } = renderHook(() => useLyricsFixes());
  result.current.applyPaste("la la la");
  expect(sent()).toEqual({
    id: "s1",
    plainLyrics: "la la la",
    syncedLyrics: "",
  });
});

it("replaces them when a search result only has plain words", () => {
  const { result } = renderHook(() => useLyricsFixes());
  result.current.applySearchResult({ plainLyrics: "la la la" } as never);
  expect(sent()).toEqual({
    id: "s1",
    plainLyrics: "la la la",
    syncedLyrics: "",
  });
});
