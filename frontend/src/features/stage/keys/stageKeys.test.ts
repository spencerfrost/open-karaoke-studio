import { afterEach, describe, expect, it } from "vitest";
import {
  DEFAULT_STAGE_KEYS,
  keyLabel,
  stageActionFor,
  stageKeyTable,
  type StageKeyEvent,
} from "./stageKeys";

const press = (
  code: string,
  target: EventTarget | null = document.body,
  mods: Partial<Pick<StageKeyEvent, "ctrlKey" | "metaKey" | "altKey">> = {},
): StageKeyEvent => ({
  code,
  target,
  ctrlKey: false,
  metaKey: false,
  altKey: false,
  ...mods,
});

const mount = (html: string): HTMLElement => {
  document.body.innerHTML = html;
  return document.querySelector("[data-target]") as HTMLElement;
};

const table = DEFAULT_STAGE_KEYS;

afterEach(() => {
  document.body.innerHTML = "";
});

describe("stageActionFor", () => {
  it("maps the default keys to their actions", () => {
    expect(stageActionFor(press("ArrowUp"), table)).toBe("up");
    expect(stageActionFor(press("NumpadEnter"), table)).toBe("enter");
    expect(stageActionFor(press("Backspace"), table)).toBe("back");
    expect(stageActionFor(press("Space"), table)).toBe("playPause");
    expect(stageActionFor(press("KeyL"), table)).toBe("songbook");
    expect(stageActionFor(press("KeyQ"), table)).toBeNull();
  });

  it("never takes a Ctrl, Alt or Cmd combo", () => {
    expect(stageActionFor(press("KeyL", null, { ctrlKey: true }), table)).toBe(
      null,
    );
    expect(stageActionFor(press("KeyF", null, { metaKey: true }), table)).toBe(
      null,
    );
    expect(
      stageActionFor(press("ArrowUp", null, { altKey: true }), table),
    ).toBeNull();
  });

  it.each([
    ["input", "<input data-target />"],
    ["textarea", "<textarea data-target></textarea>"],
    ["select", "<select data-target></select>"],
  ])("leaves typing in a %s alone, except Escape for Back", (_, html) => {
    const field = mount(html);
    expect(stageActionFor(press("KeyL", field), table)).toBeNull();
    expect(stageActionFor(press("Backspace", field), table)).toBeNull();
    expect(stageActionFor(press("ArrowDown", field), table)).toBeNull();
    expect(stageActionFor(press("Escape", field), table)).toBe("back");
  });

  it("treats contenteditable as a text field", () => {
    const el = mount("<div data-target></div>");
    // jsdom has no layout, so isContentEditable never turns on by itself.
    Object.defineProperty(el, "isContentEditable", { value: true });
    expect(stageActionFor(press("KeyE", el), table)).toBeNull();
  });

  it("leaves dialogs and sliders their own keys", () => {
    const inDialog = mount(
      "<div role='dialog'><button data-target>OK</button></div>",
    );
    expect(stageActionFor(press("Escape", inDialog), table)).toBeNull();
    expect(stageActionFor(press("ArrowUp", inDialog), table)).toBeNull();

    const slider = mount("<span role='slider' data-target></span>");
    expect(stageActionFor(press("ArrowLeft", slider), table)).toBeNull();
  });

  it("leaves Enter to a focused button, link or role=button", () => {
    for (const html of [
      "<button data-target>Go</button>",
      "<a href='#' data-target>Go</a>",
      "<div role='button' data-target>Go</div>",
      "<button><span data-target>Go</span></button>",
    ]) {
      const el = mount(html);
      expect(stageActionFor(press("Enter", el), table)).toBeNull();
      expect(stageActionFor(press("NumpadEnter", el), table)).toBeNull();
      // Other keys still reach the stage.
      expect(stageActionFor(press("ArrowDown", el), table)).toBe("down");
    }
  });

  it("follows a remapped table", () => {
    const remapped = stageKeyTable({ up: ["ArrowUp", "Numpad8"] });
    expect(stageActionFor(press("Numpad8"), remapped)).toBe("up");
    expect(stageActionFor(press("ArrowUp"), remapped)).toBe("up");
  });

  it("keeps Escape as Back whatever the table says", () => {
    const stripped = stageKeyTable({ back: ["Backspace"] });
    expect(stageActionFor(press("Escape"), stripped)).toBe("back");
  });
});

describe("keyLabel", () => {
  it.each([
    ["KeyL", "L"],
    ["Digit3", "3"],
    ["Numpad8", "Numpad 8"],
    ["NumpadEnter", "Numpad Enter"],
    ["NumpadAdd", "Numpad +"],
    ["ArrowUp", "↑"],
    ["Space", "Space"],
    ["PageUp", "Page Up"],
    ["Backspace", "Backspace"],
  ])("names %s as %s", (code, label) => {
    expect(keyLabel(code)).toBe(label);
  });
});
