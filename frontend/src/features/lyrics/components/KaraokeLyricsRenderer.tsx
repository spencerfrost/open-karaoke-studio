/**
 * KaraokeLyricsRenderer - Custom LRC renderer with integrated count-in support
 * Replaces react-lrc with native implementation optimized for karaoke display
 *
 * Features:
 * - Full lyrics list display with smooth auto-scrolling
 * - Vertical centering for all lines (including first/last)
 * - Count-in overlay during instrumental gaps
 * - Responsive sizing and animations
 */

import React, {
  useMemo,
  useRef,
  useLayoutEffect,
  useState,
  useCallback,
} from "react";
import type { ParsedLrcData } from "@/utils/lrcUtils";
import {
  getActiveLineIndex,
  getLineRenderMode,
  getSweepProgress,
  type LineRenderMode,
} from "./activeLineTiming";
import { FixLineButton, LineFixEditor } from "./LineFix";
import {
  editorRole,
  fixBlockAround,
  useLineFixStore,
  type FixableBlock,
} from "@/stores/useLineFixStore";

type ParsedLine = ParsedLrcData["lines"][number];
type InstrumentalInterval = NonNullable<
  ParsedLrcData["instrumentalIntervals"]
>[number];

interface SeekableSpanProps {
  onClick?: () => void;
  role?: "button";
  tabIndex?: number;
  onKeyDown?: (e: React.KeyboardEvent<HTMLSpanElement>) => void;
}

export function getInstrumentalSeparatorLineIndex(
  lines: ParsedLine[],
  targetLineIndex: number | null,
): number | null {
  if (
    targetLineIndex === null ||
    targetLineIndex < 0 ||
    targetLineIndex >= lines.length
  ) {
    return null;
  }

  let separatorLineIndex = targetLineIndex;

  while (separatorLineIndex > 0 && lines[separatorLineIndex - 1]?.isBlank) {
    separatorLineIndex -= 1;
  }

  return separatorLineIndex;
}

export function getInstrumentalTargetLineIndex(
  lines: ParsedLine[],
  interval: InstrumentalInterval,
): number | null {
  if (lines.length === 0) return null;

  const intervalEndMs = interval.end * 1000;
  const TIMESTAMP_EPSILON_MS = 25;
  const intervalEndSec = interval.end;
  const WORD_EPSILON_SEC = 0.03;

  // Primary strategy: use attached alignment words when available.
  // This keeps instrumental placement tied to the same timing source as the
  // interval itself, even if LRC timestamps/indexes drift.
  let wordMatchedIndex: number | null = null;
  let earliestStartAtOrAfterEnd = Number.POSITIVE_INFINITY;

  for (let i = 0; i < lines.length; i++) {
    const words = lines[i].words;
    if (!words || words.length === 0) continue;

    const firstWordStart = words.reduce(
      (minStart, word) => Math.min(minStart, word.start),
      Number.POSITIVE_INFINITY,
    );

    if (firstWordStart >= intervalEndSec - WORD_EPSILON_SEC) {
      if (firstWordStart < earliestStartAtOrAfterEnd) {
        earliestStartAtOrAfterEnd = firstWordStart;
        wordMatchedIndex = i;
      }
    }
  }

  if (wordMatchedIndex !== null) {
    return wordMatchedIndex;
  }

  // Prefer timestamp matching first because it is stable even when backend
  // line indexes use a different namespace (content-only vs raw source lines).
  const exactOrAfterByTime = lines.findIndex(
    (line) => line.timestamp >= intervalEndMs - TIMESTAMP_EPSILON_MS,
  );
  if (exactOrAfterByTime !== -1) {
    return exactOrAfterByTime;
  }

  const sourceLineMatchIndex = lines.findIndex(
    (line) => line.sourceLineIndex === interval.next_line_index,
  );
  if (sourceLineMatchIndex !== -1) {
    return sourceLineMatchIndex;
  }

  if (
    interval.next_line_index >= 0 &&
    interval.next_line_index < lines.length
  ) {
    return interval.next_line_index;
  }

  return null;
}

interface InstrumentalProgressState {
  progress: number;
  isLeadIn: boolean;
  isActiveWindow: boolean;
}

