/**
 * useStageKeys - the stage's one keyboard listener.
 *
 * A screen says what each action does there; the table in stageKeys says
 * which keys those are, and stageActionFor decides whether a press is the
 * stage's at all. Bound on the window, so nothing has to hold focus: a singer
 * who clicked a button with the mic-stand mouse can still arrow away.
 *
 * `active: false` removes the listener rather than muting it, so two screens
 * can never both handle one key press.
 */

import { useEffect, useRef } from "react";
import { stageActionFor, type StageAction } from "./stageKeys";
import { currentStageKeyTable, useStageKeysStore } from "./useStageKeysStore";

/** Return false when the press wasn't used, so the browser keeps the key. */
type Press = () => void | false;

interface ActionSpec {
  press: Press;
  /** Called on keyup of the key that pressed it (or when the window blurs). */
  release?: () => void;
  /** Let held-key repeats through. Off by default. */
  repeat?: boolean;
}

export type StageKeyHandlers = Partial<
  Record<StageAction, Press | ActionSpec | undefined>
>;

const specOf = (h: Press | ActionSpec | undefined): ActionSpec | null =>
  h === undefined ? null : typeof h === "function" ? { press: h } : h;

export function useStageKeys(active: boolean, handlers: StageKeyHandlers) {
  // Bound once per activation; the ref gives the listener the latest handlers.
  const handlersRef = useRef(handlers);
  handlersRef.current = handlers;

  useEffect(() => {
    if (!active) return;

    // Keys that pressed an action with a release, until their keyup.
    const held = new Map<string, StageAction>();
    const release = (code: string) => {
      const action = held.get(code);
      if (!action) return;
      held.delete(code);
      specOf(handlersRef.current[action])?.release?.();
    };
    const releaseAll = () => [...held.keys()].forEach(release);

    const handleKeyDown = (e: KeyboardEvent) => {
      if (useStageKeysStore.getState().capturing) return;
      const action = stageActionFor(e, currentStageKeyTable());
      if (!action) return;
      const spec = specOf(handlersRef.current[action]);
      if (!spec) return;
      if (e.repeat && !spec.repeat) {
        // Still the stage's key: don't let it scroll the page either.
        e.preventDefault();
        return;
      }
      if (spec.press() === false) return;
      e.preventDefault();
      if (spec.release) held.set(e.code, action);
    };
    const handleKeyUp = (e: KeyboardEvent) => release(e.code);

    window.addEventListener("keydown", handleKeyDown);
    window.addEventListener("keyup", handleKeyUp);
    // A key released while the window isn't focused never sends keyup.
    window.addEventListener("blur", releaseAll);
    return () => {
      releaseAll();
      window.removeEventListener("keydown", handleKeyDown);
      window.removeEventListener("keyup", handleKeyUp);
      window.removeEventListener("blur", releaseAll);
    };
  }, [active]);
}
