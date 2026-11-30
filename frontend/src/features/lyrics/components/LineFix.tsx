/**
 * Fixing lyrics on the stage: the "Fix this line" button shown when a line
 * is pointed at, and the editor that opens in its place.
 *
 * The editor holds the line and the sung lines right before and after it,
 * one per row, so a line can be split (Enter), joined with its neighbour
 * (delete the line break), or have a word moved to the next line. Playback
 * keeps going while it's open. Ctrl+Enter saves, Cancel (or Escape) closes
 * it. Words still there keep their timing; new words are timed again on
 * their own (useLyricsLineFixes).
 */

import React, { useEffect, useRef, useState } from "react";
import { Pencil } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { useSaveLineFix } from "@/hooks/api/useLyricsLineFixes";
import { createLogger } from "@/lib/logger";
import { useLineFixStore, type FixableBlock } from "@/stores/useLineFixStore";

const logger = createLogger("component:LineFix");

/** Same limits as the server's. */
const MAX_LINE_LENGTH = 300;
const MAX_NEW_LINES = 6;

interface FixLineButtonProps {
  block: FixableBlock;
}

/** Shown beside a line while it's pointed at (or focused). */
export const FixLineButton: React.FC<FixLineButtonProps> = ({ block }) => {
  const startEditing = useLineFixStore((s) => s.startEditing);
  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      // At the row's right edge, so the centred line doesn't move when it
      // shows. Plain :hover, not group-hover: Tailwind's hover variant waits
      // for (hover: hover), and the Shield reports no pointer at all even
      // with a mouse plugged in. While hidden it takes no clicks, so a tap on
      // the line's right edge still seeks instead of opening the editor.
      className="pointer-events-none absolute right-4 top-1/2 -translate-y-1/2 whitespace-nowrap text-base font-normal opacity-0 transition-opacity group-[:hover]:pointer-events-auto group-[:hover]:opacity-100 focus-visible:pointer-events-auto focus-visible:opacity-100 [text-shadow:none]"
      onClick={(e) => {
        e.stopPropagation();
        startEditing(block);
      }}
    >
      <Pencil aria-hidden="true" />
      Fix this line
    </Button>
  );
};

/** Lines as typed: trimmed, inner spaces collapsed, empty rows left out. */
const cleanLines = (text: string): string[] =>
  text
    .split("\n")
    .map((line) => line.split(/\s+/).filter(Boolean).join(" "))
    .filter(Boolean);

interface LineFixEditorProps {
  block: FixableBlock;
}

/** The lines' words in a text box, one line per row, in place of the lines. */
export const LineFixEditor: React.FC<LineFixEditorProps> = ({ block }) => {
  const songId = useLineFixStore((s) => s.songId);
  const stopEditing = useLineFixStore((s) => s.stopEditing);
  const shown = block.lines.map((line) => line.content);
  const [text, setText] = useState(shown.join("\n"));
  const saveFix = useSaveLineFix();
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  // Start with the cursor at the end of the line that was pointed at.
  useEffect(() => {
    const textarea = textareaRef.current;
    if (!textarea) return;
    const end = block.lines
      .slice(0, block.focus + 1)
      .reduce(
        (length, line, i) => length + line.content.length + (i ? 1 : 0),
        0,
      );
    textarea.focus();
    textarea.setSelectionRange(end, end);
    // Only when the editor opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const save = () => {
    if (!songId) return;
    const typed = cleanLines(text);
    if (typed.length === 0) {
      toast.error("Type the words of the line");
      return;
    }
    if (typed.length > MAX_NEW_LINES) {
      toast.error(`That's more than ${MAX_NEW_LINES} lines`);
      return;
    }
    if (typed.join("\n") === cleanLines(shown.join("\n")).join("\n")) {
      stopEditing();
      return;
    }
    saveFix.mutate(
      {
        songId,
        lineStart: block.lines[0].timestamp / 1000,
        oldText: shown.join("\n"),
        newText: typed.join("\n"),
      },
      {
        onSuccess: () => {
          toast.success(
            typed.length === shown.length
              ? "Fixed. It stays fixed next time too."
              : "Lines fixed. They stay fixed next time too.",
          );
          stopEditing();
        },
        onError: (error) => {
          logger.warn("Saving a line fix failed", error);
          toast.error(`Couldn't fix the line: ${error.message}`);
        },
      },
    );
  };

  return (
    <form
      className="flex w-full flex-col items-center gap-3 [text-shadow:none]"
      onSubmit={(e) => {
        e.preventDefault();
        save();
      }}
      // Keys typed here are words, not stage shortcuts.
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key === "Escape") {
          e.preventDefault();
          stopEditing();
        } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
          e.preventDefault();
          save();
        }
      }}
      onClick={(e) => e.stopPropagation()}
    >
      <Textarea
        ref={textareaRef}
        aria-label="The words of these lines, one line per row"
        value={text}
        rows={Math.max(shown.length, cleanLines(text).length) + 1}
        maxLength={(MAX_LINE_LENGTH + 1) * MAX_NEW_LINES}
        disabled={saveFix.isPending}
        onChange={(e) => setText(e.target.value)}
        className="w-[min(56rem,100%)] resize-none py-3 text-center text-3xl leading-snug font-normal md:text-3xl"
      />
      <div className="flex items-center gap-3 text-base font-normal">
        <Button type="submit" variant="primary" disabled={saveFix.isPending}>
          {saveFix.isPending ? "Saving…" : "Save"}
        </Button>
        <Button
          type="button"
          variant="ghost"
          disabled={saveFix.isPending}
          onClick={stopEditing}
        >
          Cancel
        </Button>
        <span className="text-muted-foreground">
          Enter starts a new line · Ctrl+Enter saves
        </span>
      </div>
    </form>
  );
};