export function getInstrumentalProgressState(
  interval: InstrumentalInterval,
  currentTimeSec: number,
): InstrumentalProgressState {
  const leadInStart = Math.min(interval.lead_in_start, interval.start);

  if (currentTimeSec <= leadInStart) {
    return {
      progress: 0,
      isLeadIn: true,
      isActiveWindow: false,
    };
  }

  if (currentTimeSec >= interval.end) {
    return {
      progress: 1,
      isLeadIn: false,
      isActiveWindow: false,
    };
  }

  if (currentTimeSec < interval.start) {
    return {
      progress: getProgress(
        currentTimeSec - leadInStart,
        Math.max(0.001, interval.start - leadInStart),
      ),
      isLeadIn: true,
      isActiveWindow: true,
    };
  }

  return {
    progress: getProgress(
      currentTimeSec - interval.start,
      Math.max(0.001, interval.end - interval.start),
    ),
    isLeadIn: false,
    isActiveWindow: true,
  };
}

/** Length of the active-line size change. Matches the glow and opacity fades. */
const SIZE_TRANSITION_MS = 300;

function getCenteredScrollTop(
  container: HTMLDivElement,
  lineElement: HTMLDivElement,
): number {
  return (
    lineElement.offsetTop -
    container.clientHeight / 2 +
    lineElement.clientHeight / 2
  );
}

/**
 * A line held in place on screen across a change to the lyrics: which line,
 * and how far its top sits below the top of the scrolled view.
 */
interface ScrollAnchor {
  index: number;
  timestamp: number;
  lineCount: number;
  offset: number;
}

/** The line nearest the middle of the view, as an anchor. */
function captureScrollAnchor(
  container: HTMLDivElement,
  lineElements: (HTMLDivElement | null)[],
  lines: ParsedLine[],
): ScrollAnchor | null {
  const middle = container.scrollTop + container.clientHeight / 2;
  let best: ScrollAnchor | null = null;
  let bestDistance = Number.POSITIVE_INFINITY;
  for (let i = 0; i < lines.length; i++) {
    const element = lineElements[i];
    if (!element) continue;
    const distance = Math.abs(
      element.offsetTop + element.clientHeight / 2 - middle,
    );
    if (distance < bestDistance) {
      bestDistance = distance;
      best = {
        index: i,
        timestamp: lines[i].timestamp,
        lineCount: lines.length,
        offset: element.offsetTop - container.scrollTop,
      };
    }
  }
  return best;
}

/**
 * Where an anchored line is in a new set of lyrics. The same number of lines
 * means the same lyrics edited or retimed, so the line keeps its place in the
 * list; otherwise the lyrics were replaced and the nearest time is the match.
 */
export function findAnchorLineIndex(
  lines: ParsedLine[],
  anchor: Pick<ScrollAnchor, "index" | "timestamp" | "lineCount">,
): number | null {
  if (lines.length === 0) return null;
  if (lines.length === anchor.lineCount) return anchor.index;
  let best = 0;
  for (let i = 1; i < lines.length; i++) {
    if (
      Math.abs(lines[i].timestamp - anchor.timestamp) <
      Math.abs(lines[best].timestamp - anchor.timestamp)
    ) {
      best = i;
    }
  }
  return best;
}

function getProgress(elapsed: number, duration: number): number {
  return Math.max(0, Math.min(1, elapsed / duration));
}

interface InstrumentalSeparatorProps {
  isLeadIn: boolean;
  progress: number;
  showLeadInHighlight: boolean;
  widthClass: string;
}

// Memoized: only the separator for the running interval gets new props each
// frame; the rest sit at a fixed 0 or 1 and skip re-rendering.
const InstrumentalSeparator = React.memo(function InstrumentalSeparator({
  isLeadIn,
  progress,
  showLeadInHighlight,
  widthClass,
}: InstrumentalSeparatorProps) {
  const separatorStateClass = isLeadIn ? "bg-glass/15" : "bg-primary/15";
  const progressFillClass = isLeadIn
    ? "from-foreground to-primary"
    : "from-primary to-primary/80";
  const progressAriaLabel = isLeadIn
    ? "Lead-in progress"
    : "Instrumental progress";

  return (
    <div className="py-2 px-4">
      <div className="w-full flex justify-center">
        <div
          className={`h-2 rounded-full overflow-hidden backdrop-blur-sm ${widthClass} ${separatorStateClass}`}
          role="progressbar"
          aria-label={progressAriaLabel}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(progress * 100)}
        >
          <div
            className={`h-full rounded-full instrumental-progress-fill bg-gradient-to-r ${progressFillClass} ${
              isLeadIn && showLeadInHighlight
                ? "instrumental-progress-leadin"
                : ""
            }`}
            style={{ width: `${progress * 100}%` }}
          />
        </div>
      </div>
    </div>
  );
});

