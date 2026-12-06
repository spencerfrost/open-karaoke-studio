/** The lyrics options panel's columns: which copies each mode puts side by side. */

import type {
  LyricsOption,
  LyricsOptionVia,
  LyricsTiming,
} from "@/hooks/api/useLyricsOptions";

/** One column: an option, or one timing of it. */
export interface LyricsColumn {
  key: string;
  title: string;
  note?: string;
  lrc: string | null;
  plain: string | null;
  onScreen: boolean;
  option: LyricsOption;
  /** Left out: the option's best timing. */
  timing?: LyricsTiming;
  via: LyricsOptionVia;
}

/**
 * How much of two copies' words must match for them to be the same lyrics timed
 * differently. Sources rarely agree on every "ooh", outro or repeat.
 */
const SAME_LYRICS = 0.7;

const ON_SCREEN = "On screen now";

const kindNote = (option: LyricsOption) =>
  option.kind === "plain"
    ? "No timing yet: gets timed when you pick it"
    : option.timed
      ? undefined
      : "Gets lined up with the singing when you pick it";

/** The LRC a pick without a chosen timing would show. */
const bestLrc = (option: LyricsOption) => option.shiftedLrc ?? option.lrc;

const shownLrc = (option: LyricsOption) =>
  option.shownTiming === "found" ? option.lrc : bestLrc(option);

function wordCounts(lrc: string): Map<string, number> {
  const counts = new Map<string, number>();
  const words = lrc
    .replace(/\[[^\]]*\]/g, " ")
    .toLowerCase()
    .replace(/’/g, "'")
    .match(/[\p{L}\p{M}\p{N}']+/gu);
  for (const word of words ?? []) counts.set(word, (counts.get(word) ?? 0) + 1);
  return counts;
}

/** Share of the two texts' words they have in common, 0 to 1. */
export function wordsInCommon(a: string, b: string): number {
  const [countsA, countsB] = [wordCounts(a), wordCounts(b)];
  let shared = 0;
  let total = 0;
  for (const [word, count] of countsA) {
    shared += Math.min(count, countsB.get(word) ?? 0);
    total += count;
  }
  for (const count of countsB.values()) total += count;
  return total === 0 ? 0 : (2 * shared) / total;
}

/** Wrong words: what's on screen, then the most confident copy of each other text. */
export function wordsColumns(options: LyricsOption[]): LyricsColumn[] {
  const current = options.find((o) => o.isCurrent);
  const columns: LyricsColumn[] = [];
  if (current) {
    columns.push({
      key: `current-${current.id}`,
      title: current.label,
      note: ON_SCREEN,
      lrc: shownLrc(current),
      plain: current.plain,
      onScreen: true,
      option: current,
      via: "panel_words",
    });
  }
  const seen = new Set<string | null>([current?.wordsKey ?? null]);
  for (const option of options) {
    if (option.isCurrent) continue;
    const key = option.wordsKey ?? `option-${option.id}`;
    if (seen.has(key)) continue;
    seen.add(key);
    columns.push({
      key: `words-${option.id}`,
      title: option.label,
      note: kindNote(option),
      lrc: bestLrc(option),
      plain: option.plain,
      onScreen: false,
      option,
      via: "panel_words",
    });
  }
  return columns;
}

/** Out of sync: what's on screen, its other timing, then other copies of the same lyrics. */
export function timingColumns(options: LyricsOption[]): LyricsColumn[] {
  const current = options.find((o) => o.isCurrent);
  const currentLrc = current && shownLrc(current);
  if (!current || !currentLrc) return [];

  const columns: LyricsColumn[] = [
    {
      key: `current-${current.id}`,
      title: current.label,
      note: ON_SCREEN,
      lrc: currentLrc,
      plain: null,
      onScreen: true,
      option: current,
      via: "panel_timing",
    },
  ];
  const seen = new Set([currentLrc]);

  if (current.shiftedLrc && current.lrc && current.shift) {
    const shiftShown = currentLrc === current.shiftedLrc;
    // Where the column's lines sit, compared with what's on screen.
    const move = shiftShown ? -current.shift : current.shift;
    const lrc = shiftShown ? current.lrc : current.shiftedLrc;
    seen.add(lrc);
    columns.push({
      key: `other-timing-${current.id}`,
      title: `${current.label}, ${Math.abs(move).toFixed(1)} s ${move > 0 ? "later" : "earlier"}`,
      lrc,
      plain: null,
      onScreen: false,
      option: current,
      timing: shiftShown ? "found" : "shifted",
      via: "panel_timing",
    });
  }

  for (const option of options) {
    const lrc = bestLrc(option);
    if (option.isCurrent || !lrc || seen.has(lrc)) continue;
    const sameWords =
      !!current.wordsKey && option.wordsKey === current.wordsKey;
    if (!sameWords && wordsInCommon(currentLrc, lrc) < SAME_LYRICS) continue;
    seen.add(lrc);
    columns.push({
      key: `timing-${option.id}`,
      title: option.label,
      note: kindNote(option) ?? (sameWords ? undefined : "A few words differ"),
      lrc,
      plain: null,
      onScreen: false,
      option,
      via: "panel_timing",
    });
  }
  return columns;
}
