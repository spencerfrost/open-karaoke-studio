import { describe, expect, it } from "vitest";

import type { LyricsOption } from "@/hooks/api/useLyricsOptions";

import { timingColumns, wordsColumns } from "./lyricsOptionColumns";

const VERSE =
  "[00:10.00]Sometimes I feel the fear of\n[00:13.00]Uncertainty stinging clear";

const option = (id: number, fields: Partial<LyricsOption>): LyricsOption => ({
  id,
  label: `Source ${id}`,
  source: "lrclib",
  provider: null,
  kind: "synced",
  status: "timed",
  confidence: 0.7,
  wordsKey: `key-${id}`,
  matchedVideo: false,
  isCurrent: false,
  shownTiming: null,
  timed: true,
  lrc: VERSE,
  shiftedLrc: null,
  shift: null,
  plain: null,
  ...fields,
});

const current = option(1, { isCurrent: true, shownTiming: "found" });
const ids = (columns: { option: LyricsOption }[]) =>
  columns.map((c) => c.option.id);

describe("timingColumns", () => {
  it("offers copies whose words nearly match, not other lyrics or plain ones", () => {
    const columns = timingColumns([
      current,
      option(2, {
        lrc: `${VERSE.replace("10.00", "11.00")}\n[00:20.00]Doo doo`,
      }),
      option(3, { lrc: "[00:10.00]Entirely different song words here" }),
      option(4, { kind: "plain", lrc: null, plain: "Sometimes I feel" }),
      option(5, { lrc: VERSE }), // the same file again
    ]);

    expect(ids(columns)).toEqual([1, 2]);
    expect(columns[0].onScreen).toBe(true);
    expect(columns[1].note).toBe("A few words differ");
  });

  it("offers the timing without the shift when the shift is on screen", () => {
    const shifted = VERSE.replace("10.00", "12.00");
    const columns = timingColumns([
      { ...current, shownTiming: "shifted", shiftedLrc: shifted, shift: 2 },
    ]);

    expect(columns.map((c) => [c.lrc, c.onScreen, c.timing])).toEqual([
      [shifted, true, undefined],
      [VERSE, false, "found"],
    ]);
    expect(columns[1].title).toBe("Source 1, 2.0 s earlier");
  });
});

describe("wordsColumns", () => {
  it("shows one column per different text", () => {
    const columns = wordsColumns([
      current,
      option(2, { wordsKey: "key-1" }),
      option(3, {}),
      option(4, { wordsKey: "key-3" }),
    ]);

    expect(ids(columns)).toEqual([1, 3]);
  });
});