interface LyricContentProps {
  line: ParsedLine;
  renderMode: LineRenderMode;
  isActive: boolean;
  opacity: string;
  isClickable: boolean;
  seekProps: SeekableSpanProps;
  currentWordIndex: number | null;
  sweepProgress: number | null;
}

const LyricContent: React.FC<LyricContentProps> = ({
  line,
  renderMode,
  isActive,
  opacity,
  isClickable,
  seekProps,
  currentWordIndex,
  sweepProgress,
}) => {
  if (renderMode === "sweep" && isActive && sweepProgress !== null) {
    // Two copies in one grid cell wrap identically: the dim one underneath
    // keeps the line's glow, the lit one on top is filled by the sweep.
    return (
      <span
        className={`${opacity} transition-opacity duration-300 inline-grid ${isClickable ? "cursor-pointer hover:opacity-100" : ""}`}
        {...seekProps}
      >
        <span className="[grid-area:1/1] opacity-60">{line.content}</span>
        <span className="[grid-area:1/1]" aria-hidden="true">
          <span
            className="lyric-sweep"
            style={
              {
                "--lyric-sweep": `${sweepProgress * 100}%`,
              } as React.CSSProperties
            }
          >
            {line.content}
          </span>
        </span>
      </span>
    );
  }

  if (renderMode === "words" && line.words && line.words.length > 0) {
    const words = line.words.map((w) => w.word);

    return (
      <span
        className={`${opacity} transition-opacity duration-300 ${isClickable ? "cursor-pointer hover:opacity-100" : ""}`}
        {...seekProps}
      >
        {words.map((word, wIdx) => (
          <span
            key={wIdx}
            className={`transition-[color,opacity] duration-100 ${
              isActive && currentWordIndex !== null && wIdx <= currentWordIndex
                ? "opacity-100 text-primary"
                : "opacity-60"
            }`}
          >
            {word}
            {wIdx < words.length - 1 ? " " : ""}
          </span>
        ))}
      </span>
    );
  }

  return (
    <span
      className={`${opacity} transition-opacity duration-300 ${isClickable ? "cursor-pointer hover:opacity-100 inline-block" : ""}`}
      {...seekProps}
    >
      {line.content}
    </span>
  );
};

interface LyricLineProps {
  line: ParsedLine;
  index: number;
  isActive: boolean;
  renderMode: LineRenderMode;
  /** The active line's highlighted word; null on every other line. */
  currentWordIndex: number | null;
  /** How far the active sweep line is lit, 0–1; null on every other line. */
  sweepProgress: number | null;
  activeFontClass: string;
  inactiveFontClass: string;
  onSeek?: (timeSeconds: number) => void;
  lineRefs: React.RefObject<(HTMLDivElement | null)[]>;
  /** The lines the editor opens on for this line (null for a break). */
  fixBlock: FixableBlock | null;
}

/**
 * One lyric line. Memoized so a frame of playback re-renders only the line
 * whose props changed - the active one as its word highlight moves, and the
 * two lines swapping in and out of active - instead of the whole song.
 */
