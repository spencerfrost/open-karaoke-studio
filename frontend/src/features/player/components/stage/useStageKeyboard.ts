/**
 * useStageKeyboard - what the stage keys do on the performance screen.
 *
 * The keyboard is already in the room, so it gets the fixes that matter
 * mid-song: the guide vocal, and nudging the lyrics when they drift. Seeking
 * is left to the transport - it is almost never what anyone wants mid-song,
 * and on the arrow keys it was one stray press away.
 *
 *   Play / pause, OK   play / pause
 *   Up / Down          vocal volume +/- 10% (held keys repeat)
 *   Left / Right       lyrics offset -/+ 100ms (Left = lyrics later)
 *   Songbook           open the songbook (Back or Songbook there comes back)
 *   Fix this line      edit the line being sung (hosts; see useLineFixStore)
 *
 * Which keys those are is the stage key table (features/stage/keys), which
 * the host can remap in settings. Full screen is the shell's, on every
 * screen. Back is not bound here: Escape is Back, and the Fullscreen API makes
 * the browser leave full screen on Escape, so a handler would only shadow it.
 */

import { useStageKeys } from "@/features/stage/keys/useStageKeys";
import { useKaraokePlayerStore } from "@/stores/useKaraokePlayerStore";
import { LYRICS_OFFSET_STEP_MS } from "@/utils/performanceControls";

const VOCAL_STEP = 0.1;

interface UseStageKeyboardOptions {
  onOpenLibrary?: () => void;
  /** Open the editor on the line being sung; absent when fixing is off. */
  onFixCurrentLine?: () => void;
  /**
   * False while another stage screen covers the player: arrowing around a
   * song grid must not be changing the song playing underneath.
   */
  enabled?: boolean;
}

const togglePlay = () => {
  const { isReady, isPlaying, userPlay, userPause } =
    useKaraokePlayerStore.getState();
  if (!isReady) return false;
  if (isPlaying) userPause();
  else userPlay();
};

const nudgeVocal = (by: number) => {
  const { vocalVolume, setVocalVolume } = useKaraokePlayerStore.getState();
  setVocalVolume(Math.min(1, Math.max(0, vocalVolume + by)));
};

const nudgeOffset = (by: number) => {
  const { lyricsOffset, setLyricsOffset } = useKaraokePlayerStore.getState();
  setLyricsOffset(lyricsOffset + by);
};

export const useStageKeyboard = ({
  onOpenLibrary,
  onFixCurrentLine,
  enabled = true,
}: UseStageKeyboardOptions = {}) => {
  useStageKeys(enabled, {
    // Held keys don't repeat into these: the OK that started the song on the
    // confirm screen, still held, must not pause it.
    playPause: togglePlay,
    enter: togglePlay,
    up: { press: () => nudgeVocal(VOCAL_STEP), repeat: true },
    down: { press: () => nudgeVocal(-VOCAL_STEP), repeat: true },
    left: {
      press: () => nudgeOffset(-LYRICS_OFFSET_STEP_MS),
      repeat: true,
    },
    right: {
      press: () => nudgeOffset(LYRICS_OFFSET_STEP_MS),
      repeat: true,
    },
    songbook: onOpenLibrary,
    // The editor's text box takes focus; the handled key is preventDefaulted
    // so it doesn't type itself in there.
    fixLine: onFixCurrentLine,
  });
};
