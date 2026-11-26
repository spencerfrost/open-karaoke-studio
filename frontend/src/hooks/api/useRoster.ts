/**
 * Roster-related API hooks
 */
import { useEffect } from "react";
import { useQueryClient, type UseQueryOptions } from "@tanstack/react-query";
import { sessionWebSocketService } from "@/services/sessionWebSocketService";
import { useApiMutation, useApiQuery } from "./useApi";
import type { SessionPerformer, SungSong } from "@/types/SessionPerformer";
import { useAccess } from "@/hooks/useAccess";
import { useSessionStore } from "@/stores/sessionStore";

type RosterQueryOptions = Omit<
  UseQueryOptions<
    SessionPerformer[],
    Error,
    SessionPerformer[],
    ["roster", string]
  >,
  "queryKey" | "queryFn"
>;

/**
 * Hook: Get the session's roster - everyone who has joined, been picked, or
 * been added by name, whether or not they have a device attached.
 */
export function useRoster(sessionCode?: string, options?: RosterQueryOptions) {
  const queryClient = useQueryClient();

  // The server broadcasts every change to who is in the rotation - a join, an
  // "Add performer", a remove and its undo. Without this, a screen keeps the
  // roster it loaded and, for example, the confirm screen can't default to
  // someone added at the TV a moment ago.
  useEffect(() => {
    if (!sessionCode) return;
    return sessionWebSocketService.on("roster_updated", () => {
      void queryClient.invalidateQueries({
        queryKey: ["roster", sessionCode],
      });
    });
  }, [queryClient, sessionCode]);

  return useApiQuery<SessionPerformer[], ["roster", string]>(
    ["roster", sessionCode || ""],
    `sessions/${sessionCode}/performers`,
    { enabled: Boolean(sessionCode), ...options },
  );
}

/**
 * Hook: Add a name to the roster without queueing anything - for pre-adding
 * someone who isn't touching a screen right now.
 */
export function useAddPerformer(sessionCode?: string) {
  return useApiMutation<SessionPerformer, { name: string }>(
    `sessions/${sessionCode}/performers`,
    "post",
  );
}

/**
 * Hook: This phone's own roster entry - the one under the name it queues as.
 * Names match the way the server matches them, `lower(trim(name))`.
 * `performer` is null while the roster loads, and when nobody by that name
 * is on it.
 */
export function useMyPerformer(): {
  performer: SessionPerformer | null;
  isLoading: boolean;
} {
  const sessionId = useSessionStore((state) => state.sessionId);
  const { singerName } = useAccess();
  const normalized = singerName?.trim().toLowerCase();
  const roster = useRoster(normalized ? (sessionId ?? undefined) : undefined);

  const performer =
    (normalized &&
      roster.data?.find((p) => p.name.trim().toLowerCase() === normalized)) ||
    null;
  return { performer, isLoading: roster.isLoading };
}

/**
 * Hook: The songs a performer has sung on any night, newest first - matched
 * by name on the server, so last month's "Sam" is tonight's "sam".
 */
export function useSingerHistory(sessionCode?: string, performerId?: number) {
  return useApiQuery<SungSong[], ["singer-history", string, number]>(
    ["singer-history", sessionCode || "", performerId ?? 0],
    `sessions/${sessionCode}/performers/${performerId}/history`,
    { enabled: Boolean(sessionCode) && performerId !== undefined },
  );
}
