/**
 * Grouping and filtering for the History page.
 *
 * The page loads every finished performance once (a few thousand rows) and
 * does all of this in the browser, so changing a filter or a sort is instant.
 *
 * A singer is a name, matched the way the roster matches it: trimmed and
 * lower-cased. "Jess" and " jess" are one singer; "Hails" and "Hailey" are two.
 */

import type { PerformanceHistoryItem } from "@/hooks/api/usePerformanceHistory";

/** The name the songbook used when nobody typed one. */
export const UNKNOWN_SINGER_KEY = "unknown singer";

export type Period = "all" | "30" | "90" | "365";

export interface HistoryFilters {
  /** Matches song title, artist or singer name. */
  search: string;
  /** A singer key, or "all". */
  singer: string;
  period: Period;
  hideUnknown: boolean;
}

export const DEFAULT_FILTERS: HistoryFilters = {
  search: "",
  singer: "all",
  period: "all",
  hideUnknown: false,
};

export function singerKey(name: string): string {
  return name.trim().toLowerCase();
}

export interface SingerOption {
  key: string;
  name: string;
  times: number;
}

export interface SongTally {
  songId: string;
  title: string;
  artist: string;
  times: number;
  lastSungAt: string;
}

export interface SingerSummary extends SingerOption {
  /** Different songs, deleted ones left out. */
  songCount: number;
  firstSungAt: string;
  lastSungAt: string;
  /** Most sung first; ties go to the most recent. */
  songs: SongTally[];
}

export interface SingerTally extends SingerOption {
  lastSungAt: string;
}

export interface SongSummary {
  songId: string;
  title: string;
  artist: string;
  times: number;
  firstSungAt: string;
  lastSungAt: string;
  /** Most times first. */
  singers: SingerTally[];
}

const DAY_MS = 24 * 60 * 60 * 1000;

/** Rows that pass every filter. The search ignores case. */
export function filterPerformances(
  items: PerformanceHistoryItem[],
  filters: HistoryFilters,
  now: Date = new Date(),
): PerformanceHistoryItem[] {
  const search = filters.search.trim().toLowerCase();
  const since =
    filters.period === "all"
      ? null
      : now.getTime() - Number(filters.period) * DAY_MS;

  return items.filter((item) => {
    const key = singerKey(item.singer_name);
    if (filters.hideUnknown && key === UNKNOWN_SINGER_KEY) return false;
    if (filters.singer !== "all" && key !== filters.singer) return false;
    if (since !== null && new Date(item.performed_at).getTime() < since) {
      return false;
    }
    if (search) {
      const haystack = [item.song_title, item.artist, item.singer_name]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      if (!haystack.includes(search)) return false;
    }
    return true;
  });
}

/** The spelling used most, for showing a singer whose name varies in case. */
function mostUsedSpelling(spellings: Map<string, number>): string {
  let best = "";
  let bestCount = -1;
  for (const [spelling, count] of spellings) {
    if (count > bestCount) {
      best = spelling;
      bestCount = count;
    }
  }
  return best;
}

function later(a: string, b: string): string {
  return new Date(a) > new Date(b) ? a : b;
}

function earlier(a: string, b: string): string {
  return new Date(a) < new Date(b) ? a : b;
}

function byTimesThenRecent<T extends { times: number; lastSungAt: string }>(
  a: T,
  b: T,
): number {
  return (
    b.times - a.times ||
    new Date(b.lastSungAt).getTime() - new Date(a.lastSungAt).getTime()
  );
}

/** Every singer in `items`, for the singer picker. Most performances first. */
export function singerOptions(items: PerformanceHistoryItem[]): SingerOption[] {
  const singers = new Map<
    string,
    { spellings: Map<string, number>; times: number }
  >();
  for (const item of items) {
    const key = singerKey(item.singer_name);
    const entry = singers.get(key) ?? { spellings: new Map(), times: 0 };
    const spelling = item.singer_name.trim();
    entry.spellings.set(spelling, (entry.spellings.get(spelling) ?? 0) + 1);
    entry.times += 1;
    singers.set(key, entry);
  }
  return [...singers.entries()]
    .map(([key, entry]) => ({
      key,
      name: mostUsedSpelling(entry.spellings),
      times: entry.times,
    }))
    .sort((a, b) => b.times - a.times || a.name.localeCompare(b.name));
}

/** One summary per singer, each with their songs ranked. */
export function groupBySinger(
  items: PerformanceHistoryItem[],
): SingerSummary[] {
  const names = new Map(singerOptions(items).map((s) => [s.key, s.name]));
  const singers = new Map<
    string,
    {
      times: number;
      firstSungAt: string;
      lastSungAt: string;
      songs: Map<string, SongTally>;
    }
  >();

  for (const item of items) {
    const key = singerKey(item.singer_name);
    let singer = singers.get(key);
    if (!singer) {
      singer = {
        times: 0,
        firstSungAt: item.performed_at,
        lastSungAt: item.performed_at,
        songs: new Map(),
      };
      singers.set(key, singer);
    }
    singer.times += 1;
    singer.firstSungAt = earlier(singer.firstSungAt, item.performed_at);
    singer.lastSungAt = later(singer.lastSungAt, item.performed_at);

    if (item.song_id === null) continue;
    const song = singer.songs.get(item.song_id);
    if (song) {
      song.times += 1;
      song.lastSungAt = later(song.lastSungAt, item.performed_at);
    } else {
      singer.songs.set(item.song_id, {
        songId: item.song_id,
        title: item.song_title ?? "",
        artist: item.artist ?? "",
        times: 1,
        lastSungAt: item.performed_at,
      });
    }
  }

  return [...singers.entries()].map(([key, singer]) => ({
    key,
    name: names.get(key) ?? key,
    times: singer.times,
    songCount: singer.songs.size,
    firstSungAt: singer.firstSungAt,
    lastSungAt: singer.lastSungAt,
    songs: [...singer.songs.values()].sort(byTimesThenRecent),
  }));
}

/** One summary per song, with who sang it. Deleted songs are left out. */
export function groupBySong(items: PerformanceHistoryItem[]): SongSummary[] {
  const names = new Map(singerOptions(items).map((s) => [s.key, s.name]));
  const songs = new Map<
    string,
    Omit<SongSummary, "singers"> & { singers: Map<string, SingerTally> }
  >();

  for (const item of items) {
    if (item.song_id === null) continue;
    let song = songs.get(item.song_id);
    if (!song) {
      song = {
        songId: item.song_id,
        title: item.song_title ?? "",
        artist: item.artist ?? "",
        times: 0,
        firstSungAt: item.performed_at,
        lastSungAt: item.performed_at,
        singers: new Map(),
      };
      songs.set(item.song_id, song);
    }
    song.times += 1;
    song.firstSungAt = earlier(song.firstSungAt, item.performed_at);
    song.lastSungAt = later(song.lastSungAt, item.performed_at);

    const key = singerKey(item.singer_name);
    const singer = song.singers.get(key);
    if (singer) {
      singer.times += 1;
      singer.lastSungAt = later(singer.lastSungAt, item.performed_at);
    } else {
      song.singers.set(key, {
        key,
        name: names.get(key) ?? key,
        times: 1,
        lastSungAt: item.performed_at,
      });
    }
  }

  return [...songs.values()].map((song) => ({
    ...song,
    singers: [...song.singers.values()].sort(byTimesThenRecent),
  }));
}
