import { afterEach, describe, expect, it, vi } from "vitest";
import { renderHook } from "@testing-library/react";
import { useStageKeys } from "./useStageKeys";
import { useStageKeysStore } from "./useStageKeysStore";

const down = (code: string, init: KeyboardEventInit = {}) => {
  const e = new KeyboardEvent("keydown", { code, cancelable: true, ...init });
  window.dispatchEvent(e);
  return e;
};
const up = (code: string) =>
  window.dispatchEvent(new KeyboardEvent("keyup", { code }));

afterEach(() => {
  useStageKeysStore.getState().reset();
  useStageKeysStore.getState().setCapturing(false);
});

describe("useStageKeys", () => {
  it("runs the action and keeps the key from the browser", () => {
    const enter = vi.fn();
    renderHook(() => useStageKeys(true, { enter }));
    const e = down("Enter");
    expect(enter).toHaveBeenCalledOnce();
    expect(e.defaultPrevented).toBe(true);
  });

  it("leaves a key the handler didn't use to the browser", () => {
    renderHook(() => useStageKeys(true, { playPause: () => false }));
    expect(down("Space").defaultPrevented).toBe(false);
  });

  it("ignores held-key repeats unless asked", () => {
    const back = vi.fn();
    const upPress = vi.fn();
    renderHook(() =>
      useStageKeys(true, { back, up: { press: upPress, repeat: true } }),
    );
    down("Escape");
    down("Escape", { repeat: true });
    expect(back).toHaveBeenCalledOnce();
    down("ArrowUp");
    down("ArrowUp", { repeat: true });
    expect(upPress).toHaveBeenCalledTimes(2);
  });

  it("calls release on keyup and on window blur", () => {
    const release = vi.fn();
    renderHook(() =>
      useStageKeys(true, { down: { press: () => {}, release } }),
    );
    down("ArrowDown");
    up("ArrowDown");
    expect(release).toHaveBeenCalledOnce();

    down("ArrowDown");
    window.dispatchEvent(new Event("blur"));
    expect(release).toHaveBeenCalledTimes(2);
  });

  it("releases a held key when it stops listening", () => {
    const release = vi.fn();
    const { rerender } = renderHook(
      ({ active }) =>
        useStageKeys(active, { up: { press: () => {}, release } }),
      { initialProps: { active: true } },
    );
    down("ArrowUp");
    rerender({ active: false });
    expect(release).toHaveBeenCalledOnce();
  });

  it("does nothing while inactive", () => {
    const enter = vi.fn();
    renderHook(() => useStageKeys(false, { enter }));
    down("Enter");
    expect(enter).not.toHaveBeenCalled();
  });

  it("does nothing while settings is capturing a key", () => {
    const enter = vi.fn();
    renderHook(() => useStageKeys(true, { enter }));
    useStageKeysStore.getState().setCapturing(true);
    expect(down("Enter").defaultPrevented).toBe(false);
    expect(enter).not.toHaveBeenCalled();
  });

  it("follows a remap made after it started listening", () => {
    const upPress = vi.fn();
    renderHook(() => useStageKeys(true, { up: upPress }));
    useStageKeysStore.getState().addKey("up", "Numpad8");
    down("Numpad8");
    expect(upPress).toHaveBeenCalledOnce();
  });
});
