/**
 * Queue-related API services
 */
import { apiFetch } from "@/lib/apiFetch";
import { useApiQuery, useApiMutation, getAuthHeaders } from "./useApi";
import type {
  UseQueryOptions,
  UseMutationOptions,
} from "@tanstack/react-query";
import {
  KaraokeQueueItemWithSong as KaraokeQueueItem,
  AddToKaraokeQueueRequest,
  KaraokeQueueStateResponse,
  SessionTurn,
} from "@/types/KaraokeQueue";
import { createLogger } from "@/lib/logger";

const logger = createLogger("hook:queue");

type QueueApiResponse = KaraokeQueueStateResponse | KaraokeQueueItem[];

interface QueuePlayResponse {
  id: string;
  title: string;
  artist: string;
  album?: string | null;
  duration?: number | null;
  coverArt?: string;
  syncedLyrics?: string | null;
  plainLyrics?: string | null;
  singer: string;
}

type QueueQueryOptions = Omit<
  UseQueryOptions<
    QueueApiResponse,
    Error,
    QueueApiResponse,
    ["karaoke-queue", string]
  >,
  "queryKey" | "queryFn"
>;

/** What the turn looks like before the server has told us anything. */
const NO_TURN: SessionTurn = {
  kind: "open",
  performerId: null,
  performerName: null,
  itemId: null,
  circle: [],
};

function normalizeQueueState(
  data: QueueApiResponse,
): KaraokeQueueStateResponse {
  if (Array.isArray(data)) {
    const current = data.find((item) => item.position === 0) || null;
    const upcoming = data.filter((item) => item.position !== 0);
    return {
      current,
      upcoming,
      items: data,
      turn: NO_TURN,
    };
  }

  const current = data.current ?? null;
  const upcoming = data.upcoming ?? [];
  const items = data.items ?? [...(current ? [current] : []), ...upcoming];

  return {
    current,
    upcoming,
    items,
    turn: data.turn ?? NO_TURN,
  };
}

function parseErrorMessage(payload: unknown, fallback: string): string {
  if (
    payload &&
    typeof payload === "object" &&
    "message" in payload &&
    typeof payload.message === "string"
  ) {
    return payload.message;
  }
  return fallback;
}

/**
 * Hook: Get the current queue
 */
export function useQueue(sessionCode?: string, options?: QueueQueryOptions) {
  const query = useApiQuery<QueueApiResponse, ["karaoke-queue", string]>(
    ["karaoke-queue", sessionCode || ""],
    `karaoke-queue${sessionCode ? `?session_code=${sessionCode}` : ""}`,
    // The endpoint 400s without a session code, so there is nothing to fetch
    // until one exists.
    { ...options, enabled: !!sessionCode && (options?.enabled ?? true) },
  );

  return {
    ...query,
    data: query.data ? normalizeQueueState(query.data) : undefined,
  };
}

/**
 * Hook: Add a song to the queue
 */
export function useAddToKaraokeQueue(
  sessionCode?: string,
  options?: Omit<
    UseMutationOptions<
      KaraokeQueueItem,
      Error,
      AddToKaraokeQueueRequest,
      unknown
    >,
    "mutationFn"
  >,
) {
  return useApiMutation<KaraokeQueueItem, AddToKaraokeQueueRequest>(
    `karaoke-queue${sessionCode ? `?session_code=${sessionCode}` : ""}`,
    "post",
    options,
  );
}

/**
 * Hook: Remove an item from the queue
 */
import { useMutation } from "@tanstack/react-query";
export function useRemoveFromKaraokeQueue(
  sessionCode?: string,
  options?: Omit<
    UseMutationOptions<{ success: boolean }, Error, string, unknown>,
    "mutationFn"
  >,
) {
  // Custom mutation for dynamic URL based on id
  return useMutation<{ success: boolean }, Error, string, unknown>({
    mutationFn: async (id: string) => {
      const url = `/api/karaoke-queue/${id}${sessionCode ? `?session_code=${sessionCode}` : ""}`;
      const response = await apiFetch(url, {
        method: "DELETE",
        headers: { ...getAuthHeaders() },
      });
      if (!response.ok) {
        let errorMessage = `HTTP error! Status: ${response.status}`;
        try {
          const errorData: unknown = await response.json();
          errorMessage = parseErrorMessage(errorData, errorMessage);
        } catch (jsonError: unknown) {
          logger.error("Error parsing error response:", jsonError);
        }
        throw new Error(errorMessage);
      }
      return await response.json();
    },
    ...options,
  });
}

/**
 * Hook: Play a song from the queue (removes from queue and loads into player)
 */
export function usePlayFromKaraokeQueue(
  sessionCode?: string,
  options?: Omit<
    UseMutationOptions<QueuePlayResponse, Error, string, unknown>,
    "mutationFn"
  >,
) {
  return useMutation<QueuePlayResponse, Error, string, unknown>({
    mutationFn: async (id: string) => {
      const url = `/api/karaoke-queue/${id}/play${sessionCode ? `?session_code=${sessionCode}` : ""}`;
      const response = await apiFetch(url, {
        method: "POST",
        headers: { ...getAuthHeaders() },
      });
      if (!response.ok) {
        let errorMessage = `HTTP error! Status: ${response.status}`;
        try {
          const errorData: unknown = await response.json();
          errorMessage = parseErrorMessage(errorData, errorMessage);
        } catch (jsonError: unknown) {
          logger.error("Error parsing error response:", jsonError);
        }
        throw new Error(errorMessage);
      }
      return await response.json();
    },
    ...options,
  });
}
