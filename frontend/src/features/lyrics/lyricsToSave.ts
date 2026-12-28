import type { SongDetail } from "@/types/Song";

/**
 * Both halves of a song's lyrics, for a save that replaces them.
 *
 * A half that's missing is sent as "", which clears it. Left undefined it would
 * be dropped from the request, and the old words would stay on the song.
 */
export function lyricsToSave({
  plainLyrics,
  syncedLyrics,
}: Partial<Pick<SongDetail, "plainLyrics" | "syncedLyrics">>) {
  return { plainLyrics: plainLyrics ?? "", syncedLyrics: syncedLyrics ?? "" };
}

/** Said after a paste, since the words only light up once they're timed. */
export const PASTED_LYRICS_SAVED =
  "Lyrics saved. They'll light up once they're timed to the singing.";