const LyricLine = React.memo(function LyricLine({
  line,
  index,
  isActive,
  renderMode,
  currentWordIndex,
  sweepProgress,
  activeFontClass,
  inactiveFontClass,
  onSeek,
  lineRefs,
  fixBlock,
}: LyricLineProps) {
  const setRef = (el: HTMLDivElement | null) => {
    lineRefs.current[index] = el;
  };
  // Only the stage turns fixing on (useLineFixStore.enable).
  const fixable = useLineFixStore((s) => s.songId !== null);
  const role = useLineFixStore((s) =>
    editorRole(s.editing, { timestamp: line.timestamp, content: line.content }),
  );

  if (line.isBlank) {
    return <div ref={setRef} className="py-2 px-4 text-center min-h-[1em]" />;
  }

  // A neighbour of the line being fixed is in the editor's text box.
  if (role === "hidden") {
    return <div ref={setRef} />;
  }

  const isClickable = !!onSeek;
  const seekTo = line.timestamp / 1000;
  const seekProps: SeekableSpanProps = isClickable
    ? {
        onClick: () => onSeek(seekTo),
        role: "button",
        tabIndex: 0,
        onKeyDown: (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onSeek(seekTo);
          }
        },
      }
    : {};

  const fontSize = isActive ? activeFontClass : inactiveFontClass;
  const opacity = isActive ? "opacity-100" : "opacity-50";
  const weight = isActive ? "font-bold" : "font-normal";
  const shadow = isActive ? "text-shadow" : "";

  return (
    <div
      ref={setRef}
      className={`group relative py-2 px-4 transition-[text-shadow] duration-300 ${fontSize} ${weight} ${shadow} text-foreground`}
      role={isActive ? "status" : undefined}
      aria-live={isActive ? "polite" : undefined}
    >
      <div className="flex flex-col items-center justify-center gap-2 w-full">
        {role === "editor" && fixBlock ? (
          <LineFixEditor block={fixBlock} />
        ) : (
          <div className="text-center">
            <LyricContent
              line={line}
              renderMode={renderMode}
              isActive={isActive}
              opacity={opacity}
              isClickable={isClickable}
              seekProps={seekProps}
              currentWordIndex={currentWordIndex}
              sweepProgress={sweepProgress}
            />
          </div>
        )}
      </div>
      {fixable && role === null && fixBlock && (
        <FixLineButton block={fixBlock} />
      )}
    </div>
  );
});

interface InstrumentalStyleConfig {
  showProgressBar?: boolean;
  showLeadInHighlight?: boolean;
}

interface KaraokeLyricsRendererProps {
  parsedData: ParsedLrcData;
  currentTime: number; // seconds
  /**
   * Whether the song is playing. Playing, the view follows the active line;
   * paused, it stays where it is, even when the lyrics change under it.
   */
  isPlaying: boolean;
  /** A different song starts at the top; the same song keeps its place. */
  songId?: string;
  lyricsSize: "small" | "medium" | "large";
  lyricsOffset: number; // milliseconds
  instrumentalStyle?: InstrumentalStyleConfig;
  onSeek?: (timeSeconds: number) => void;
  className?: string;
}

