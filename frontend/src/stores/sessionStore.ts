import { apiFetch } from "@/lib/apiFetch";
import { create } from "zustand";
import { persist, createJSONStorage } from "zustand/middleware";
import { sessionWebSocketService } from "../services/sessionWebSocketService";
import { createLogger } from "@/lib/logger";
import { guestWindow } from "@/lib/guestWindow";
import { useAuthStore } from "./authStore";
import { generateSessionPlaylist } from "@/services/api";

const logger = createLogger("store:session");

interface ConnectedDevice {
  device_id: string;
  device_type: string;
  joined_at: string;
  is_self: boolean;
  display_name: string | null; // Add display_name to connected devices
}

interface SessionInfo {
  session_id: string;
  display_code: string;
  is_host: boolean;
  device_type: string;
  device_count: number;
  connected_devices: ConnectedDevice[];
  created_at: string;
  expires_at: string;
  is_active: boolean;
  queue_order_mode: string;
  /** Hosted by a demo pool account: a guest who joins goes straight to adding a song. */
  is_demo: boolean;
  /** Matches `owner_tag` on this session's jobs; the jobs feed never sends the code. */
  owner_tag?: string | null;
}

/** Setup a host picks before the night starts. See CreateSessionScreen. */
export interface HostSessionSetup {
  queueOrderMode?: "append" | "rotation";
  performerNames?: string[];
  /** A one-off override for tonight; does not change the stored default. */
  durationHours?: number;
  /** Seat the host on the roster. False means they run the night without singing. */
  includeHostInRoster?: boolean;
  /**
   * What the server does if this account already has a live session. Unset
   * keeps the plain get-or-create ("resume"). The create screen sends "reject"
   * so a session it didn't know about comes back as ExistingSessionError
   * instead of silently swallowing the setup.
   */
  onExisting?: "resume" | "replace" | "reject";
}

/** A live session the host already has, reported instead of creating another. */
export interface ExistingSessionDetails {
  sessionId: string;
  displayCode: string;
  createdAt: string;
}

/** Thrown by joinAsHost when `onExisting: "reject"` meets a live session. */
export class ExistingSessionError extends Error {
  readonly existing: ExistingSessionDetails;

  constructor(existing: ExistingSessionDetails) {
    super("You already have a session running");
    this.name = "ExistingSessionError";
    this.existing = existing;
  }
}

interface SessionState {
  // Session data
  sessionId: string | null;
  displayCode: string | null;
  deviceId: string | null;
  displayName: string | null; // Add display name for the current user
  /** This browser is the stage/TV, as opposed to a performer's phone. */
  isStageDevice: boolean;
  /** This user owns the session (server-derived from host_user_id). */
  isSessionOwner: boolean;
  deviceType: string;
  connectedDevices: ConnectedDevice[];
  sessionInfo: SessionInfo | null;

  // Connection state
  isConnected: boolean;
  isConnecting: boolean;
  connectionError: string | null;

  // Recovery state
  isRecovering: boolean;
  recoveryError: string | null;
  /**
   * The stage's server-side lookup for this account's live session. Kept apart
   * from `isRecovering` on purpose: the route guards swap their outlet for a
   * spinner on `isRecovering`, which would unmount the Stage page that started
   * this lookup and have it start another on remount.
   */
  isResumingAccountSession: boolean;

  // Actions
  /**
   * Get-or-create this host's session. `options` is the setup collected by the
   * stage's create-session screen and only applies when a session is actually
   * created - resuming a live one ignores it, server-side.
   */
  joinAsHost: (options?: HostSessionSetup) => Promise<void>;
  createSession: (deviceType?: string, displayName?: string) => Promise<void>;
  joinSession: (
    codeOrId: string,
    deviceType?: string,
    displayName?: string,
  ) => Promise<void>;
  recoverHostSession: () => Promise<void>;
  /**
   * Stage only: resume this account's live session when this browser has no
   * record of it (a different device, cleared storage, a stale device id).
   * Resolves true if a session was resumed.
   */
  resumeAccountHostSession: () => Promise<boolean>;
  recoverPerformerSession: () => Promise<void>; // Add performer recovery method
  recoverSession: () => Promise<void>; // Add general recovery method
  leaveSession: () => Promise<void>;
  endSession: () => Promise<void>;
  refreshSessionInfo: () => Promise<void>;
  clearSession: () => void;
}

