import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {
  EyeOff,
  Pause,
  Play,
  Repeat,
  Rewind,
  FastForward,
  SlidersHorizontal,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import {
  useBitrateCompareSongs,
  useSaveBitrateTrial,
  type BitrateCompareSong,
  type BitrateStem,
  type BitrateVersion,
  type TrialAnswer,
  type TrialTally,
} from "@/hooks/api/useBitrateCompare";
import { cn } from "@/lib/utils";
import { useAbPlayer, type AbPlayer } from "./bitrate/useAbPlayer";
import { ReviewEmpty, ReviewLayout } from "./review/ReviewLayout";
import { clock } from "./review/clock";

const STEM_LABEL: Record<BitrateStem, string> = {
  instrumental: "Instrumental",
  vocals: "Lead vocals",
  backing_vocals: "Backing vocals",
};
const VERSION_LABEL: Record<BitrateVersion, string> = {
  "128": "128k",
  "320": "320k",
  lossless: "Lossless",
};
const SKIP_SECONDS = 5;

type Slot = "A" | "B";
/** Which bitrate sits behind each blind button. */
type Assignment = Record<Slot, "128" | "320">;

function shuffle(): Assignment {
  return Math.random() < 0.5 ? { A: "128", B: "320" } : { A: "320", B: "128" };
}

// --- The odds ---------------------------------------------------------------

/** The chance of getting at least `right` of `n` by tossing a coin. */
function chanceByGuessing(right: number, n: number): number {
  let total = 0;
  let ways = 1; // n choose k, built up from k = 0
  for (let k = 0; k <= n; k++) {
    if (k >= right) total += ways;
    ways = (ways * (n - k)) / (k + 1);
  }
  return total / 2 ** n;
}

function describeTally(tally: TrialTally): string {
  const n = tally.right + tally.wrong;
  if (n === 0 && tally.cant_tell === 0) return "No guesses yet";
  const parts = n > 0 ? [`${tally.right} of ${n} right`] : [];
  if (tally.cant_tell) parts.push(`${tally.cant_tell} can't tell`);
  if (n > 0) {
    const chance = Math.round(chanceByGuessing(tally.right, n) * 100);
    parts.push(`a coin toss does this well ${chance}% of the time`);
  }
  return parts.join(" · ");
}

const TallyLine: React.FC<{ label: string; tally: TrialTally }> = ({
  label,
  tally,
}) => (
  <p className="text-sm">
    <span className="font-medium">{label}:</span>{" "}
    <span className="text-muted-foreground">{describeTally(tally)}</span>
  </p>
);

// --- Keys -------------------------------------------------------------------

const KEYS: { keys: string; what: string }[] = [
  { keys: "Space", what: "play / pause" },
  { keys: "1  2  3", what: "128k / 320k / lossless (A / B when blind)" },
  { keys: "X", what: "swap between the two" },
  { keys: "← →", what: `back / ahead ${SKIP_SECONDS} s` },
  { keys: "[  ]", what: "loop starts / ends here" },
  { keys: "Esc", what: "stop looping" },
];

function isTyping(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement &&
    (target.isContentEditable ||
      ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName))
  );
}

// --- The player ---------------------------------------------------------------

/** The playhead, redrawn on its own so the rest of the panel doesn't. */
const Timeline: React.FC<{ player: AbPlayer }> = ({ player }) => {
  const [time, setTime] = useState(0);
  const [dragging, setDragging] = useState<number | null>(null);
  const { getTime, playing, duration, loop, seek } = player;

  useEffect(() => {
    let frame = 0;
    const tick = () => {
      setTime(getTime());
      if (playing) frame = requestAnimationFrame(tick);
    };
    tick();
    return () => cancelAnimationFrame(frame);
  }, [getTime, playing, loop]);

  const shown = dragging ?? time;
  return (
    <div className="space-y-1">
      <div className="relative">
        {loop && duration > 0 && (
          <div
            aria-hidden
            className="pointer-events-none absolute top-1/2 h-3 -translate-y-1/2 rounded bg-primary/25"
            style={{
              left: `${(loop.start / duration) * 100}%`,
              width: `${((loop.end - loop.start) / duration) * 100}%`,
            }}
          />
        )}
        <Slider
          aria-label="Where in the song"
          min={0}
          max={Math.max(duration, 0.01)}
          step={0.1}
          value={[shown]}
          onValueChange={([value]) => setDragging(value)}
          onValueCommit={([value]) => {
            setDragging(null);
            seek(value);
            setTime(value);
          }}
        />
      </div>
      <div className="flex justify-between text-xs tabular-nums text-muted-foreground">
        <span>{clock(shown)}</span>
        {loop && (
          <span>
            Looping {clock(loop.start)}–{clock(loop.end)}
          </span>
        )}
        <span>{clock(duration)}</span>
      </div>
    </div>
  );
};

