import { beforeEach, describe, expect, it } from "vitest";
import { DEFAULT_STAGE_KEYS, stageKeyTable } from "./stageKeys";
import {
  addStageKey,
  currentStageKeyTable,
  overridesOf,
  removeStageKey,
  useStageKeysStore,
} from "./useStageKeysStore";

describe("addStageKey", () => {
  it("adds a key alongside the defaults", () => {
    const result = addStageKey(DEFAULT_STAGE_KEYS, "up", "Numpad8");
    expect(result.ok && result.table.up).toEqual(["ArrowUp", "Numpad8"]);
  });

  it("moves a key off the action that had it", () => {
    const result = addStageKey(DEFAULT_STAGE_KEYS, "playPause", "Enter");
    expect(result.ok).toBe(true);
    if (!result.ok) return;
    expect(result.table.playPause).toEqual(["Space", "Enter"]);
    expect(result.table.enter).toEqual(["NumpadEnter"]);
  });

  it("won't take an action's only key", () => {
    expect(addStageKey(DEFAULT_STAGE_KEYS, "songbook", "KeyF")).toEqual({
      ok: false,
      reason: "lastKey",
    });
  });

  it("refuses Escape, Tab, NumLock and bare modifiers", () => {
    for (const code of ["Escape", "Tab", "NumLock", "ShiftLeft", "MetaRight"]) {
      expect(addStageKey(DEFAULT_STAGE_KEYS, "up", code)).toEqual({
        ok: false,
        reason: "unbindable",
      });
    }
  });

  it("says when the key is already there", () => {
    expect(addStageKey(DEFAULT_STAGE_KEYS, "up", "ArrowUp")).toEqual({
      ok: false,
      reason: "already",
    });
  });
});

describe("removeStageKey", () => {
  it("removes one of several keys", () => {
    expect(
      removeStageKey(DEFAULT_STAGE_KEYS, "back", "Backspace")?.back,
    ).toEqual(["Escape"]);
  });

  it("never leaves an action with no key", () => {
    expect(removeStageKey(DEFAULT_STAGE_KEYS, "fullscreen", "KeyF")).toBeNull();
  });

  it("never removes Escape from Back", () => {
    expect(removeStageKey(DEFAULT_STAGE_KEYS, "back", "Escape")).toBeNull();
  });
});

describe("overridesOf", () => {
  it("saves only the actions that differ from their defaults", () => {
    const table = stageKeyTable({ up: ["ArrowUp", "Numpad8"] });
    expect(overridesOf(table)).toEqual({ up: ["ArrowUp", "Numpad8"] });
    expect(overridesOf(DEFAULT_STAGE_KEYS)).toEqual({});
  });

  it("treats the same keys in another order as unchanged", () => {
    const table = stageKeyTable({ back: ["Backspace", "Escape"] });
    expect(overridesOf(table)).toEqual({});
  });
});

describe("useStageKeysStore", () => {
  beforeEach(() => useStageKeysStore.getState().reset());

  it("remaps, and resets to the defaults", () => {
    const { addKey, removeKey, reset } = useStageKeysStore.getState();
    addKey("up", "Numpad8");
    removeKey("up", "ArrowUp");
    expect(currentStageKeyTable().up).toEqual(["Numpad8"]);

    reset();
    expect(currentStageKeyTable()).toEqual(DEFAULT_STAGE_KEYS);
  });

  it("forgets an action once it's back to its defaults", () => {
    const { addKey, removeKey } = useStageKeysStore.getState();
    addKey("up", "Numpad8");
    removeKey("up", "Numpad8");
    expect(useStageKeysStore.getState().overrides).toEqual({});
  });
});