// Storage key for host sessions
const HOST_SESSION_STORAGE_KEY = "karaoke-host-session";
// Storage key for performer sessions
const PERFORMER_SESSION_STORAGE_KEY = "karaoke-performer-session";

// localStorage, except in a guest window - see lib/guestWindow.ts.
const identityStorage = guestWindow.identityStorage;

/**
 * Joining as a guest in a browser that runs the stage makes this window a
 * guest window, so the guest's records can't overwrite the host's and the
 * host's sign-in doesn't carry over to the guest. Only the in-memory sign-in
 * is dropped; the host's stored one stays where it is for every other window.
 */
function becomeGuestWindowIfBrowserHostsStage(): void {
  if (guestWindow.isGuestWindow()) return;
  if (!guestWindow.sharedStorage.getItem(HOST_SESSION_STORAGE_KEY)) return;
  guestWindow.markGuestWindow();
  useAuthStore.setState({ token: null, user: null, isAuthenticated: false });
}

/** The device id this browser last held as the stage, if any. */
function readStoredHostDeviceId(): string | null {
  try {
    const stored = identityStorage.getItem(HOST_SESSION_STORAGE_KEY);
    return stored ? (JSON.parse(stored).deviceId ?? null) : null;
  } catch {
    return null;
  }
}

/**
 * Credentials for reading a session: the member device, plus the account token
 * when signed in (the server derives is_host from it). Built from explicit ids
 * because recovery calls this before the store holds them. hooks/api/useApi's
 * getAuthHeaders does the same from the store, but useApi imports this store.
 */
function sessionMemberHeaders(
  sessionId: string,
  deviceId: string | null,
): Record<string, string> {
  const headers: Record<string, string> = {};
  const token = useAuthStore.getState().token;
  if (token) headers.Authorization = `Bearer ${token}`;
  if (deviceId) {
    headers["X-Session-ID"] = sessionId;
    headers["X-Device-ID"] = deviceId;
  }
  return headers;
}

// Module-level reference to the active session_ended listener cleanup function.
// Ensures only one listener is registered at a time regardless of how many times
// createSession/joinSession/recoverSession is called.
let sessionEndedCleanup: (() => void) | null = null;

/**
 * (Re)registers the sole session_ended listener, dropping any previous one.
 *
 * Every path that establishes a session — create, join, and both recover
 * flows — needs this, and they must not stack listeners, so registration is
 * centralized here rather than repeated per action.
 */
function registerSessionEndedHandler(getState: () => SessionState): void {
  sessionEndedCleanup?.();
  sessionEndedCleanup = sessionWebSocketService.on("session_ended", (data) => {
    logger.info("Session ended by host:", data?.reason);
    getState().clearSession();
    if (typeof window !== "undefined" && window.location.pathname !== "/") {
      window.location.href = "/";
    }
  });
}