const BigChoice: React.FC<{
  label: string;
  hint: string;
  active: boolean;
  disabled?: boolean;
  onClick: () => void;
}> = ({ label, hint, active, disabled, onClick }) => (
  <button
    type="button"
    disabled={disabled}
    onClick={onClick}
    aria-pressed={active}
    className={cn(
      "flex h-24 flex-1 flex-col items-center justify-center rounded-lg border-2 text-3xl font-bold transition-colors disabled:opacity-40",
      active
        ? "border-primary bg-primary/20 text-primary"
        : "border-border/60 bg-surface hover:border-primary/50",
    )}
  >
    {label}
    <span className="mt-1 text-xs font-normal text-muted-foreground">
      key {hint}
    </span>
  </button>
);

const AbPanel: React.FC<{
  song: BitrateCompareSong;
  stem: BitrateStem;
}> = ({ song, stem }) => {
  const player = useAbPlayer(song.songId, stem);
  const { status, active, select, toggle, seek, getTime, setLoop, loop } =
    player;
  const [blind, setBlind] = useState(false);
  const [assignment, setAssignment] = useState<Assignment>(shuffle);
  const saveTrial = useSaveBitrateTrial();
  // The last of 128/320 (or A/B) picked, for X to swap back from lossless.
  const lastCompared = useRef<"128" | "320">("128");

  const choose = useCallback(
    (version: BitrateVersion) => {
      if (version !== "lossless") lastCompared.current = version;
      select(version);
    },
    [select],
  );

  const slotOf = (version: BitrateVersion): Slot | null =>
    assignment.A === version ? "A" : assignment.B === version ? "B" : null;

  const chooseSlot = useCallback(
    (slot: Slot) => choose(assignment[slot]),
    [assignment, choose],
  );

  const swap = useCallback(() => {
    if (active === "lossless") choose(lastCompared.current);
    else choose(active === "128" ? "320" : "128");
  }, [active, choose]);

  const startBlind = (on: boolean) => {
    setBlind(on);
    if (on) {
      const next = shuffle();
      setAssignment(next);
      choose(next.A);
    }
  };

  const guess = (pick: Slot | "cant_tell") => {
    const answer: TrialAnswer =
      pick === "cant_tell"
        ? "cant_tell"
        : assignment[pick] === "320"
          ? "right"
          : "wrong";
    const reveal = `A was ${VERSION_LABEL[assignment.A]}, B was ${VERSION_LABEL[assignment.B]}`;
    saveTrial.mutate(
      {
        song_id: song.songId,
        stem,
        answer,
        at_seconds: getTime(),
      },
      {
        onSuccess: () => {
          if (answer === "right") toast.success(`Right. ${reveal}.`);
          else if (answer === "wrong") toast.error(`Wrong. ${reveal}.`);
          else toast(`${reveal}.`);
        },
        onError: (error) => toast.error(`Not saved: ${error.message}`),
      },
    );
    const next = shuffle();
    setAssignment(next);
    choose(next.A);
  };

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (isTyping(event.target) || status !== "ready") return;
      const handled = (() => {
        switch (event.key) {
          case " ":
            toggle();
            return true;
          case "1":
            if (blind) chooseSlot("A");
            else choose("128");
            return true;
          case "2":
            if (blind) chooseSlot("B");
            else choose("320");
            return true;
          case "3":
            if (!blind) choose("lossless");
            return true;
          case "x":
          case "X":
            swap();
            return true;
          case "ArrowLeft":
            seek(getTime() - SKIP_SECONDS);
            return true;
          case "ArrowRight":
            seek(getTime() + SKIP_SECONDS);
            return true;
          case "[":
            setLoop({
              start: getTime(),
              end: loop && loop.end > getTime() ? loop.end : player.duration,
            });
            return true;
          case "]":
            setLoop({ start: loop?.start ?? 0, end: getTime() });
            return true;
          case "Escape":
            setLoop(null);
            return true;
          default:
            return false;
        }
      })();
      // Space would also press whichever button has focus.
      if (handled) event.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [
    blind,
    choose,
    chooseSlot,
    getTime,
    loop,
    player.duration,
    seek,
    setLoop,
    status,
    swap,
    toggle,
  ]);

  if (status === "error") {
    return (
      <p className="text-sm text-destructive">
        {player.error ?? "Couldn't load the samples."}
      </p>
    );
  }
  const ready = status === "ready";
  const activeSlot = slotOf(active);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2 text-sm">
          <Switch checked={blind} onCheckedChange={startBlind} />
          <span className="flex items-center gap-1.5">
            <EyeOff className="h-4 w-4" />
            Blind test: hide which is which
          </span>
        </label>
        {!ready && (
          <span className="text-sm text-muted-foreground">
            Loading the three versions…
          </span>
        )}
      </div>

      <div className="flex gap-3">
        {blind ? (
          <>
            <BigChoice
              label="A"
              hint="1"
              active={activeSlot === "A"}
              disabled={!ready}
              onClick={() => chooseSlot("A")}
            />
            <BigChoice
              label="B"
              hint="2"
              active={activeSlot === "B"}
              disabled={!ready}
              onClick={() => chooseSlot("B")}
            />
          </>
        ) : (
          (["128", "320", "lossless"] as const).map((version, i) => (
            <BigChoice
              key={version}
              label={VERSION_LABEL[version]}
              hint={String(i + 1)}
              active={active === version}
              disabled={!ready}
              onClick={() => choose(version)}
            />
          ))
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="lg"
          onClick={toggle}
          disabled={!ready}
          className="min-w-32"
        >
          {player.playing ? (
            <Pause className="mr-2 h-5 w-5" />
          ) : (
            <Play className="mr-2 h-5 w-5" />
          )}
          {player.playing ? "Pause" : "Play"}
        </Button>
        <Button
          variant="outline"
          size="lg"
          onClick={swap}
          disabled={!ready}
          title="Key X"
        >
          Swap
        </Button>
        <Button
          variant="ghost"
          size="icon"
          onClick={() => seek(getTime() - SKIP_SECONDS)}
          disabled={!ready}
          aria-label={`Back ${SKIP_SECONDS} seconds`}
        >
          <Rewind className="h-5 w-5" />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          onClick={() => seek(getTime() + SKIP_SECONDS)}
          disabled={!ready}
          aria-label={`Ahead ${SKIP_SECONDS} seconds`}
        >
          <FastForward className="h-5 w-5" />
        </Button>
        <div className="ml-auto flex w-40 items-center gap-2">
          <SlidersHorizontal className="h-4 w-4 shrink-0 text-muted-foreground" />
          <Slider
            aria-label="Volume"
            min={0}
            max={1.5}
            step={0.05}
            value={[player.volume]}
            onValueChange={([value]) => player.setVolume(value)}
          />
        </div>
      </div>

      <Timeline player={player} />

      <div className="flex flex-wrap items-center gap-2">
        <Repeat className="h-4 w-4 text-muted-foreground" />
        <Button
          variant="outline"
          size="sm"
          disabled={!ready}
          onClick={() =>
            setLoop({
              start: getTime(),
              end: loop && loop.end > getTime() ? loop.end : player.duration,
            })
          }
        >
          Loop starts here
        </Button>
        <Button
          variant="outline"
          size="sm"
          disabled={!ready}
          onClick={() => setLoop({ start: loop?.start ?? 0, end: getTime() })}
        >
          Loop ends here
        </Button>
        {loop && (
          <Button variant="ghost" size="sm" onClick={() => setLoop(null)}>
            Stop looping
          </Button>
        )}
      </div>

      {blind && (
        <div className="space-y-2 rounded-lg border border-border/60 p-4">
          <p className="text-sm font-medium">Which one is 320k?</p>
          <div className="flex flex-wrap gap-2">
            <Button
              disabled={!ready || saveTrial.isPending}
              onClick={() => guess("A")}
            >
              A is 320k
            </Button>
            <Button
              disabled={!ready || saveTrial.isPending}
              onClick={() => guess("B")}
            >
              B is 320k
            </Button>
            <Button
              variant="outline"
              disabled={!ready || saveTrial.isPending}
              onClick={() => guess("cant_tell")}
            >
              Can&apos;t tell
            </Button>
          </div>
          <p className="text-xs text-muted-foreground">
            Each answer shows which was which, then A and B are shuffled again.
            The music keeps playing.
          </p>
        </div>
      )}

      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs text-muted-foreground">
        {KEYS.map(({ keys, what }) => (
          <React.Fragment key={keys}>
            <dt className="font-mono text-foreground">{keys}</dt>
            <dd>{what}</dd>
          </React.Fragment>
        ))}
      </dl>
    </div>
  );
};

