import { useQueryClient } from "@tanstack/react-query";

import {
  getAuthHeaders,
  handleUnauthorized,
  useApiMutation,
  useApiQuery,
} from "@/hooks/api/useApi";
import { apiFetch } from "@/lib/apiFetch";

export type BitrateStem = "instrumental" | "vocals" | "backing_vocals";
export type BitrateVersion = "128" | "320" | "lossless";
/** A blind guess at which of A and B is 320k, as the page judged it. */
export type TrialAnswer = "right" | "wrong" | "cant_tell";

export type TrialTally = Record<TrialAnswer, number>;

export interface BitrateCompareSong {
  songId: string;
  title: string;
  artist: string;
  duration: number;
  /** The stems that have all three versions. */
  stems: BitrateStem[];
  trials: TrialTally;
}

export interface BitrateCompareList {
  songs: BitrateCompareSong[];
  trials: TrialTally;
  trialsByStem: Record<BitrateStem, TrialTally>;
}

const KEY = ["admin", "bitrate-compare"] as const;

export function useBitrateCompareSongs() {
  return useApiQuery<BitrateCompareList, typeof KEY>(
    KEY,
    "admin/bitrate-compare/songs",
  );
}

export function useSaveBitrateTrial() {
  const queryClient = useQueryClient();
  return useApiMutation<
    BitrateCompareList,
    {
      song_id: string;
      stem: BitrateStem;
      answer: TrialAnswer;
      at_seconds: number;
    }
  >("admin/bitrate-compare/trials", "post", {
    onSuccess: (list) => queryClient.setQueryData(KEY, list),
  });
}

/** One stem at one version, as FLAC bytes: the samples need the admin's
 * sign-in, so they're fetched rather than pointed at by an <audio>. */
export async function fetchBitrateSample(
  songId: string,
  stem: BitrateStem,
  version: BitrateVersion,
  signal: AbortSignal,
): Promise<ArrayBuffer> {
  const response = await apiFetch(
    `/api/admin/bitrate-compare/songs/${encodeURIComponent(songId)}/${stem}/${version}`,
    { headers: getAuthHeaders(), credentials: "include", signal },
  );
  if (!response.ok) {
    handleUnauthorized(response);
    throw new Error(
      `Couldn't load the ${version} ${stem} (${response.status})`,
    );
  }
  return response.arrayBuffer();
}