const KaraokeLyricsRenderer: React.FC<KaraokeLyricsRendererProps> = ({
  parsedData,
  currentTime,
  isPlaying,
  songId,
  lyricsSize,
  lyricsOffset,
  instrumentalStyle = {},
  onSeek,
  className = "",
}) => {
  const { showProgressBar = false, showLeadInHighlight = false } =
    instrumentalStyle;

  const INSTRUMENTAL_PROGRESS_WIDTH_CLASS = "w-52 sm:w-72";

  const currentTimeMs = currentTime * 1000 + lyricsOffset;
  const currentTimeSec = currentTimeMs / 1000;

  // Refs for scrolling
  const containerRef = useRef<HTMLDivElement>(null);
  const lineRefs = useRef<(HTMLDivElement | null)[]>([]);

  // Scrolling by hand pauses following the active line for a few seconds.
  // Only real input counts: a scroll event can't tell the user from our own
  // smooth scrolls, which outlast any fixed grace period.
  const [isUserScrolling, setIsUserScrolling] = useState(false);
  const userScrollTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(
    null,
  );

  const handleUserScroll = useCallback(() => {
    setIsUserScrolling(true);
    if (userScrollTimeoutRef.current) {
      clearTimeout(userScrollTimeoutRef.current);
    }
    userScrollTimeoutRef.current = setTimeout(() => {
      setIsUserScrolling(false);
    }, 3000);
  }, []);

  // The line in the middle of the view, kept current on every scroll, so a
  // change to the lyrics can put it back where it was.
  const linesRef = useRef(parsedData.lines);
  useLayoutEffect(() => {
    linesRef.current = parsedData.lines;
  }, [parsedData.lines]);
  const scrollAnchorRef = useRef<ScrollAnchor | null>(null);

  const handleScroll = useCallback(() => {
    if (!containerRef.current) return;
    scrollAnchorRef.current = captureScrollAnchor(
      containerRef.current,
      lineRefs.current,
      linesRef.current,
    );
  }, []);

  /** Put the anchored line back where it was on screen. */
  const restoreScrollAnchor = useCallback(() => {
    const container = containerRef.current;
    const anchor = scrollAnchorRef.current;
    if (!container || !anchor) return;
    const index = findAnchorLineIndex(linesRef.current, anchor);
    const element = index === null ? null : lineRefs.current[index];
    if (element) container.scrollTop = element.offsetTop - anchor.offset;
  }, []);

  // Find current line index (across ALL lines, including blanks)
  const currentLineIndex = useMemo(() => {
    return getActiveLineIndex(parsedData.lines, currentTimeMs);
  }, [parsedData.lines, currentTimeMs]);

  // The line being fixed stays where it is while the song moves on.
  const isFixingLine = useLineFixStore((s) => s.editing !== null);

  // The lines the editor opens on for each line: it and its sung neighbours.
  const fixBlocks = useMemo(
    () =>
      parsedData.lines.map((_, index) =>
        fixBlockAround(parsedData.lines, index),
      ),
    [parsedData.lines],
  );

  // The keyboard's "fix the current line" needs to know which line that is.
  useLayoutEffect(() => {
    const store = useLineFixStore.getState();
    if (store.songId === null) return;
    store.setActiveBlock(fixBlocks[currentLineIndex] ?? null);
  }, [fixBlocks, currentLineIndex]);

  /** Centre the active line, unless the user has the view. True if it did. */
  const scrollActiveLine = useCallback(
    (behavior: ScrollBehavior): boolean => {
      if (
        isUserScrolling ||
        isFixingLine ||
        currentLineIndex === -1 ||
        !containerRef.current
      )
        return false;

      const lineElement = lineRefs.current[currentLineIndex];
      if (!lineElement) return false;

      containerRef.current.scrollTo({
        top: getCenteredScrollTop(containerRef.current, lineElement),
        behavior,
      });
      return true;
    },
    [currentLineIndex, isUserScrolling, isFixingLine],
  );

  // Find current word index within the active line (null when no alignment data)
  const currentWordIndex = useMemo(() => {
    if (currentLineIndex === -1) return null;
    const activeLine = parsedData.lines[currentLineIndex];
    if (!activeLine?.words || activeLine.words.length === 0) return null;

    let idx = -1;
    for (let i = 0; i < activeLine.words.length; i++) {
      if (currentTimeSec >= activeLine.words[i].start) {
        idx = i;
      } else {
        break;
      }
    }
    return idx;
  }, [parsedData.lines, currentLineIndex, currentTimeSec]);

  const renderModes = useMemo(
    () => parsedData.lines.map(getLineRenderMode),
    [parsedData.lines],
  );

  const sweepProgress = useMemo(() => {
    if (currentLineIndex === -1 || renderModes[currentLineIndex] !== "sweep")
      return null;
    const words = parsedData.lines[currentLineIndex].words;
    if (!words || words.length === 0) return null;
    return getSweepProgress(words, currentTimeSec);
  }, [parsedData.lines, renderModes, currentLineIndex, currentTimeSec]);

  const activeInstrumentalDisplay = useMemo(() => {
    const interval = parsedData.instrumentalIntervals?.find((candidate) => {
      const leadInStart = Math.min(candidate.lead_in_start, candidate.start);
      return currentTimeSec >= leadInStart && currentTimeSec < candidate.end;
    });

    if (!interval) return null;

    const isLeadIn = currentTimeSec < interval.start;
    return {
      interval,
      isLeadIn,
    };
  }, [parsedData.instrumentalIntervals, currentTimeSec]);

  const activeInstrumentalTargetLineIndex = useMemo(() => {
    if (!activeInstrumentalDisplay) return null;

    return getInstrumentalTargetLineIndex(
      parsedData.lines,
      activeInstrumentalDisplay.interval,
    );
  }, [activeInstrumentalDisplay, parsedData.lines]);

  const activeInstrumentalSeparatorLineIndex = useMemo(() => {
    return getInstrumentalSeparatorLineIndex(
      parsedData.lines,
      activeInstrumentalTargetLineIndex,
    );
  }, [activeInstrumentalTargetLineIndex, parsedData.lines]);

  const instrumentalSeparatorsByLine = useMemo(() => {
    const byLine = new Map<number, InstrumentalInterval[]>();

    for (const interval of parsedData.instrumentalIntervals ?? []) {
      const targetLineIndex = getInstrumentalTargetLineIndex(
        parsedData.lines,
        interval,
      );
      const separatorLineIndex = getInstrumentalSeparatorLineIndex(
        parsedData.lines,
        targetLineIndex,
      );

      if (separatorLineIndex === null) continue;

      const existing = byLine.get(separatorLineIndex) ?? [];
      existing.push(interval);
      byLine.set(separatorLineIndex, existing);
    }

    return byLine;
  }, [parsedData.instrumentalIntervals, parsedData.lines]);

  // Where the view goes after a commit. Line sizing is not transitioned, so
  // by the time this runs the new active line is already at its final height
  // and getCenteredScrollTop measures the position it will keep.
  //
  // - A different song (or the first render) starts at the top.
  // - New lyrics for the same song (a fixed line, a saved timing offset,
  //   replaced lyrics): playing, jump straight to the active line in them;
  //   paused, or while the user has the view, the line that was in the middle
  //   stays exactly where it was.
  // - Otherwise follow the active line: always when it moves (playback, a
  //   seek), and while playing whenever following resumes (play pressed, a
  //   fix closed, hand scrolling over). Paused, the view stays put.
  const followedRef = useRef<{
    songId: string | undefined;
    lines: ParsedLine[];
    lineIndex: number;
  } | null>(null);

  useLayoutEffect(() => {
    const container = containerRef.current;
    const previous = followedRef.current;
    followedRef.current = {
      songId,
      lines: parsedData.lines,
      lineIndex: currentLineIndex,
    };
    if (!container) return;

    if (!previous || previous.songId !== songId) {
      setIsUserScrolling(false);
      if (userScrollTimeoutRef.current) {
        clearTimeout(userScrollTimeoutRef.current);
        userScrollTimeoutRef.current = null;
      }
      lineRefs.current.length = parsedData.lines.length;
      scrollAnchorRef.current = null;
      container.scrollTop = 0;
      scrollActiveLine("instant");
      return;
    }

    if (previous.lines !== parsedData.lines) {
      lineRefs.current.length = parsedData.lines.length;
      if (isPlaying && scrollActiveLine("instant")) return;
      restoreScrollAnchor();
      return;
    }

    if (previous.lineIndex !== currentLineIndex || isPlaying) {
      scrollActiveLine("smooth");
    }
  }, [
    songId,
    parsedData.lines,
    currentLineIndex,
    isPlaying,
    scrollActiveLine,
    restoreScrollAnchor,
  ]);

  // A resize re-places the view by the same rule: playing, centre the active
  // line; paused, keep the middle line where it was.
  const keepViewOnResize = useCallback(() => {
    if (isPlaying && scrollActiveLine("instant")) return;
    restoreScrollAnchor();
  }, [isPlaying, scrollActiveLine, restoreScrollAnchor]);
  const keepViewOnResizeRef = useRef(keepViewOnResize);
  useLayoutEffect(() => {
    keepViewOnResizeRef.current = keepViewOnResize;
  }, [keepViewOnResize]);

  // Recalculate scroll positions on resize.
  //
  // The observer is created once and reaches the current scroll callback
  // through a ref. Re-creating it whenever the active line changed meant
  // re-observing the container, and ResizeObserver delivers a callback as soon
  // as observation begins — so every line change fired an "instant" scroll that
  // cancelled the smooth one started microseconds earlier in the same commit.
  useLayoutEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const resizeObserver = new ResizeObserver(() => {
      keepViewOnResizeRef.current();
    });

    resizeObserver.observe(container);
    return () => resizeObserver.disconnect();
  }, []);

  // Cleanup timeout on unmount
  useLayoutEffect(() => {
    return () => {
      if (userScrollTimeoutRef.current) {
        clearTimeout(userScrollTimeoutRef.current);
      }
    };
  }, []);

  // Font size configurations
  // Scaled for a 10-foot read: the stage is now the full viewport rather than
  // a letterboxed box, so these are roughly double the old box-sized values.
  const fontSizes = useMemo(() => {
    switch (lyricsSize) {
      case "small":
        return {
          inactive: "text-2xl",
          active: "text-4xl",
          inactivePx: 24,
          activePx: 36,
        };
      case "large":
        return {
          inactive: "text-5xl",
          active: "text-8xl",
          inactivePx: 48,
          activePx: 96,
        };
      default: // medium
        return {
          inactive: "text-4xl",
          active: "text-6xl",
          inactivePx: 36,
          activePx: 60,
        };
    }
  }, [lyricsSize]);

  // Play the size change back as a transform.
  //
  // font-size is set to its final value in the same commit as the class change
  // — animating it would relayout the whole column on every frame — so the
  // column geometry, and with it the scroll target, is settled before this
  // runs. All that is left is to replay the growth visually: start the line at
  // the scale its old type size represents and let a composited transform carry
  // it to 1. offsetTop and clientHeight are layout values and ignore transforms,
  // so the centering above stays correct throughout.
  const previousActiveIndexRef = useRef(currentLineIndex);

  useLayoutEffect(() => {
    const previousIndex = previousActiveIndexRef.current;
    previousActiveIndexRef.current = currentLineIndex;
    if (previousIndex === currentLineIndex) return;

    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;

    const { inactivePx, activePx } = fontSizes;

    const playScale = (index: number, fromScale: number) => {
      const element = lineRefs.current[index];
      if (!element) return;

      element.style.transition = "none";
      element.style.transform = `scale(${fromScale})`;
      // Commit the start value before arming the transition, or the browser
      // collapses both writes into one style change and nothing animates.
      void element.offsetWidth;
      element.style.transition = `transform ${SIZE_TRANSITION_MS}ms ease-out`;
      element.style.transform = "scale(1)";
    };

    if (currentLineIndex !== -1) {
      playScale(currentLineIndex, inactivePx / activePx);
    }
    if (previousIndex !== -1) {
      playScale(previousIndex, activePx / inactivePx);
    }
  }, [currentLineIndex, fontSizes]);

  // Render all lyrics lines (including blanks)
  const renderAllLines = () =>
    parsedData.lines.flatMap((line, index) => {
      const renderedElements: React.ReactNode[] = [];
      const isActive = index === currentLineIndex;
      const lineInstrumentalIntervals =
        instrumentalSeparatorsByLine.get(index) ?? [];

      if (showProgressBar && lineInstrumentalIntervals.length > 0) {
        for (const interval of lineInstrumentalIntervals) {
          const progressState = getInstrumentalProgressState(
            interval,
            currentTimeSec,
          );
          const isResolvedActiveInterval =
            !!activeInstrumentalDisplay &&
            activeInstrumentalDisplay.interval.start === interval.start &&
            activeInstrumentalDisplay.interval.end === interval.end &&
            activeInstrumentalSeparatorLineIndex === index;

          renderedElements.push(
            <InstrumentalSeparator
              key={`instrumental-separator-${interval.start}-${interval.end}-${index}`}
              isLeadIn={progressState.isLeadIn}
              progress={progressState.progress}
              showLeadInHighlight={
                showLeadInHighlight &&
                progressState.isActiveWindow &&
                isResolvedActiveInterval
              }
              widthClass={INSTRUMENTAL_PROGRESS_WIDTH_CLASS}
            />,
          );
        }
      }

      renderedElements.push(
        <LyricLine
          key={`line-${line.timestamp}-${index}`}
          line={line}
          index={index}
          isActive={isActive}
          renderMode={renderModes[index]}
          currentWordIndex={isActive ? currentWordIndex : null}
          sweepProgress={isActive ? sweepProgress : null}
          activeFontClass={fontSizes.active}
          inactiveFontClass={fontSizes.inactive}
          onSeek={onSeek}
          lineRefs={lineRefs}
          fixBlock={fixBlocks[index]}
        />,
      );

      return renderedElements;
    });

  return (
    <div
      ref={containerRef}
      className={`relative w-full h-full overflow-y-auto scrollbar-hide [overflow-anchor:none] flex flex-col ${className}`}
      onScroll={handleScroll}
      onWheel={handleUserScroll}
      onTouchMove={handleUserScroll}
    >
      {/* Top spacer for vertical centering */}
      <div className="flex-1 min-h-[50vh]" />

      {/* All lyrics lines */}
      {renderAllLines()}

      {/* Bottom spacer for vertical centering */}
      <div className="flex-1 min-h-[50vh]" />
    </div>
  );
};

export default React.memo(KaraokeLyricsRenderer);
