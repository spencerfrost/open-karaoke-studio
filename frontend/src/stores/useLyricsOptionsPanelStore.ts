/**
 * Whether the lyrics options panel is open on this screen, and in which mode.
 *
 * Opened by this screen's own buttons, or by a phone in the session
 * (`lyrics_options_opened`): the panel shows on the TV, for whoever has the
 * mouse there.
 */

import { create } from "zustand";

import type { LyricsOptionsMode } from "@/services/sessionWebSocketService";

interface LyricsOptionsPanelState {
  open: boolean;
  mode: LyricsOptionsMode;
  openPanel: (mode: LyricsOptionsMode) => void;
  closePanel: () => void;
}

export const useLyricsOptionsPanelStore = create<LyricsOptionsPanelState>(
  (set) => ({
    open: false,
    mode: "words",
    openPanel: (mode) => set({ open: true, mode }),
    closePanel: () => set({ open: false }),
  }),
);