export const useSessionStore = create<SessionState>()(
  persist(
    (set, get) => ({
      // Initial state
      sessionId: null,
      displayCode: null,
      deviceId: null,
      displayName: null, // Initialize display name
      isStageDevice: false,
      isSessionOwner: false,
      deviceType: "performer",
      connectedDevices: [],
      sessionInfo: null,
      isConnected: false,
      isConnecting: false,
      connectionError: null,
      isRecovering: false,
      recoveryError: null,
      isResumingAccountSession: false,

      joinAsHost: async (options) => {
        set({ isConnecting: true, connectionError: null });

        try {
          const token = useAuthStore.getState().token;
          if (!token) {
            throw new Error("Not authenticated");
          }

          // Reuse this browser's device row when we already have one. Without
          // it every mount inserts another row and inflates device_count.
          const knownDeviceId = get().deviceId ?? readStoredHostDeviceId();

          const response = await apiFetch("/api/sessions/my", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              Authorization: `Bearer ${token}`,
            },
            // Each setup key is omitted when unset, so an argument-less call
            // sends exactly what it always has.
            body: JSON.stringify({
              device_type: "stage",
              ...(knownDeviceId ? { device_id: knownDeviceId } : {}),
              ...(options?.queueOrderMode
                ? { queue_order_mode: options.queueOrderMode }
                : {}),
              ...(options?.performerNames?.length
                ? { performer_names: options.performerNames }
                : {}),
              ...(options?.durationHours !== undefined
                ? { duration_hours: options.durationHours }
                : {}),
              ...(options?.includeHostInRoster !== undefined
                ? { include_host_in_roster: options.includeHostInRoster }
                : {}),
              ...(options?.onExisting
                ? { on_existing: options.onExisting }
                : {}),
            }),
          });

          if (response.status === 409) {
            const { detail } = await response.json();
            throw new ExistingSessionError({
              sessionId: detail.session_id,
              displayCode: detail.display_code,
              createdAt: detail.created_at,
            });
          }

          if (!response.ok) {
            throw new Error(
              `Failed to create host session: ${response.statusText}`,
            );
          }

          const sessionData = await response.json();

          set({
            sessionId: sessionData.session_id,
            displayCode: sessionData.display_code,
            deviceId: sessionData.device_id,
            isStageDevice: true,
            deviceType: "stage",
            isConnected: true,
            isConnecting: false,
            sessionInfo: sessionData,
            recoveryError: null,
          });

          sessionWebSocketService.connectToSession(
            sessionData.session_id,
            sessionData.device_id,
          );

          registerSessionEndedHandler(get);

          identityStorage.setItem(
            HOST_SESSION_STORAGE_KEY,
            JSON.stringify({
              sessionId: sessionData.session_id,
              deviceId: sessionData.device_id,
              timestamp: Date.now(),
            }),
          );

          logger.info("Host session joined/created:", sessionData);
        } catch (error) {
          if (error instanceof ExistingSessionError) {
            // Not a failure: the caller asked to be told, and decides next.
            set({ isConnecting: false });
            throw error;
          }
          logger.error("Failed to join/create host session:", error);
          set({
            connectionError:
              error instanceof Error
                ? error.message
                : "Failed to create session",
            isConnecting: false,
          });
          throw error;
        }
      },

      createSession: async (deviceType = "stage", displayName) => {
        set({ isConnecting: true, connectionError: null });

        try {
          // Get auth token for the request
          const token = useAuthStore.getState().token;
          const headers: Record<string, string> = {
            "Content-Type": "application/json",
          };
          if (token) {
            headers["Authorization"] = `Bearer ${token}`;
          }

          const response = await apiFetch("/api/sessions", {
            method: "POST",
            headers,
            body: JSON.stringify({
              device_type: deviceType,
              display_name: displayName,
            }),
          });

          if (!response.ok) {
            throw new Error(`Failed to create session: ${response.statusText}`);
          }

          const sessionData = await response.json();

          set({
            sessionId: sessionData.session_id,
            displayCode: sessionData.display_code,
            deviceId: sessionData.device_id,
            displayName: displayName || null, // Store the display name
            // The device role has to follow what was actually asked for:
            // RequireCapability's device="performer" check routes on this
            // flag, so forcing it true here sent performers who created a
            // session to the stage screen.
            isStageDevice: deviceType === "stage",
            deviceType,
            isConnected: true,
            isConnecting: false,
            sessionInfo: sessionData,
            recoveryError: null, // Clear any recovery errors
          });

          // Update WebSocket services for new session
          sessionWebSocketService.connectToSession(
            sessionData.session_id,
            sessionData.device_id,
          );

          registerSessionEndedHandler(get);

          // Store host session data in localStorage for recovery
          identityStorage.setItem(
            HOST_SESSION_STORAGE_KEY,
            JSON.stringify({
              sessionId: sessionData.session_id,
              deviceId: sessionData.device_id,
              timestamp: Date.now(),
            }),
          );

          logger.info("Session created:", sessionData);
        } catch (error) {
          logger.error("Failed to create session:", error);
          set({
            connectionError:
              error instanceof Error
                ? error.message
                : "Failed to create session",
            isConnecting: false,
          });
          throw error; // Re-throw to allow caller to handle
        }
      },

      joinSession: async (
        codeOrId: string,
        deviceType = "performer",
        displayName?: string,
      ) => {
        set({ isConnecting: true, connectionError: null });

        try {
          const endpoint =
            codeOrId.length === 4 ? "join-by-code" : "join-by-id";
          const response = await apiFetch(`/api/sessions/${endpoint}`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              code: codeOrId.length === 4 ? codeOrId : undefined,
              session_id: codeOrId.length !== 4 ? codeOrId : undefined,
              device_type: deviceType,
              display_name: displayName, // Send display name to backend
            }),
          });

          if (!response.ok) {
            throw new Error(`Failed to join session: ${response.statusText}`);
          }

          const sessionData = await response.json();

          // Before connecting: the socket would otherwise claim the host's
          // authority with the host's token.
          if (!sessionData.is_host) becomeGuestWindowIfBrowserHostsStage();

          set({
            sessionId: sessionData.session_id,
            displayCode: sessionData.display_code,
            deviceId: sessionData.device_id,
            displayName: displayName || null, // Store the display name
            isStageDevice: sessionData.is_host,
            deviceType,
            isConnected: true,
            isConnecting: false,
            sessionInfo: sessionData,
          });

          // Update WebSocket services for new session
          sessionWebSocketService.connectToSession(
            sessionData.session_id,
            sessionData.device_id,
          );

          registerSessionEndedHandler(get);

          // Store session data for recovery
          if (sessionData.is_host) {
            // Host session
            identityStorage.setItem(
              HOST_SESSION_STORAGE_KEY,
              JSON.stringify({
                sessionId: sessionData.session_id,
                deviceId: sessionData.device_id,
                timestamp: Date.now(),
              }),
            );
          } else if (displayName) {
            // Performer session
            identityStorage.setItem(
              PERFORMER_SESSION_STORAGE_KEY,
              JSON.stringify({
                sessionId: sessionData.session_id,
                deviceId: sessionData.device_id,
                displayName,
                timestamp: Date.now(),
              }),
            );
          }

          logger.info("Joined session:", sessionData);
        } catch (error) {
          logger.error("Failed to join session:", error);
          set({
            connectionError:
              error instanceof Error ? error.message : "Failed to join session",
            isConnecting: false,
          });
          throw error;
        }
      },

      recoverHostSession: async () => {
        const storedSession = identityStorage.getItem(HOST_SESSION_STORAGE_KEY);
        if (!storedSession) {
          return; // No stored session to recover
        }

        set({ isRecovering: true, recoveryError: null });

        try {
          const { sessionId, deviceId } = JSON.parse(storedSession);

          // Validate that we have the required data
          if (!sessionId || !deviceId) {
            logger.warn(
              "Invalid host session data in localStorage - missing sessionId or deviceId",
            );
            identityStorage.removeItem(HOST_SESSION_STORAGE_KEY);
            set({ isRecovering: false });
            return;
          }

          // Use new validation API endpoint from Phase 1
          const validationResponse = await apiFetch(
            `/api/sessions/${sessionId}/validate`,
          );
          if (!validationResponse.ok) {
            if (
              validationResponse.status === 404 ||
              validationResponse.status === 410
            ) {
              // Session not found or expired - clear stored data
              identityStorage.removeItem(HOST_SESSION_STORAGE_KEY);
              set({ isRecovering: false });
              return;
            }
            throw new Error(
              `Failed to validate session: ${validationResponse.statusText}`,
            );
          }

          const validationData = await validationResponse.json();
          if (!validationData.valid) {
            // Session is invalid - clear stored data
            identityStorage.removeItem(HOST_SESSION_STORAGE_KEY);
            set({ isRecovering: false });
            return;
          }

          // Get full session info. The server derives is_host from the
          // account token, so a host whose token is gone is told "not host".
          const response = await apiFetch(`/api/sessions/${sessionId}/info`, {
            headers: sessionMemberHeaders(sessionId, deviceId),
          });
          if (!response.ok) {
            throw new Error(
              `Failed to get session info: ${response.statusText}`,
            );
          }

          const sessionData = await response.json();

          // Verify we're still the host
          if (!sessionData.is_host) {
            identityStorage.removeItem(HOST_SESSION_STORAGE_KEY);
            set({ isRecovering: false });
            return;
          }

          set({
            sessionId: sessionData.session_id,
            displayCode: sessionData.display_code,
            deviceId,
            isStageDevice: true,
            deviceType: "stage",
            isConnected: true,
            isRecovering: false,
            sessionInfo: sessionData,
          });

          // Reconnect WebSocket
          sessionWebSocketService.connectToSession(
            sessionData.session_id,
            deviceId,
          );

          registerSessionEndedHandler(get);

          logger.info("Host session recovered:", sessionData);
        } catch (error) {
          logger.error("Failed to recover host session:", error);
          set({
            recoveryError:
              error instanceof Error
                ? error.message
                : "Failed to recover session",
            isRecovering: false,
          });
          // Clear corrupted stored data
          identityStorage.removeItem(HOST_SESSION_STORAGE_KEY);
        }
      },

      resumeAccountHostSession: async () => {
        const token = useAuthStore.getState().token;
        if (!token) return false;

        set({ isResumingAccountSession: true, recoveryError: null });

        try {
          const response = await apiFetch("/api/sessions/my", {
            headers: { Authorization: `Bearer ${token}` },
          });
          if (response.status === 401) {
            // A stale token (expired, or signed with a different key) would
            // otherwise leave a "logged in" host on the create screen, whose
            // submit fails the same way.
            useAuthStore.getState().expireSession();
            return false;
          }
          if (!response.ok) {
            throw new Error(
              `Failed to look up host session: ${response.statusText}`,
            );
          }

          const live = await response.json();
          if (!live) return false;

          await get().joinAsHost({ onExisting: "resume" });
          logger.info("Resumed account host session:", live.session_id);
          return true;
        } catch (error) {
          // Falling through to the create screen is safe: its "reject" submit
          // still catches a live session this lookup missed.
          logger.error("Failed to resume account host session:", error);
          return false;
        } finally {
          set({ isResumingAccountSession: false });
        }
      },

      recoverSession: async () => {
        // Try to recover host session first
        await get().recoverHostSession();

        // If no host session was recovered, try performer session
        const state = get();
        if (!state.sessionId) {
          await get().recoverPerformerSession();
        }
      },

      recoverPerformerSession: async () => {
        const storedSession = identityStorage.getItem(
          PERFORMER_SESSION_STORAGE_KEY,
        );
        if (!storedSession) {
          return; // No stored session to recover
        }

        set({ isRecovering: true, recoveryError: null });

        try {
          const { sessionId, deviceId, displayName } =
            JSON.parse(storedSession);

          // Validate that we have the required data
          if (!sessionId || !deviceId) {
            logger.warn(
              "Invalid performer session data in localStorage - missing sessionId or deviceId",
            );
            identityStorage.removeItem(PERFORMER_SESSION_STORAGE_KEY);
            set({ isRecovering: false });
            return;
          }

          // Use new validation API endpoint from Phase 1
          const validationResponse = await apiFetch(
            `/api/sessions/${sessionId}/validate`,
          );
          if (!validationResponse.ok) {
            if (
              validationResponse.status === 404 ||
              validationResponse.status === 410
            ) {
              // Session not found or expired - clear stored data
              identityStorage.removeItem(PERFORMER_SESSION_STORAGE_KEY);
              set({ isRecovering: false });
              return;
            }
            throw new Error(
              `Failed to validate session: ${validationResponse.statusText}`,
            );
          }

          const validationData = await validationResponse.json();
          if (!validationData.valid) {
            // Session is invalid - clear stored data
            identityStorage.removeItem(PERFORMER_SESSION_STORAGE_KEY);
            set({ isRecovering: false });
            return;
          }

          // Get full session info
          const response = await apiFetch(`/api/sessions/${sessionId}/info`, {
            headers: sessionMemberHeaders(sessionId, deviceId),
          });
          if (!response.ok) {
            throw new Error(
              `Failed to get session info: ${response.statusText}`,
            );
          }

          const sessionData = await response.json();

          set({
            sessionId: sessionData.session_id,
            displayCode: sessionData.display_code,
            deviceId,
            displayName,
            isStageDevice: false,
            deviceType: "performer",
            isConnected: true,
            isRecovering: false,
            sessionInfo: sessionData,
          });

          // Reconnect WebSocket
          sessionWebSocketService.connectToSession(
            sessionData.session_id,
            deviceId,
          );

          registerSessionEndedHandler(get);

          logger.info("Performer session recovered:", sessionData);
        } catch (error) {
          logger.error("Failed to recover performer session:", error);
          set({
            recoveryError:
              error instanceof Error
                ? error.message
                : "Failed to recover session",
            isRecovering: false,
          });
          // Clear corrupted stored data
          identityStorage.removeItem(PERFORMER_SESSION_STORAGE_KEY);
        }
      },

      leaveSession: async () => {
        const { sessionId, isStageDevice } = get();
        if (!sessionId) return;

        try {
          // /leave identifies the device by its session credential; without these
          // headers the request is rejected and this device stays listed as connected.
          const { deviceId } = get();
          const token = useAuthStore.getState().token;
          const response = await apiFetch(`/api/sessions/${sessionId}/leave`, {
            method: "POST",
            headers: {
              ...(token ? { Authorization: `Bearer ${token}` } : {}),
              ...(deviceId
                ? { "X-Session-ID": sessionId, "X-Device-ID": deviceId }
                : {}),
            },
          });

          if (!response.ok) {
            logger.warn(
              "Failed to leave session on server:",
              response.statusText,
            );
          }
        } catch (error) {
          logger.warn("Error leaving session:", error);
        }

        // Clear stored session data for hosts and performers
        if (isStageDevice) {
          identityStorage.removeItem(HOST_SESSION_STORAGE_KEY);
        } else {
          identityStorage.removeItem(PERFORMER_SESSION_STORAGE_KEY);
        }

        // Clear local state regardless of server response
        get().clearSession();
      },

      /**
       * End the night: retire the session for everyone, not just this device.
       *
       * The server keeps the row, its queue and its playback state - a session
       * is retired, never deleted - so the recap and the history survive. Only
       * the owning host may do this; `leaveSession` is the per-device verb.
       */
      endSession: async () => {
        const { sessionId } = get();
        if (!sessionId) return;

        // Drop the session_ended listener first. The server broadcasts it to
        // the whole room, this socket included, and its handler hard-navigates
        // to "/" - which would tear down the recap before it renders. Ending
        // the session deliberately is not the same as being told it ended.
        sessionEndedCleanup?.();
        sessionEndedCleanup = null;

        try {
          const token = useAuthStore.getState().token;
          const response = await apiFetch(`/api/sessions/${sessionId}`, {
            method: "DELETE",
            headers: token ? { Authorization: `Bearer ${token}` } : {},
          });

          if (!response.ok) {
            throw new Error(`Failed to end session: ${response.statusText}`);
          }

          logger.info("Session ended:", sessionId);
        } finally {
          // Fire and forget - the recap modal polls for the result itself.
          generateSessionPlaylist(sessionId).catch((error) =>
            logger.warn("Failed to trigger playlist generation:", error),
          );
          get().clearSession();
        }
      },

      refreshSessionInfo: async () => {
        const { sessionId, deviceId } = get();
        if (!sessionId) return;

        try {
          const response = await apiFetch(`/api/sessions/${sessionId}/info`, {
            headers: sessionMemberHeaders(sessionId, deviceId),
          });
          if (!response.ok) {
            throw new Error(
              `Failed to get session info: ${response.statusText}`,
            );
          }

          const sessionData = await response.json();
          set({ sessionInfo: sessionData });
        } catch (error) {
          logger.error("Failed to refresh session info:", error);
        }
      },

      clearSession: () => {
        // Remove session_ended listener before disconnecting
        sessionEndedCleanup?.();
        sessionEndedCleanup = null;

        // Disconnect WebSocket services before clearing session
        sessionWebSocketService.disconnect();

        // Clear both stored records to prevent stale data
        identityStorage.removeItem(HOST_SESSION_STORAGE_KEY);
        identityStorage.removeItem(PERFORMER_SESSION_STORAGE_KEY);

        set({
          sessionId: null,
          displayCode: null,
          deviceId: null,
          displayName: null, // Clear display name
          isStageDevice: false,
          isSessionOwner: false,
          deviceType: "performer",
          connectedDevices: [],
          sessionInfo: null,
          isConnected: false,
          isConnecting: false,
          connectionError: null,
          isRecovering: false,
          recoveryError: null,
          isResumingAccountSession: false,
        });
      },
    }),
    {
      name: "karaoke-zustand-session", // Different key to avoid conflicts with manual localStorage
      storage: createJSONStorage(() => identityStorage),
      // Don't persist anything - we handle persistence manually for recovery
      partialize: () => ({}),
    },
  ),
);

// The server is the authority on session ownership - it compares the token against
// host_user_id. It answers the `authenticate` message sent on every WebSocket open with
// session_connected, so this also corrects ownership after a reconnect. It says nothing
// about the device role, which this client decides for itself. Registered once at module
// scope against the singleton.
sessionWebSocketService.on("session_connected", (data) => {
  const isSessionOwner = Boolean(
    (data as { is_session_owner?: boolean })?.is_session_owner,
  );
  logger.info("Session ownership resolved by server:", isSessionOwner);
  useSessionStore.setState({ isSessionOwner });
});