const SongDetail: React.FC<{ song: BitrateCompareSong }> = ({ song }) => {
  const [stem, setStem] = useState<BitrateStem>(
    song.stems.includes("instrumental") ? "instrumental" : song.stems[0],
  );
  return (
    <div className="space-y-5">
      <div>
        <h2 className="text-lg font-semibold">{song.title}</h2>
        <p className="text-sm text-muted-foreground">{song.artist}</p>
        <TallyLine label="This song" tally={song.trials} />
      </div>
      <ToggleGroup
        type="single"
        variant="outline"
        value={stem}
        onValueChange={(value) => value && setStem(value as BitrateStem)}
        aria-label="Which stem"
      >
        {song.stems.map((s) => (
          <ToggleGroupItem key={s} value={s} className="px-4">
            {STEM_LABEL[s]}
          </ToggleGroupItem>
        ))}
      </ToggleGroup>
      {/* A new stem is a new set of three: fresh player, fresh shuffle. */}
      <AbPanel key={stem} song={song} stem={stem} />
    </div>
  );
};

/**
 * Compare bitrates: each stem of a few songs at 128k, 320k and lossless,
 * all three playing at once so switching keeps the place. A blind mode hides
 * which is which and keeps score.
 */
const AdminCompareBitratesPage: React.FC = () => {
  const { data, isLoading, error } = useBitrateCompareSongs();

  return (
    <ReviewLayout
      label="Songs with bitrate samples"
      items={isLoading ? undefined : data?.songs}
      getId={(song) => song.songId}
      isLoading={isLoading}
      error={error}
      toolbar={
        <div className="space-y-3">
          <p className="text-sm text-muted-foreground">
            Each song was separated once. Every stem was then saved as an MP3 at
            128k (what the library has now) and at 320k (what new songs get),
            and kept lossless as a reference. All three play together and the
            buttons switch which one you hear, so you hear the same moment every
            time. Listen on the speakers the songs play on.
          </p>
          {data && (
            <div className="space-y-0.5">
              <TallyLine label="All blind guesses" tally={data.trials} />
              {(Object.keys(STEM_LABEL) as BitrateStem[]).map((stem) => (
                <TallyLine
                  key={stem}
                  label={STEM_LABEL[stem]}
                  tally={data.trialsByStem[stem]}
                />
              ))}
              <p className="text-xs text-muted-foreground">
                Under 5% means you really can hear the difference.
              </p>
            </div>
          )}
        </div>
      }
      renderRow={(song) => (
        <div className="min-w-0">
          <p className="truncate font-medium">{song.title}</p>
          <p className="flex items-center gap-2 truncate text-xs text-muted-foreground">
            {song.artist} · {clock(song.duration)}
            {song.trials.right + song.trials.wrong + song.trials.cant_tell >
              0 && (
              <Badge variant="secondary" className="text-[10px]">
                {song.trials.right + song.trials.wrong + song.trials.cant_tell}{" "}
                guesses
              </Badge>
            )}
          </p>
        </div>
      )}
      renderDetail={(song) => <SongDetail song={song} />}
      empty={
        <ReviewEmpty icon={SlidersHorizontal} title="No samples yet">
          Make some with{" "}
          <code>
            python scripts/experiments/bitrate_compare.py &lt;song_id&gt;
          </code>{" "}
          in <code>backend/</code>.
        </ReviewEmpty>
      }
    />
  );
};

export default AdminCompareBitratesPage;
