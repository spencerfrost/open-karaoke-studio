/**
 * stageKeys - which physical key does what on the stage, and when a key
 * press is the stage's at all.
 *
 * Screens never look at a key. They bind named actions (useStageKeys), and
 * this table says which keys trigger each one. The table is data so the host
 * can remap it in settings (useStageKeysStore), for example onto a numpad
 * plugged into the TV.
 *
 * Keys are physical key codes (`e.code`), never the character typed (`e.key`):
 * a numpad's 8 is "8" with NumLock on and "ArrowUp" with it off, so a mapping
 * saved by character would break the moment NumLock got bumped.
 */

export const STAGE_ACTIONS = [
  "up",
  "down",
  "left",
  "right",
  "enter",
  "back",
  "playPause",
  "songbook",
  "fullscreen",
  "fixLine",
] as const;

export type StageAction = (typeof STAGE_ACTIONS)[number];

/** Each action's keys, as `KeyboardEvent.code` values. */
export type StageKeyTable = Record<StageAction, readonly string[]>;

export const DEFAULT_STAGE_KEYS: StageKeyTable = {
  up: ["ArrowUp"],
  down: ["ArrowDown"],
  left: ["ArrowLeft"],
  right: ["ArrowRight"],
  enter: ["Enter", "NumpadEnter"],
  back: ["Escape", "Backspace"],
  playPause: ["Space"],
  songbook: ["KeyL"],
  fullscreen: ["KeyF"],
  fixLine: ["KeyE"],
};

/** What the settings screen calls each action, in a guest's words. */
export const STAGE_ACTION_LABELS: Record<StageAction, string> = {
  up: "Up",
  down: "Down",
  left: "Left",
  right: "Right",
  enter: "OK",
  back: "Back",
  playPause: "Play / pause",
  songbook: "Songbook",
  fullscreen: "Full screen",
  fixLine: "Fix this line",
};

/**
 * Always Back, on every table. The browser leaves full screen on Escape and
 * the page can't stop it, and it is how anyone typing gets out of a field —
 * so it is never moved, removed or given to another action.
 */
export const LOCKED_KEY = "Escape";

/**
 * Keys that can't be bound: Escape (see LOCKED_KEY), Tab (moves focus),
 * NumLock (a toggle, and the thing this table exists to survive), and the
 * modifiers on their own, since a combo is never a stage key.
 */
const UNBINDABLE = new Set([
  "Escape",
  "Tab",
  "NumLock",
  "CapsLock",
  "ShiftLeft",
  "ShiftRight",
  "ControlLeft",
  "ControlRight",
  "AltLeft",
  "AltRight",
  "MetaLeft",
  "MetaRight",
  "OSLeft",
  "OSRight",
]);

export const isBindableKey = (code: string): boolean =>
  code !== "" && !UNBINDABLE.has(code);

/** The action a key is bound to, or null. */
export function actionForKey(
  table: StageKeyTable,
  code: string,
): StageAction | null {
  for (const action of STAGE_ACTIONS) {
    if (table[action].includes(code)) return action;
  }
  return null;
}

/** The table with the host's changes laid over the defaults. */
export function stageKeyTable(
  overrides: Partial<Record<StageAction, readonly string[]>>,
): StageKeyTable {
  return { ...DEFAULT_STAGE_KEYS, ...overrides };
}

const NUMPAD_SYMBOLS: Record<string, string> = {
  Add: "+",
  Subtract: "−",
  Multiply: "×",
  Divide: "÷",
  Decimal: ".",
  Comma: ",",
  Equal: "=",
};

const ARROWS: Record<string, string> = {
  ArrowUp: "↑",
  ArrowDown: "↓",
  ArrowLeft: "←",
  ArrowRight: "→",
};

/** A key's name for a chip in settings: "Numpad 8", "↑", "L", "Page Up". */
export function keyLabel(code: string): string {
  if (ARROWS[code]) return ARROWS[code];
  const letter = /^Key([A-Z])$/.exec(code);
  if (letter) return letter[1];
  const digit = /^Digit(\d)$/.exec(code);
  if (digit) return digit[1];
  const numpad = /^Numpad(.+)$/.exec(code);
  if (numpad) return `Numpad ${NUMPAD_SYMBOLS[numpad[1]] ?? numpad[1]}`;
  return code.replace(/([a-z])([A-Z0-9])/g, "$1 $2");
}

export const isTextEntry = (el: HTMLElement): boolean =>
  ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName) || el.isContentEditable;

/** The parts of a KeyboardEvent the guard reads. */
export type StageKeyEvent = Pick<
  KeyboardEvent,
  "code" | "ctrlKey" | "metaKey" | "altKey" | "target"
>;

/**
 * The stage action a key press means, or null when it isn't the stage's.
 * The same rules on every screen:
 *
 * - Ctrl/Alt/Cmd combos are never stage keys.
 * - While typing in a field, the only action is Back, and only from Escape
 *   (Backspace deletes text, and an L is just an L).
 * - Dialogs and sliders keep their own keys.
 * - A focused button, link or role=button keeps Enter, so a mouse click
 *   followed by Enter doesn't fire twice.
 *
 * Held-key repeats are the hook's call, since some handlers want them.
 */
export function stageActionFor(
  e: StageKeyEvent,
  table: StageKeyTable,
): StageAction | null {
  if (e.ctrlKey || e.metaKey || e.altKey) return null;
  const t = e.target instanceof HTMLElement ? e.target : null;
  if (t && isTextEntry(t)) return e.code === LOCKED_KEY ? "back" : null;
  // Radix preventDefaults its own arrow handling but never stops
  // propagation, so a focused slider thumb or an open dialog would move AND
  // run the stage's keys.
  if (t?.closest("[role='dialog'], [role='slider']")) return null;
  // The browser clicks a focused button on Enter whatever the table says.
  if (
    (e.code === "Enter" || e.code === "NumpadEnter") &&
    t?.closest("button, a, [role='button']")
  ) {
    return null;
  }
  if (e.code === LOCKED_KEY) return "back";
  return actionForKey(table, e.code);
}
