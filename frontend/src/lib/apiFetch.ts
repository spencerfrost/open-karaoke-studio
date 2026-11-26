import { createLogger } from "@/lib/logger";
import { useConnectionStore } from "@/stores/connectionStore";

const logger = createLogger("lib:apiFetch");

/** How long a request keeps retrying before giving up with the last failure. */
export const RETRY_WINDOW_MS = 20_000;

/** Delay before each successive retry; the last value repeats. */
const RETRY_DELAYS_MS = [500, 1000, 2000, 3000];

/**
 * nginx answers 502 when it can't connect to the API (a deploy restarting it),
 * so the request never reached the app and even an action like "add to queue"
 * is safe to resend. 503 is not retried: the API sends it itself ("every demo
 * seat is taken", "couldn't reach YouTube").
 */
const NEVER_ARRIVED = new Set([502]);

/**
 * 504 means nginx gave up waiting: the API may have done the work. Only reads
 * retry on it.
 */
const READ_RETRY = new Set([502, 504]);

function methodOf(input: RequestInfo | URL, init?: RequestInit): string {
  if (init?.method) return init.method.toUpperCase();
  if (input instanceof Request) return input.method.toUpperCase();
  return "GET";
}

function wait(ms: number, signal?: AbortSignal | null): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason);
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(signal?.reason);
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * `fetch` for the app's own server, riding over the few seconds a deploy (or a
 * network blip) leaves it unreachable.
 *
 * - Reads (GET/HEAD) retry on a network error and on 502/504.
 * - Everything else retries only on 502, where the request provably never
 *   reached the API. A network error on an action is not retried: the server
 *   may have done it, and doing it twice (a song queued twice) is worse than
 *   asking the guest to tap again.
 *
 * Retries stop after RETRY_WINDOW_MS, and the last response or error is
 * returned exactly as plain `fetch` would have. While retrying, the
 * "Reconnecting…" notice shows (connectionStore).
 */
export async function apiFetch(
  input: RequestInfo | URL,
  init?: RequestInit,
): Promise<Response> {
  const isRead = ["GET", "HEAD"].includes(methodOf(input, init));
  const retryStatuses = isRead ? READ_RETRY : NEVER_ARRIVED;
  const signal = init?.signal;
  const started = Date.now();
  let attempt = 0;
  let retrying = false;

  try {
    for (;;) {
      let response: Response | null = null;
      let error: unknown = null;
      try {
        // A Request body can be read once; clone it so a retry can resend it.
        response = await fetch(
          input instanceof Request ? input.clone() : input,
          init,
        );
      } catch (err) {
        error = err;
      }

      const aborted = signal?.aborted ?? false;
      const canRetry =
        !aborted &&
        (response
          ? retryStatuses.has(response.status)
          : isRead && error instanceof TypeError);
      const delay =
        RETRY_DELAYS_MS[Math.min(attempt, RETRY_DELAYS_MS.length - 1)];

      if (!canRetry || Date.now() - started + delay > RETRY_WINDOW_MS) {
        if (error !== null) throw error;
        return response as Response;
      }

      if (!retrying) {
        retrying = true;
        useConnectionStore.getState().startRetrying();
      }
      logger.warn(
        `Server unreachable (${response ? response.status : "network error"}), retrying in ${delay} ms`,
      );
      attempt++;
      await wait(delay, signal);
    }
  } finally {
    if (retrying) useConnectionStore.getState().stopRetrying();
  }
}
