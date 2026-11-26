import { afterEach, describe, expect, it } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import StageKeysCard from "./StageKeysCard";
import { currentStageKeyTable, useStageKeysStore } from "./useStageKeysStore";

const row = (label: string) =>
  screen
    .getByText(label, { selector: "p" })
    .closest("div.flex-col") as HTMLElement;

const pressKey = (code: string) => fireEvent.keyDown(window, { code });

afterEach(() => useStageKeysStore.getState().reset());

describe("StageKeysCard", () => {
  it("binds the next key pressed", () => {
    render(<StageKeysCard />);
    fireEvent.click(within(row("Up")).getByText("Add key"));
    expect(useStageKeysStore.getState().capturing).toBe(true);

    pressKey("Numpad8");
    expect(currentStageKeyTable().up).toEqual(["ArrowUp", "Numpad8"]);
    expect(useStageKeysStore.getState().capturing).toBe(false);
    expect(within(row("Up")).getByText("Numpad 8")).toBeTruthy();
  });

  it("asks before moving a key from another action", () => {
    render(<StageKeysCard />);
    fireEvent.click(within(row("Play / pause")).getByText("Add key"));
    pressKey("Enter");
    expect(currentStageKeyTable().enter).toContain("Enter");

    fireEvent.click(screen.getByText("Move"));
    expect(currentStageKeyTable().playPause).toEqual(["Space", "Enter"]);
    expect(currentStageKeyTable().enter).toEqual(["NumpadEnter"]);
  });

  it("won't take an action's only key", () => {
    render(<StageKeysCard />);
    fireEvent.click(within(row("Songbook")).getByText("Add key"));
    pressKey("KeyF");
    expect(screen.getByText(/F is the only key for Full screen/)).toBeTruthy();
    expect(currentStageKeyTable().songbook).toEqual(["KeyL"]);
  });

  it("cancels on Escape, binding nothing", () => {
    render(<StageKeysCard />);
    fireEvent.click(within(row("Down")).getByText("Add key"));
    pressKey("Escape");
    expect(useStageKeysStore.getState().capturing).toBe(false);
    expect(currentStageKeyTable().down).toEqual(["ArrowDown"]);
  });

  it("removes a key, but never the last one or Escape", () => {
    render(<StageKeysCard />);
    fireEvent.click(screen.getByLabelText("Remove Backspace from Back"));
    expect(currentStageKeyTable().back).toEqual(["Escape"]);
    expect(screen.queryByLabelText("Remove Escape from Back")).toBeNull();
    expect(screen.queryByLabelText("Remove F from Full screen")).toBeNull();
  });
});
