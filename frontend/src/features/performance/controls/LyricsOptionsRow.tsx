/**
 * LyricsOptionsRow - "Lyrics wrong?  [Wrong words] [Out of sync]  [Next lyrics]",
 * and a list of every copy of the song's lyrics to pick from.
 *
 * Wrong words and Out of sync open the options panel on the TV (from the TV
 * rail directly, from a phone through the session); Next lyrics and the list
 * switch at once. The TV rail and the phone both use this row.
 */

import React from "react";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useLyricsOptionActions } from "@/features/lyrics/hooks/useLyricsOptionActions";
import { useLyricsOptions } from "@/hooks/api/useLyricsOptions";
import { cn } from "@/lib/utils";
import type { LyricsOptionsMode } from "@/services/sessionWebSocketService";

interface LyricsOptionsRowProps {
  songId: string | null;
  onOpen: (mode: LyricsOptionsMode) => void;
  /** Bigger touch targets on the phone. */
  size?: "rail" | "phone";
  className?: string;
}

const LyricsOptionsRow: React.FC<LyricsOptionsRowProps> = ({
  songId,
  onOpen,
  size = "rail",
  className,
}) => {
  const { data: options = [] } = useLyricsOptions(songId);
  const { pick, next, isSwitching } = useLyricsOptionActions(songId);
  const current = options.find((o) => o.isCurrent);
  const height = size === "phone" ? "h-12" : "h-11";

  return (
    <div className={cn("flex flex-col gap-2", className)}>
      <span className="text-sm uppercase tracking-[0.08em] text-foreground-dim">
        Lyrics wrong?
      </span>
      <div className="flex gap-2">
        <Button
          variant="outline"
          disabled={!songId}
          onClick={() => onOpen("words")}
          className={cn(height, "flex-1 text-base font-semibold")}
        >
          Wrong words
        </Button>
        <Button
          variant="outline"
          disabled={!songId}
          onClick={() => onOpen("timing")}
          className={cn(height, "flex-1 text-base font-semibold")}
        >
          Out of sync
        </Button>
      </div>
      <div className="flex gap-2">
        <Button
          variant="outline"
          disabled={!songId || isSwitching}
          onClick={next}
          className={cn(height, "shrink-0 text-base font-semibold")}
        >
          Next lyrics
        </Button>
        {options.length > 1 && (
          <Select
            value={current ? String(current.id) : undefined}
            onValueChange={(value) => {
              const option = options.find((o) => String(o.id) === value);
              if (option && !option.isCurrent) pick(option, "dropdown");
            }}
            disabled={isSwitching}
          >
            <SelectTrigger
              aria-label="Choose lyrics"
              className={cn(height, "min-w-0 flex-1 text-base")}
            >
              <SelectValue placeholder="Choose lyrics" />
            </SelectTrigger>
            <SelectContent>
              {options.map((option) => (
                <SelectItem
                  key={option.id}
                  value={String(option.id)}
                  className="text-base"
                >
                  {option.label}
                  {option.kind === "plain" ? " (no timing yet)" : ""}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
      </div>
    </div>
  );
};

export default LyricsOptionsRow;
