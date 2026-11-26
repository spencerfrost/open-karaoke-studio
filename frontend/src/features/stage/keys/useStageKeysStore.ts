/**
 * useStageKeysStore - this device's stage key mapping.
 *
 * Per device, in the browser: the numpad is plugged into the TV, so the TV's
 * own storage is the place. Its own store rather than a section of
 * useSettingsStore, whose "Reset all settings" would wipe the mapping too.
 *
 * Only changed actions are saved. Every other action reads its defaults, so a
 * new action in a later release arrives with its keys and no migration.
 */

import { create } from "zustand";
import { persist } from "zustand/middleware";
import {
  DEFAULT_STAGE_KEYS,
  LOCKED_KEY,
  STAGE_ACTIONS,
  actionForKey,
  isBindableKey,
  stageKeyTable,
  type StageAction,
  type StageKeyTable,
} from "./stageKeys";

type Overrides = Partial<Record<StageAction, readonly string[]>>;

export type AddKeyResult =
  | { ok: true; table: StageKeyTable }
  | { ok: false; reason: "unbindable" | "already" | "lastKey" };

/**
 * The table with `code` added to `action`. A key on another action moves
 * here, unless it is that action's only key: every action keeps at least one.
 */
export function addStageKey(
  table: StageKeyTable,
  action: StageAction,
  code: string,
): AddKeyResult {
  if (!isBindableKey(code)) return { ok: false, reason: "unbindable" };
  const owner = actionForKey(table, code);
  if (owner === action) return { ok: false, reason: "already" };
  const next = { ...table, [action]: [...table[action], code] };
  if (owner) {
    if (table[owner].length === 1) return { ok: false, reason: "lastKey" };
    next[owner] = table[owner].filter((c) => c !== code);
  }
  return { ok: true, table: next };
}

/** The table without `code` on `action`, or null when it can't be removed. */
export function removeStageKey(
  table: StageKeyTable,
  action: StageAction,
  code: string,
): StageKeyTable | null {
  if (code === LOCKED_KEY) return null;
  if (!table[action].includes(code) || table[action].length === 1) return null;
  return { ...table, [action]: table[action].filter((c) => c !== code) };
}

const sameKeys = (a: readonly string[], b: readonly string[]) =>
  a.length === b.length && a.every((c) => b.includes(c));

/** The actions that differ from their defaults: what gets saved. */
export function overridesOf(table: StageKeyTable): Overrides {
  const out: Overrides = {};
  for (const action of STAGE_ACTIONS) {
    if (!sameKeys(table[action], DEFAULT_STAGE_KEYS[action])) {
      out[action] = table[action];
    }
  }
  return out;
}

interface StageKeysState {
  overrides: Overrides;
  /**
   * True while settings waits for "press the key you want". The stage acts on
   * no key until it is done.
   */
  capturing: boolean;
  setCapturing: (capturing: boolean) => void;
  addKey: (action: StageAction, code: string) => AddKeyResult;
  removeKey: (action: StageAction, code: string) => void;
  reset: () => void;
}

export const useStageKeysStore = create<StageKeysState>()(
  persist(
    (set, get) => ({
      overrides: {},
      capturing: false,
      setCapturing: (capturing) => set({ capturing }),
      addKey: (action, code) => {
        const result = addStageKey(
          stageKeyTable(get().overrides),
          action,
          code,
        );
        if (result.ok) set({ overrides: overridesOf(result.table) });
        return result;
      },
      removeKey: (action, code) => {
        const next = removeStageKey(
          stageKeyTable(get().overrides),
          action,
          code,
        );
        if (next) set({ overrides: overridesOf(next) });
      },
      reset: () => set({ overrides: {} }),
    }),
    {
      name: "openKaraokeStageKeys",
      version: 1,
      partialize: (state) => ({ overrides: state.overrides }),
    },
  ),
);

/** The current table, for reading inside an event listener. */
export const currentStageKeyTable = (): StageKeyTable =>
  stageKeyTable(useStageKeysStore.getState().overrides);
