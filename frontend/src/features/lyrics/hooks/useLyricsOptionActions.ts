/**
 * Switching the current song's lyrics: pick an option, go to the next one,
 * undo. The TV rail, the options panel and the phone all switch the same way,
 * so the mutations and their toasts live here.
 */

import { useCallback } from "react";
import { toast } from "sonner";

import {
  useNextLyricsOption,
  useUseLyricsOption,
  type LyricsOption,
  type LyricsOptionVia,
  type LyricsTiming,
  type UseLyricsOptionResult,
} from "@/hooks/api/useLyricsOptions";
import { useKaraokePlayerStore } from "@/stores/useKaraokePlayerStore";

export function useLyricsOptionActions(songId: string | null) {
  const useOption = useUseLyricsOption();
  const nextOption = useNextLyricsOption();

  const announce = useCallback(
    (result: UseLyricsOptionResult, via: LyricsOptionVia) => {
      const { option, previousOptionId, previousTiming, timingQueued } = result;
      const what = timingQueued
        ? `${option.label} lyrics — timing them to the singing`
        : `${option.label} lyrics`;
      toast.success(`Now showing ${what}`, {
        duration: 8000,
        action:
          previousOptionId !== null && via !== "undo" && songId
            ? {
                label: "Undo",
                onClick: () =>
                  useOption.mutate(
                    {
                      songId,
                      optionId: previousOptionId,
                      // A shift the option has no record of is left to the server.
                      timing: previousTiming === "found" ? "found" : undefined,
                      via: "undo",
                    },
                    {
                      onError: (error) =>
                        toast.error(`Couldn't undo: ${error.message}`),
                    },
                  ),
              }
            : undefined,
      });
    },
    [songId, useOption],
  );

  /** Show `option`; with `restart`, start the song again from the top. */
  const pick = useCallback(
    (
      option: LyricsOption,
      via: LyricsOptionVia,
      {
        timing,
        restart = false,
        onDone,
      }: {
        timing?: LyricsTiming;
        restart?: boolean;
        onDone?: () => void;
      } = {},
    ) => {
      if (!songId) return;
      useOption.mutate(
        { songId, optionId: option.id, timing, via },
        {
          onSuccess: (result) => {
            announce(result, via);
            if (restart) useKaraokePlayerStore.getState().seek(0);
            onDone?.();
          },
          onError: (error) =>
            toast.error(`Couldn't switch lyrics: ${error.message}`),
        },
      );
    },
    [songId, useOption, announce],
  );

  /** The next lyrics by confidence, no questions asked. */
  const next = useCallback(() => {
    if (!songId) return;
    nextOption.mutate(
      { songId },
      {
        onSuccess: (result) => {
          if ("none" in result) {
            toast("No other lyrics found for this song");
            return;
          }
          announce(result, "next");
        },
        onError: (error) =>
          toast.error(`Couldn't switch lyrics: ${error.message}`),
      },
    );
  }, [songId, nextOption, announce]);

  return {
    pick,
    next,
    isSwitching: useOption.isPending || nextOption.isPending,
  };
}
