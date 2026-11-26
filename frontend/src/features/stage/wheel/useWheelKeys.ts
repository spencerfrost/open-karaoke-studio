/**
 * useWheelKeys - what the stage keys do on the song wheel.
 *
 *   Up / Down     move along the column (hold to scroll, see below)
 *   Left / Right  turn the wheel
 *   OK            pick
 *   Back          back
 *   Songbook      leave song select (the performance screen opens it on the
 *                 same key, so it takes you back)
 *
 * Which keys those are is the stage key table (features/stage/keys).
 *
 * Held Up/Down ignore the OS key repeat, whose rate is the OS's choice and
 * far too slow for 600 artists. The wheel runs its own: one row, a pause,
 * then a climb to top speed over about a second (rates in wheelModel).
 */

import { useRef } from "react";
import { useStageKeys } from "../keys/useStageKeys";
import { WHEEL_TUNING, holdRate } from "./wheelModel";

interface WheelKeyHandlers {
  move: (dir: -1 | 1) => void;
  turn: (dir: -1 | 1) => void;
  enter: () => void;
  back: () => void;
  leave: () => void;
}

interface UseWheelKeysOptions extends WheelKeyHandlers {
  enabled: boolean;
  /**
   * The row animation length while a key is held, or null when released. A
   * row that takes 160ms to slide cannot keep up with 36 rows a second.
   */
  onScrollMs: (ms: number | null) => void;
}

export function useWheelKeys({
  enabled,
  onScrollMs,
  move,
  ...handlers
}: UseWheelKeysOptions) {
  // The hold timer outlives renders; these refs give it the latest of both.
  const moveRef = useRef(move);
  moveRef.current = move;
  const onScrollMsRef = useRef(onScrollMs);
  onScrollMsRef.current = onScrollMs;

  const hold = useRef<{ dir: -1 | 1; timer: number } | null>(null);

  const stopHold = (dir?: -1 | 1) => {
    const h = hold.current;
    // Releasing Up while Down has taken over the hold leaves Down running.
    if (!h || (dir !== undefined && h.dir !== dir)) return;
    window.clearTimeout(h.timer);
    hold.current = null;
    onScrollMsRef.current(null);
  };

  const startHold = (dir: -1 | 1) => {
    stopHold();
    moveRef.current(dir);
    const startedAt = performance.now();
    const tick = () => {
      const h = hold.current;
      if (!h) return;
      const rate = holdRate(
        performance.now() - startedAt - WHEEL_TUNING.holdDelayMs,
      );
      const interval = 1000 / rate;
      onScrollMsRef.current(
        Math.min(WHEEL_TUNING.scrollMs, Math.round(interval * 0.9)),
      );
      moveRef.current(dir);
      h.timer = window.setTimeout(tick, interval);
    };
    hold.current = {
      dir,
      timer: window.setTimeout(tick, WHEEL_TUNING.holdDelayMs),
    };
  };

  // Leaving song select mid-hold releases the key (useStageKeys releases
  // whatever is held when it stops listening), so a hidden wheel never scrolls.
  useStageKeys(enabled, {
    up: { press: () => startHold(-1), release: () => stopHold(-1) },
    down: { press: () => startHold(1), release: () => stopHold(1) },
    left: () => handlers.turn(-1),
    right: () => handlers.turn(1),
    enter: handlers.enter,
    back: handlers.back,
    songbook: handlers.leave,
  });
}
