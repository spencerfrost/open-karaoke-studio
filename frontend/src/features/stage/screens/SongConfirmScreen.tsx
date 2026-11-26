/**
 * SongConfirmScreen - "ready?" — the moment the cabinet asks who is singing.
 *
 * This is the step that fixes a real bug rather than just adding a screen: on
 * the stage, `useSongActions` silently files every walk-up under the host's own
 * display name, so the queue ends up as a wall of one person. Asking once, here,
 * costs a tap and makes the queue mean something.
 *
 * The name grid itself lives in RosterPicker.
 */

import React, { useState } from "react";
import { toast } from "sonner";
import { ChevronLeft, ListPlus, Mic } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { useSongs } from "@/hooks/api/useSongs";
import { useSongActions } from "@/features/songs/hooks/useSongActions";
import { cn } from "@/lib/utils";
import type { Song } from "@/types/Song";
import type { SessionPerformer } from "@/types/SessionPerformer";
import type { SessionTurn } from "@/types/KaraokeQueue";
import RosterPicker from "../components/RosterPicker";
import { useDefaultSinger } from "../hooks/useDefaultSinger";
import StageNowPlaying from "../components/StageNowPlaying";
import { useStageShell } from "../StageShellContext";
import { useStageKeys } from "../keys/useStageKeys";

interface SongConfirmScreenProps {
  song: Song;
  /** The session's roster, seat order. */
  roster: SessionPerformer[];
  /** Whose turn it is - the singer the picker starts on. */
  turn: SessionTurn;
}

const SongConfirmScreen: React.FC<SongConfirmScreenProps> = ({
  song,
  roster,
  turn,
}) => {
  const shell = useStageShell();

  const { getArtworkUrl } = useSongs();
  const { handlePlayAs, handleAddToQueue } = useSongActions(song);

  const [singer, setSinger] = useDefaultSinger(roster, turn);
  // The free-text field only shows once someone taps "Someone else…" - the
  // common case is picking a name that's already on the roster. Derived until
  // then, like the singer, so a roster that lands after mount brings the grid.
  const [otherToggled, setShowOther] = useState<boolean | null>(null);
  const showOther = otherToggled ?? roster.length === 0;

  const trimmed = singer.trim();
  const canSubmit = trimmed.length > 0;
  const isReady = song.status === "processed";

  const handleSingNow = () => {
    if (!canSubmit) return;
    handlePlayAs(trimmed);
  };

  const handleQueue = () => {
    if (!canSubmit) return;
    handleAddToQueue(trimmed);
    toast.success(`Added "${song.title}" for ${trimmed}`);
    shell?.openSelect();
  };

  // The same four keys as the wheel, so a singer who arrived here on the
  // arrow keys can finish without the mouse:
  //   ▲▼ who's singing   ◀▶ which button   Enter do it   Back cancel
  // A song that cannot play yet starts on "Add to queue".
  const [choice, setChoice] = useState<"sing" | "queue">(
    isReady ? "sing" : "queue",
  );
  const moveSinger = (dir: -1 | 1) => {
    if (roster.length === 0) return;
    const i = roster.findIndex((p) => p.name === singer);
    const next = (i + dir + roster.length) % roster.length;
    setSinger(roster[i === -1 ? 0 : next].name);
    setShowOther(false);
  };
  // Typing in the "Someone else" field, only Escape reaches these (as Back).
  useStageKeys(true, {
    up: { press: () => moveSinger(-1), repeat: true },
    down: { press: () => moveSinger(1), repeat: true },
    left: () => {
      if (isReady) setChoice("sing");
    },
    right: () => setChoice("queue"),
    enter: () => (choice === "sing" ? handleSingNow() : handleQueue()),
    back: () => shell?.back(),
  });

  const chosenRing =
    "ring-4 ring-selected ring-offset-2 ring-offset-background";

  return (
    <div className="flex h-full w-full flex-col overflow-hidden">
      <div className="shrink-0 px-6 pt-4">
        <Button
          variant="ghost"
          onClick={() => shell?.back()}
          className="text-foreground-dim hover:text-foreground"
        >
          <ChevronLeft className="mr-1 size-5" />
          Back
        </Button>
      </div>

      <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-8 overflow-auto p-6">
        <div className="flex items-center gap-6">
          <img
            src={getArtworkUrl(song, "medium") ?? undefined}
            alt=""
            className="size-40 rounded-lg object-cover shadow-xl"
          />
          <div className="max-w-xl">
            <h1 className="font-display text-4xl leading-tight text-foreground">
              {song.title}
            </h1>
            <h2 className="pt-2 text-2xl text-foreground-dim">{song.artist}</h2>
          </div>
        </div>

        <div className="w-full max-w-xl space-y-4">
          <Label className="text-lg">Who's singing?</Label>

          <RosterPicker
            roster={roster}
            value={singer}
            onChange={setSinger}
            showOther={showOther}
            onShowOtherChange={setShowOther}
          />
        </div>

        <div className="flex w-full max-w-xl gap-4">
          <Button
            variant="primary"
            size="lg"
            onClick={handleSingNow}
            disabled={!canSubmit || !isReady}
            className={cn(
              "h-16 flex-1 text-xl",
              choice === "sing" && chosenRing,
            )}
          >
            <Mic className="mr-2 size-6" />
            Sing it now
          </Button>
          <Button
            variant="accent"
            size="lg"
            onClick={handleQueue}
            disabled={!canSubmit}
            className={cn(
              "h-16 flex-1 text-xl",
              choice === "queue" && chosenRing,
            )}
          >
            <ListPlus className="mr-2 size-6" />
            Add to queue
          </Button>
        </div>

        {!isReady && (
          <p className="text-sm text-muted-foreground">
            Still processing — you can queue it, but it can't play yet.
          </p>
        )}
      </div>
      <StageNowPlaying />
    </div>
  );
};

export default SongConfirmScreen;
