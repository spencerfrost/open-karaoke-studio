/**
 * LyricsOptionsPanel - every copy of the song's lyrics side by side, while the
 * song keeps playing, so whoever has the mouse can pick the one that follows
 * the singing.
 *
 * Each timed column lights its own line against the same playback time; plain
 * lyrics show as they are (they may have the right words when nothing else
 * does) and get timed once picked. Two modes, from the two buttons:
 *
 * - Wrong words: options whose words differ from what's on screen.
 * - Out of sync: the lyrics on screen next to other timings of them (with or
 *   without the whole-song shift, other sources' copies with nearly the same
 *   words), plus big earlier/later nudges for when all are equally late.
 *
 * Opened from the stage rail, or from a phone in the session
 * (useLyricsSessionSync). Picks save for the song.
 */

import React, { useMemo } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useLyricsFixes } from "@/features/performance/hooks/useLyricsFixes";
import { useSongPosition } from "@/features/player/hooks/useSongPosition";
import { useLyricsOptions } from "@/hooks/api/useLyricsOptions";
import { cn } from "@/lib/utils";
import type { LyricsOptionsMode } from "@/services/sessionWebSocketService";
import { useKaraokePlayerStore } from "@/stores/useKaraokePlayerStore";
import { useLyricsOptionsPanelStore } from "@/stores/useLyricsOptionsPanelStore";
import { parseLrcData } from "@/utils/lrcParser";
import { useLyricsOptionActions } from "../hooks/useLyricsOptionActions";
import { getActiveLineIndex } from "./activeLineTiming";
import {
  timingColumns,
  wordsColumns,
  type LyricsColumn,
} from "./lyricsOptionColumns";

const NUDGE_MS = 1000;
const LINES_BEFORE = 1;
const LINES_AFTER = 3;

const OptionLines: React.FC<{ lrc: string }> = ({ lrc }) => {
  const position = useSongPosition(0.25);
  const lyricsOffset = useKaraokePlayerStore((s) => s.lyricsOffset);
  const lines = useMemo(() => parseLrcData(lrc)?.lines ?? [], [lrc]);
  const content = useMemo(() => lines.filter((l) => !l.isBlank), [lines]);
  const active = getActiveLineIndex(content, position * 1000 + lyricsOffset);
  const from = Math.max(0, active - LINES_BEFORE);
  const shown = content.slice(from, from + LINES_BEFORE + LINES_AFTER + 1);

  return (
    <ol className="flex flex-col gap-1.5">
      {shown.map((line, i) => {
        const isActive = from + i === active;
        return (
          <li
            key={`${line.timestamp}-${from + i}`}
            className={cn(
              "leading-snug transition-colors",
              isActive
                ? "text-lg font-semibold text-foreground"
                : "text-base text-foreground-dim",
            )}
          >
            {line.content}
          </li>
        );
      })}
      {active < 0 && (
        <li className="text-sm text-foreground-dim">Starts soon…</li>
      )}
    </ol>
  );
};

const OptionColumn: React.FC<{
  column: LyricsColumn;
  disabled: boolean;
  onUse: (column: LyricsColumn, restart: boolean) => void;
}> = ({ column, disabled, onUse }) => (
  <div
    className={cn(
      "flex w-[17rem] shrink-0 flex-col gap-3 rounded-lg border p-4",
      column.onScreen
        ? "border-primary/60 bg-primary/5"
        : "border-glass-border/30 bg-glass/10",
    )}
  >
    <div className="flex flex-col">
      <span className="text-base font-semibold">{column.title}</span>
      {column.note && (
        <span className="text-sm text-foreground-dim">{column.note}</span>
      )}
    </div>
    <div className="h-[11rem] overflow-hidden">
      {column.lrc ? (
        <OptionLines lrc={column.lrc} />
      ) : (
        <p className="whitespace-pre-line text-base text-foreground-dim">
          {column.plain}
        </p>
      )}
    </div>
    {!column.onScreen && (
      <div className="mt-auto flex flex-col gap-2">
        <Button
          disabled={disabled}
          onClick={() => onUse(column, false)}
          className="h-11 text-base font-semibold"
        >
          Use this
        </Button>
        <Button
          variant="outline"
          disabled={disabled}
          onClick={() => onUse(column, true)}
          className="h-10 text-sm"
        >
          Use this and restart
        </Button>
      </div>
    )}
  </div>
);

const TITLES: Record<LyricsOptionsMode, { title: string; hint: string }> = {
  words: {
    title: "Wrong words?",
    hint: "Every version of the lyrics we found. Pick the one that matches what's sung.",
  },
  timing: {
    title: "Out of sync?",
    hint: "The same lyrics timed different ways. Pick the one that follows the singing.",
  },
};

