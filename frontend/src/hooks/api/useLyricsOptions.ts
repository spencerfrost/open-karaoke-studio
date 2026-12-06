/**
 * A song's lyrics options: every copy of its lyrics the app found, and
 * switching the one on screen. See docs/domains/lyrics-system.md.
 */

import { useCallback } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { apiSend, useApiMutation, useApiQuery } from "@/hooks/api/useApi";

/** As the source had it, or moved by the whole-song shift. */
export type LyricsTiming = "found" | "shifted";

export interface LyricsOption {
  id: number;
  /** "YouTube Music", "LRCLIB", "Written by AI"… */
  label: string;
  source: string;
  /** Who the source got it from ("LyricFind") or its id there. */
  provider: string | null;
  kind: "synced" | "plain";
  status: "found" | "timed" | "untimed";
  confidence: number;
  /** The same words from two sources share it. */
  wordsKey: string | null;
  matchedVideo: boolean;
  isCurrent: boolean;
  /** On the current option: which of its timings is on screen. */
  shownTiming: LyricsTiming | null;
  /** Lined up with the vocals already, so it shows at once when picked. */
  timed: boolean;
  /** LRC to show (timed, or the source's own line times); null for plain. */
  lrc: string | null;
  /** The same LRC moved by a whole-song shift that lined it up better. */
  shiftedLrc: string | null;
  shift: number | null;
  plain: string | null;
}

/** Where a pick was made, recorded with it. */
export type LyricsOptionVia =
  | "panel_words"
  | "panel_timing"
  | "dropdown"
  | "next"
  | "undo";

export interface UseLyricsOptionResult {
  option: LyricsOption;
  previousOptionId: number | null;
  previousTiming: LyricsTiming;
  /** The option had no timing yet; it's being timed in the background. */
  timingQueued: boolean;
}

export const lyricsOptionsKey = (songId: string) =>
  ["lyrics", songId, "options"] as const;

export function useLyricsOptions(songId: string | null, enabled = true) {
  return useApiQuery<LyricsOption[], ReturnType<typeof lyricsOptionsKey>>(
    lyricsOptionsKey(songId ?? ""),
    `lyrics/songs/${songId}/options`,
    { enabled: !!songId && enabled, staleTime: 30_000 },
  );
}

/** Everything that shows a song's lyrics reads these queries. */
export function useInvalidateSongLyrics() {
  const queryClient = useQueryClient();
  return useCallback(
    (songId: string) => {
      queryClient.invalidateQueries({ queryKey: ["songs", songId] });
      queryClient.invalidateQueries({ queryKey: ["lyrics", songId] });
    },
    [queryClient],
  );
}

export function useUseLyricsOption() {
  const invalidate = useInvalidateSongLyrics();
  return useApiMutation<
    UseLyricsOptionResult,
    {
      songId: string;
      optionId: number;
      /** Left out: shifted when the option has a shift. */
      timing?: LyricsTiming;
      via: LyricsOptionVia;
    }
  >("lyrics/songs/:id/options/:option/use", "post", {
    mutationFn: ({ songId, optionId, timing, via }) =>
      apiSend<UseLyricsOptionResult, { timing?: LyricsTiming; via: string }>(
        `lyrics/songs/${songId}/options/${optionId}/use`,
        "post",
        { timing, via },
      ),
    onSuccess: (_data, { songId }) => invalidate(songId),
  });
}

export function useNextLyricsOption() {
  const invalidate = useInvalidateSongLyrics();
  return useApiMutation<
    UseLyricsOptionResult | { none: true },
    { songId: string }
  >("lyrics/songs/:id/options/next", "post", {
    mutationFn: ({ songId }) =>
      apiSend<UseLyricsOptionResult | { none: true }, Record<string, never>>(
        `lyrics/songs/${songId}/options/next`,
        "post",
        {},
      ),
    onSuccess: (_data, { songId }) => invalidate(songId),
  });
}
