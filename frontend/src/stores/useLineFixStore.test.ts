import { describe, expect, it } from "vitest";

import { editorRole, fixBlockAround } from "./useLineFixStore";

const line = (timestamp: number, content: string) => ({
  timestamp,
  content,
  isBlank: content.trim() === "",
});

const LINES = [
  line(1000, "First"),
  line(2000, "Second"),
  line(3000, "Third"),
  line(4000, ""),
  line(5000, "After the break"),
];

describe("fixBlockAround", () => {
  it("takes the sung lines right before and after", () => {
    const block = fixBlockAround(LINES, 1);
    expect(block?.lines.map((l) => l.content)).toEqual([
      "First",
      "Second",
      "Third",
    ]);
    expect(block?.focus).toBe(1);
  });

  it("stops at a break and at the ends of the song", () => {
    expect(fixBlockAround(LINES, 0)?.lines.map((l) => l.content)).toEqual([
      "First",
      "Second",
    ]);
    expect(fixBlockAround(LINES, 0)?.focus).toBe(0);
    expect(fixBlockAround(LINES, 2)?.lines.map((l) => l.content)).toEqual([
      "Second",
      "Third",
    ]);
    expect(fixBlockAround(LINES, 4)?.lines.map((l) => l.content)).toEqual([
      "After the break",
    ]);
    expect(fixBlockAround(LINES, 3)).toBeNull();
  });
});

describe("editorRole", () => {
  it("shows the editor on the focused line and hides its neighbours", () => {
    const editing = fixBlockAround(LINES, 1);
    expect(editorRole(editing, LINES[1])).toBe("editor");
    expect(editorRole(editing, LINES[0])).toBe("hidden");
    expect(editorRole(editing, LINES[2])).toBe("hidden");
    expect(editorRole(editing, LINES[4])).toBeNull();
    expect(editorRole(null, LINES[1])).toBeNull();
  });
});
