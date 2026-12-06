/**
 * PhoneLyricsOptions - the lyrics options row on the phone.
 *
 * Wrong words / Out of sync open the comparison panel on the TV, where the
 * columns are big enough to read against the singing, for whoever has the
 * mouse there. Next lyrics and the list switch straight from the phone.
 */

import React, { useCallback } from "react";
import { toast } from "sonner";
import LyricsOptionsRow from "@/features/performance/controls/LyricsOptionsRow";
import {
  sessionWebSocketService,
  type LyricsOptionsMode,
} from "@/services/sessionWebSocketService";
import {
  selectCurrentSongId,
  useKaraokePlayerStore,
} from "@/stores/useKaraokePlayerStore";
import { useLyricsFixes } from "../../hooks/useLyricsFixes";

const PhoneLyricsOptions: React.FC = () => {
  const songId = useKaraokePlayerStore(selectCurrentSongId);
  const { hasLyrics } = useLyricsFixes();

  const openOnTv = useCallback((mode: LyricsOptionsMode) => {
    sessionWebSocketService.openLyricsOptions(mode);
    toast("Opened on the TV: pick the lyrics there");
  }, []);

  if (!songId || !hasLyrics) return null;
  return (
    <LyricsOptionsRow
      songId={songId}
      onOpen={openOnTv}
      size="phone"
      className="shrink-0"
    />
  );
};

export default PhoneLyricsOptions;
