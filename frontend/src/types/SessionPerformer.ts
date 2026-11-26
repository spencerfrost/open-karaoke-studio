import type { Song } from "./Song";

export interface SessionPerformer {
  id: number;
  name: string;
  seat: number;
  is_active: boolean;
}

/** One song from a performer's history, across every night they've sung. */
export interface SungSong {
  song: Song;
  times_sung: number;
  /** ISO timestamp with a UTC offset. */
  last_sung_at: string;
}
