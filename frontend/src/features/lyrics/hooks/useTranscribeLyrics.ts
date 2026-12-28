import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { apiGet, apiSend, useApiMutation } from "@/hooks/api/useApi";
import type {
  AlignmentQueuedResponse,
  AlignmentRunResponse,
} from "@/types/api.gen";

/** How often a run in progress is checked. */
const POLL_MS = 2000;

/**
 * Checks in a row that may come back empty before the run counts as lost. A
 * run is briefly unknown between ending and its result being stored.
 */
const MAX_EMPTY_CHECKS = 8;

const FAILED =
  "Couldn't get the lyrics from the singing. Try again, or search for them or paste them in.";

/** A run's state, without its id when a check couldn't get through. */
type RunState = Pick<AlignmentRunResponse, "state" | "outcome"> &
  Partial<Pick<AlignmentRunResponse, "taskId">>;

export interface LyricsRun {
  songId: string;
  phase: "working" | "done" | "failed";
  message: string;
}

/** What someone waiting for the words is told. */
function describe({ state, outcome }: RunState): Omit<LyricsRun, "songId"> {
  switch (state) {
    case "queued":
      return { phase: "working", message: "Waiting for its turn…" };
    case "working":
    case "unknown":
      return {
        phase: "working",
        message: "Working on the lyrics. This can take a minute or two…",
      };
    case "failed":
      return { phase: "failed", message: FAILED };
    case "done":
      return {
        phase: "done",
        message:
          outcome === "no_lyrics"
            ? "No words heard in the singing. Search for the lyrics or paste them in."
            : "",
      };
  }
}

/**
 * Starts a lyrics run for a song and follows it to the end.
 *
 * A run can fail long after the request that queued it succeeded, and nothing
 * is pushed when it does, so its state is polled.
 */
export function useTranscribeLyrics(songId: string | undefined) {
  const queryClient = useQueryClient();
  const [task, setTask] = useState<{ songId: string; taskId: string } | null>(
    null,
  );
  const [run, setRun] = useState<LyricsRun | null>(null);

  useEffect(() => {
    if (!task) return;
    let stopped = false;
    let taskId = task.taskId;
    let emptyChecks = 0;
    let timer: ReturnType<typeof setTimeout>;

    const check = async () => {
      // A check that can't get through says nothing about the run.
      const found = await apiGet<RunState>(
        `lyrics/songs/${task.songId}/align/${taskId}`,
      ).catch((): RunState => ({ state: "unknown", outcome: null }));
      if (stopped) return;

      taskId = found.taskId ?? taskId;
      emptyChecks = found.state === "unknown" ? emptyChecks + 1 : 0;
      const next = describe(
        emptyChecks >= MAX_EMPTY_CHECKS
          ? { state: "failed", outcome: null }
          : found,
      );
      setRun({ songId: task.songId, ...next });

      if (next.phase === "working") {
        timer = setTimeout(check, POLL_MS);
        return;
      }
      queryClient.invalidateQueries({ queryKey: ["songs", task.songId] });
      queryClient.invalidateQueries({
        queryKey: ["lyrics", task.songId, "alignment"],
      });
    };
    timer = setTimeout(check, POLL_MS);

    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [task, queryClient]);

  const mutation = useApiMutation<AlignmentQueuedResponse, string>(
    "lyrics/songs/:id/align",
    "post",
    {
      mutationFn: (id) =>
        apiSend<AlignmentQueuedResponse, null>(
          `lyrics/songs/${id}/align`,
          "post",
        ),
      onMutate: (id) => {
        setTask(null);
        setRun({
          songId: id,
          ...describe({ state: "queued", outcome: null }),
        });
      },
      onSuccess: ({ taskId }, id) => {
        if (taskId) {
          setTask({ songId: id, taskId });
          return;
        }
        // The song is still being added, and its lyrics come with that.
        setRun({
          songId: id,
          phase: "done",
          message: "This song's lyrics are already being worked on.",
        });
      },
      onError: (error) => {
        setRun(null);
        toast.error(`Failed to start transcription: ${error.message}`);
      },
    },
  );

  // Left over from the song shown before this one.
  const current = run?.songId === songId ? run : null;
  return {
    transcribe: () => {
      if (songId) mutation.mutate(songId);
    },
    isWorking: current?.phase === "working",
    run: current,
  };
}
