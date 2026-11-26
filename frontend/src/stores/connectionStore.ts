import { create } from "zustand";

/**
 * Whether this page can currently reach the server, for the "Reconnecting…"
 * notice. Two sources:
 * - `retryingRequests`: API requests `apiFetch` is retrying because the server
 *   didn't answer (a deploy restarting the API, a network blip).
 * - `sessionSocketDown`: the session WebSocket dropped unexpectedly and is
 *   reconnecting. A deliberate disconnect (leaving the session) doesn't count.
 */
interface ConnectionState {
  retryingRequests: number;
  sessionSocketDown: boolean;
  startRetrying: () => void;
  stopRetrying: () => void;
  setSessionSocketDown: (down: boolean) => void;
}

export const useConnectionStore = create<ConnectionState>((set) => ({
  retryingRequests: 0,
  sessionSocketDown: false,
  startRetrying: () =>
    set((state) => ({ retryingRequests: state.retryingRequests + 1 })),
  stopRetrying: () =>
    set((state) => ({
      retryingRequests: Math.max(0, state.retryingRequests - 1),
    })),
  setSessionSocketDown: (down) => set({ sessionSocketDown: down }),
}));