interface LyricsOptionsPanelProps {
  songId: string | null;
}

const LyricsOptionsPanel: React.FC<LyricsOptionsPanelProps> = ({ songId }) => {
  const open = useLyricsOptionsPanelStore((s) => s.open);
  const mode = useLyricsOptionsPanelStore((s) => s.mode);
  const openPanel = useLyricsOptionsPanelStore((s) => s.openPanel);
  const closePanel = useLyricsOptionsPanelStore((s) => s.closePanel);
  const { data: options = [], isLoading } = useLyricsOptions(songId, open);
  const { pick, isSwitching } = useLyricsOptionActions(songId);
  const fixes = useLyricsFixes();
  const lyricsOffset = useKaraokePlayerStore((s) => s.lyricsOffset);
  const setLyricsOffset = useKaraokePlayerStore((s) => s.setLyricsOffset);

  const columns = useMemo(
    () => (mode === "words" ? wordsColumns(options) : timingColumns(options)),
    [mode, options],
  );
  const choices = columns.filter((c) => !c.onScreen);

  const use = (column: LyricsColumn, restart: boolean) =>
    pick(column.option, column.via, {
      timing: column.timing,
      restart,
      onDone: closePanel,
    });

  const askForFix = () => {
    fixes.report(mode);
    closePanel();
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !next && closePanel()}>
      <DialogContent className="max-h-[90vh] w-[94vw] max-w-[94vw] gap-4 sm:max-w-[94vw]">
        <DialogHeader>
          <div className="flex flex-wrap items-center gap-4">
            <DialogTitle className="text-2xl">{TITLES[mode].title}</DialogTitle>
            <ToggleGroup
              type="single"
              value={mode}
              onValueChange={(value) =>
                value && openPanel(value as LyricsOptionsMode)
              }
              className="ml-auto"
            >
              <ToggleGroupItem value="words" className="h-10 px-4 text-base">
                Wrong words
              </ToggleGroupItem>
              <ToggleGroupItem value="timing" className="h-10 px-4 text-base">
                Out of sync
              </ToggleGroupItem>
            </ToggleGroup>
          </div>
          <DialogDescription className="text-base">
            {TITLES[mode].hint} The song keeps playing.
          </DialogDescription>
        </DialogHeader>

        <div className="flex gap-3 overflow-x-auto pb-2">
          {columns.map((column) => (
            <OptionColumn
              key={column.key}
              column={column}
              disabled={isSwitching}
              onUse={use}
            />
          ))}
          {!isLoading && choices.length === 0 && (
            <div className="flex min-h-[11rem] flex-1 flex-col items-start justify-center gap-3 rounded-lg border border-dashed border-glass-border/30 p-6">
              <p className="text-lg">
                {mode === "words"
                  ? "No other lyrics found for this song."
                  : "No other timing for these lyrics yet."}
              </p>
              <Button
                variant="outline"
                onClick={askForFix}
                disabled={!fixes.hasLyrics || fixes.reported.has(mode)}
                className="h-11 text-base"
              >
                {fixes.reported.has(mode)
                  ? "Asked for a fix"
                  : mode === "words"
                    ? "Ask for a fix: look for other lyrics"
                    : "Ask for a fix: time them from the recording"}
              </Button>
            </div>
          )}
        </div>

        {mode === "timing" && (
          <div className="flex flex-wrap items-center gap-3 border-t border-glass-border/20 pt-4">
            <span className="text-base text-foreground-dim">
              All of them late or early?
            </span>
            <Button
              variant="outline"
              className="h-11 text-base"
              onClick={() => setLyricsOffset(lyricsOffset + NUDGE_MS)}
            >
              Lyrics 1 s earlier
            </Button>
            <Button
              variant="outline"
              className="h-11 text-base"
              onClick={() => setLyricsOffset(lyricsOffset - NUDGE_MS)}
            >
              Lyrics 1 s later
            </Button>
            {fixes.canSaveOffset && (
              <Button
                className="h-11 text-base"
                disabled={fixes.isSaving}
                onClick={fixes.saveOffset}
              >
                Keep this timing
              </Button>
            )}
            {choices.length > 0 && (
              <Button
                variant="ghost"
                className="ml-auto h-11 text-base"
                onClick={askForFix}
                disabled={fixes.reported.has("timing")}
              >
                {fixes.reported.has("timing")
                  ? "Asked for a fix"
                  : "None fit: time them from the recording"}
              </Button>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
};

export default LyricsOptionsPanel;
