import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import type { LyricsResult } from "@/features/lyrics/components/LyricsFetchDialog";
import type { SongDetail } from "@/types/Song";
import { LyricsTab } from "./LyricsTab";

const mocks = vi.hoisted(() => ({
  mutate: vi.fn(),
  pick: [] as Array<(result: LyricsResult) => void>,
}));
vi.mock("@/hooks/api/useSongs", () => ({
  useSongs: () => ({
    useUpdateSong: () => ({ mutate: mocks.mutate, isPending: false }),
  }),
}));
vi.mock("@/features/lyrics/components/LyricsFetchDialog", () => ({
  default: (props: { onLyricsSelected: (result: LyricsResult) => void }) => {
    mocks.pick.push(props.onLyricsSelected);
    return null;
  },
}));

beforeEach(() => {
  mocks.mutate.mockClear();
  mocks.pick.length = 0;
});

it("keeps the words of a search result that only has timed lyrics", () => {
  const song = { id: "s1", title: "Humming", artist: "Nobody" } as SongDetail;
  render(
    <QueryClientProvider client={new QueryClient()}>
      <LyricsTab song={song} />
    </QueryClientProvider>,
  );
  const timed = "[00:01.00]la la la";
  // The Plain tab's search is the first of the two.
  mocks.pick[0]({ syncedLyrics: timed } as LyricsResult);
  expect(mocks.mutate.mock.calls[0][0]).toEqual({
    id: "s1",
    plainLyrics: "",
    syncedLyrics: timed,
  });
});
