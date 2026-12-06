/**
 * Keeps this screen in step with lyrics changes made elsewhere in the session.
 *
 * - `lyrics_changed`: someone picked other lyrics for a song, so anything
 *   showing it reloads them.
 * - `lyrics_options_opened` / `closed`: a phone asked the TV to open or close
 *   the lyrics options panel. Only the stage renders the panel; elsewhere the
 *   store's flag goes unused.
 */

import { useEffect } from "react";

import { useInvalidateSongLyrics } from "@/hooks/api/useLyricsOptions";
import { sessionWebSocketService } from "@/services/sessionWebSocketService";
import { useLyricsOptionsPanelStore } from "@/stores/useLyricsOptionsPanelStore";

export function useLyricsSessionSync() {
  const invalidate = useInvalidateSongLyrics();

  useEffect(() => {
    const offChanged = sessionWebSocketService.on("lyrics_changed", (data) =>
      invalidate(data.song_id),
    );
    const offOpened = sessionWebSocketService.on(
      "lyrics_options_opened",
      (data) => useLyricsOptionsPanelStore.getState().openPanel(data.mode),
    );
    const offClosed = sessionWebSocketService.on("lyrics_options_closed", () =>
      useLyricsOptionsPanelStore.getState().closePanel(),
    );
    return () => {
      offChanged();
      offOpened();
      offClosed();
    };
  }, [invalidate]);
}
