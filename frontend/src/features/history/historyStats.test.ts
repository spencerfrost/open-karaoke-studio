import { describe, expect, it } from "vitest";
import type { PerformanceHistoryItem } from "@/hooks/api/usePerformanceHistory";
import {
  DEFAULT_FILTERS,
  filterPerformances,
  groupBySinger,
  groupBySong,
  singerOptions,
} from "./historyStats";

let nextId = 1;
function sung(
  singer: string,
  songId: string | null,
  performedAt: string,
): PerformanceHistoryItem {
  return {
    id: nextId++,
    song_id: songId,
    song_title: songId ? `Title ${songId}` : null,
    artist: songId ? `Artist ${songId}` : null,
    singer_name: singer,
    session_code: "AAAA",
    performed_at: performedAt,
  };
}

const ROWS = [
  sung("Jess", "a", "2026-11-01T02:00:00+00:00"),
  sung("jess ", "a", "2026-11-08T02:00:00+00:00"),
  sung("Jess", "b", "2026-11-09T02:00:00+00:00"),
  sung("Spencer", "a", "2026-11-10T02:00:00+00:00"),
  sung("Spencer", null, "2026-11-11T02:00:00+00:00"),
  sung("Unknown Singer", "c", "2026-03-01T02:00:00+00:00"),
];

describe("singerOptions", () => {
  it("merges names that differ only in case and spaces, showing the usual spelling", () => {
    expect(singerOptions(ROWS)).toEqual([
      { key: "jess", name: "Jess", times: 3 },
      { key: "spencer", name: "Spencer", times: 2 },
      { key: "unknown singer", name: "Unknown Singer", times: 1 },
    ]);
  });
});

describe("groupBySinger", () => {
  it("ranks each singer's songs by times sung, leaving deleted songs out", () => {
    const jess = groupBySinger(ROWS).find((s) => s.key === "jess")!;
    expect(jess.times).toBe(3);
    expect(jess.songCount).toBe(2);
    expect(jess.songs.map((s) => [s.songId, s.times])).toEqual([
      ["a", 2],
      ["b", 1],
    ]);
    expect(jess.firstSungAt).toBe("2026-11-01T02:00:00+00:00");
    expect(jess.lastSungAt).toBe("2026-11-09T02:00:00+00:00");

    const spencer = groupBySinger(ROWS).find((s) => s.key === "spencer")!;
    // The deleted song still counts as a performance, but has no row.
    expect(spencer.times).toBe(2);
    expect(spencer.songs).toHaveLength(1);
  });

  it("breaks a tie in times sung by the most recent", () => {
    const rows = [
      sung("Sam", "old", "2026-01-01T00:00:00+00:00"),
      sung("Sam", "new", "2026-02-01T00:00:00+00:00"),
    ];
    expect(groupBySinger(rows)[0].songs.map((s) => s.songId)).toEqual([
      "new",
      "old",
    ]);
  });
});

describe("groupBySong", () => {
  it("counts each song's singers, most times first", () => {
    const a = groupBySong(ROWS).find((s) => s.songId === "a")!;
    expect(a.times).toBe(3);
    expect(a.singers.map((s) => [s.name, s.times])).toEqual([
      ["Jess", 2],
      ["Spencer", 1],
    ]);
    expect(a.lastSungAt).toBe("2026-11-10T02:00:00+00:00");
  });

  it("leaves deleted songs out", () => {
    expect(
      groupBySong(ROWS)
        .map((s) => s.songId)
        .sort(),
    ).toEqual(["a", "b", "c"]);
  });
});

describe("filterPerformances", () => {
  const now = new Date("2026-11-12T00:00:00Z");

  it("counts Unknown Singer unless asked to hide it", () => {
    expect(filterPerformances(ROWS, DEFAULT_FILTERS, now)).toHaveLength(6);
    expect(
      filterPerformances(ROWS, { ...DEFAULT_FILTERS, hideUnknown: true }, now),
    ).toHaveLength(5);
  });

  it("keeps one singer, matched by key", () => {
    const rows = filterPerformances(
      ROWS,
      { ...DEFAULT_FILTERS, singer: "jess" },
      now,
    );
    expect(rows).toHaveLength(3);
  });

  it("keeps only the chosen period", () => {
    const rows = filterPerformances(
      ROWS,
      { ...DEFAULT_FILTERS, period: "30", hideUnknown: false },
      now,
    );
    expect(rows.map((r) => r.performed_at)).not.toContain(
      "2026-03-01T02:00:00+00:00",
    );
    expect(rows).toHaveLength(5);
  });

  it("searches title, artist and singer without case", () => {
    expect(
      filterPerformances(ROWS, { ...DEFAULT_FILTERS, search: "TITLE B" }, now),
    ).toHaveLength(1);
    expect(
      filterPerformances(ROWS, { ...DEFAULT_FILTERS, search: "spenc" }, now),
    ).toHaveLength(2);
  });
});
