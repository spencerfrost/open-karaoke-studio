/**
 * Fixing lyrics on the stage: which song may be fixed, which lines are open
 * in the editor, and which line is being sung (for the keyboard's "fix the
 * current line").
 *
 * The editor opens on a line together with the sung lines right before and
 * after it, so a line can be split, joined with its neighbour, or have a
 * word moved to the next line.
 *
 * Local UI state for the one screen showing the stage, so it isn't keyed by
 * session. The stage turns it on for its song; everywhere else the lyrics
 * render with no fix button.
 */

import { create } from "zustand";

/** A lyric line as the screen shows it: its LRC time (ms) and its text. */
export interface FixableLine {
  timestamp: number;
  content: string;
}

/** Sung lines in a row, as the editor shows them; `focus` is the one pointed at. */
export interface FixableBlock {
  lines: FixableLine[];
  focus: number;
}

interface LineFixState {
  /** The song whose lines can be fixed; null hides every fix button. */
  songId: string | null;
  /** The lines open in the editor. */
  editing: FixableBlock | null;
  /** The line being sung right now with its neighbours, kept by the lyrics renderer. */
  activeBlock: FixableBlock | null;
  enable: (songId: string | null) => void;
  startEditing: (block: FixableBlock) => void;
  stopEditing: () => void;
  setActiveBlock: (block: FixableBlock | null) => void;
}

export const useLineFixStore = create<LineFixState>((set, get) => ({
  songId: null,
  editing: null,
  activeBlock: null,
  enable: (songId) => {
    if (get().songId === songId) return;
    // A new song closes the editor: its lines belong to the old one.
    set({ songId, editing: null, activeBlock: null });
  },
  startEditing: (block) => {
    const focused = block.lines[block.focus];
    if (get().songId === null || !focused?.content.trim()) return;
    set({ editing: block });
  },
  stopEditing: () => set({ editing: null }),
  setActiveBlock: (block) => set({ activeBlock: block }),
}));

interface BlockSourceLine extends FixableLine {
  isBlank: boolean;
}

/**
 * The block the editor opens for line `index`: the line, and the sung line
 * right before and right after it. A blank line (a break) between them ends
 * the block, as the server only takes lines in a row.
 */
export function fixBlockAround(
  lines: readonly BlockSourceLine[],
  index: number,
): FixableBlock | null {
  const line = lines[index];
  if (!line || line.isBlank) return null;
  const pick = (l: BlockSourceLine): FixableLine => ({
    timestamp: l.timestamp,
    content: l.content,
  });
  const before = lines[index - 1];
  const after = lines[index + 1];
  const block: FixableLine[] = [];
  if (before && !before.isBlank) block.push(pick(before));
  block.push(pick(line));
  if (after && !after.isBlank) block.push(pick(after));
  return { lines: block, focus: before && !before.isBlank ? 1 : 0 };
}

const sameLine = (a: FixableLine, b: FixableLine): boolean =>
  a.timestamp === b.timestamp && a.content === b.content;

/**
 * What `line` shows while `editing` is open: the editor (the line it opened
 * on), nothing (a neighbour shown inside the editor), or itself (null).
 */
export function editorRole(
  editing: FixableBlock | null,
  line: FixableLine,
): "editor" | "hidden" | null {
  if (!editing) return null;
  const position = editing.lines.findIndex((l) => sameLine(l, line));
  if (position === -1) return null;
  return position === editing.focus ? "editor" : "hidden";
}
