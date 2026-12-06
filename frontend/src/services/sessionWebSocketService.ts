/**
 * Unified Session WebSocket Service
 * Handles all session-related WebSocket communication:
 * - Performance controls and player state
 * - Queue management
 * - Real-time session synchronization
 */

import { useConnectionStore } from "@/stores/connectionStore";
import { createLogger } from "@/lib/logger";
import { useAuthStore } from "@/stores/authStore";
import type { PerformerPresence } from "@/types/Presence";

const logger = createLogger("websocket:session");

interface QueueItem {
  id: string;
  songId: string;
  singer: string;
  /** The roster seat this song belongs to. */
  performerId?: number | null;
  position: number;
  addedAt?: string;
  song: {
    id: string;
    title: string;
    artist: string;
    album?: string;
    duration?: number;
    syncedLyrics?: string;
    plainLyrics?: string;
  };
}

interface PerformanceState {
  vocal_volume: number;
  instrumental_volume: number;
  lyrics_size: "small" | "medium" | "large";
  lyrics_offset: number;
  current_time: number;
  duration: number;
  is_playing: boolean;
  current_song_id?: string | null;
  is_ready?: boolean;
}

type ControlValue = number | string | boolean | null;

interface SessionWebSocketEvents {
  // Session connection events
  session_connected: (data: {
    session_id: string;
    device_id: string;
    is_session_owner: boolean;
    performance_state: PerformanceState;
    /** Same shape as `presence_updated.performers`. */
    presence?: PerformerPresence[];
  }) => void;
  session_error: (data: { error: string }) => void;
  session_ended: (data: { reason: string }) => void;

  // Authentication events
  auth_failed: (data: { reason: string }) => void;
  permission_denied: (data: { action: string; reason: string }) => void;

  // Performance control events
  performance_state: (data: { state: PerformanceState }) => void;
  control_updated: (data: { control: string; value: ControlValue }) => void;
  playback_play: () => void;
  playback_pause: () => void;
  song_loaded: (data: { state: PerformanceState }) => void;
  song_ready: (data: { state: PerformanceState }) => void;

  // Queue events
  queue_joined: (data: { room: string }) => void;
  queue_updated: (data: {
    current?: QueueItem | null;
    upcoming?: QueueItem[];
    items?: QueueItem[];
    trigger?: string;
  }) => void;
  // Someone joined, left, or came back - the roster list is stale.
  roster_updated: (data: { name: string }) => void;

  // Presence events
  /** Whose phones are open, per roster seat with a phone linked. Room-wide. */
  presence_updated: (data: { performers: PerformerPresence[] }) => void;
  /** Reply to this device's own `presence` report: which seat it is. */
  presence_acknowledged: (data: { performer_id: number | null }) => void;

  // Lyrics events
  /** A song shows other lyrics now (someone picked another option). */
  lyrics_changed: (data: { song_id: string }) => void;
  /** Someone asked the TV to open the lyrics options panel in this mode. */
  lyrics_options_opened: (data: { mode: LyricsOptionsMode }) => void;
  lyrics_options_closed: () => void;
}

/** "words": options with other words. "timing": the same words timed other ways. */
export type LyricsOptionsMode = "words" | "timing";

/** What this page reports about itself. See setPresence. */
export interface PagePresence {
  /** The page is on screen (Page Visibility API). */
  visible: boolean;
  /** The page is the performance controls. */
  onControls: boolean;
}

type EventData =
  | PerformanceState
  | { error: string }
  | { room: string }
  | {
      current?: QueueItem | null;
      upcoming?: QueueItem[];
      items?: QueueItem[];
      trigger?: string;
    }
  | { control: string; value: ControlValue }
  | { reason: string }
  | { action: string; reason: string }
  | { name: string }
  | { performers: PerformerPresence[] }
  | { performer_id: number | null }
  | { song_id: string }
  | { mode: LyricsOptionsMode }
  | undefined;

function socketUrl(sessionId: string): string {
  if (import.meta.env.DEV) {
    // Development mode - use the current host to leverage Vite proxy
    return `${window.location.protocol === "https:" ? "wss:" : "ws:"}//${window.location.host}/ws/session/${sessionId}`;
  }
  // Production mode - use direct URLs
  const backendUrl =
    import.meta.env.VITE_BACKEND_URL ||
    `${window.location.protocol}//${window.location.host}`;
  return `${backendUrl.replace("http", "ws")}/ws/session/${sessionId}`;
}

class SessionWebSocketService {
  private websocket: WebSocket | null = null;
  private listeners: Map<string, Set<(data: EventData) => void>> = new Map();
  private isConnected = false;
  private reconnectAttempts = 0;
  private reconnectTimeout: ReturnType<typeof setTimeout> | null = null;
  private currentSessionId: string | null = null;
  // The session-member credential (the REST X-Device-ID), sent in the opening
  // `authenticate` message.
  private memberDeviceId: string | null = null;
  // This socket's ephemeral id, assigned by the server's session_connected greeting.
  private deviceId: string | null = null;
  // The last presence this page reported. Kept across reconnects and resent on
  // every open, the same way authentication is.
  private presence: PagePresence | null = null;

  constructor() {
    // Don't initialize connection immediately - wait for session
  }

  private initializeConnection(url: string) {
    try {
      logger.debug(
        "Attempting to connect to unified session WebSocket at:",
        url,
      );

      this.websocket = new WebSocket(url);
      this.setupEventHandlers();
    } catch (error) {
      logger.error(
        "Failed to initialize unified session WebSocket connection:",
        error,
      );
      this.scheduleReconnect();
    }
  }

  /**
   * Every handler ignores a socket this service has moved on from. Closing a
   * socket fires its `onclose` later, when `this.websocket` may already be the
   * next one: acting on it would drop the live socket, leaving a device that
   * hears the session but can't send.
   */
  private setupEventHandlers() {
    const socket = this.websocket;
    if (!socket) return;
    const isStale = () => this.websocket !== socket;

    socket.onopen = () => {
      if (isStale()) return;
      logger.debug("Connected to unified session WebSocket");
      this.isConnected = true;

      // The server ignores everything until this arrives: the device id proves session
      // membership, and the token (if we hold one) claims host authority. The server
      // decides ownership and answers in session_connected. Runs on every open, so
      // reconnects re-authenticate automatically.
      const token = useAuthStore.getState().token;
      this.send({
        type: "authenticate",
        device_id: this.memberDeviceId,
        ...(token ? { token } : {}),
      });

      // Initialize both performance and queue functionality
      this.send({ type: "join_performance" });
      this.send({ type: "join_queue_room" });

      if (this.presence) this.sendPresence(this.presence);
    };

    socket.onclose = (event) => {
      if (isStale()) return;
      logger.debug(
        "Disconnected from unified session WebSocket:",
        event.code,
        event.reason,
      );
      this.isConnected = false;
      this.websocket = null;

      // 1000 = normal closure. 1008 = the server says this device isn't a member of
      // a live session; retrying with the same credential can't succeed.
      if (event.code === 1008) {
        logger.error(
          `Session WebSocket rejected: ${event.reason}. Not reconnecting.`,
        );
      } else if (event.code !== 1000) {
        // An unexpected drop (a deploy restarting the API, a network blip):
        // show "Reconnecting…" until the server admits us again.
        useConnectionStore.getState().setSessionSocketDown(true);
        this.scheduleReconnect();
      }
    };

    socket.onerror = (error) => {
      if (isStale()) return;
      logger.error("Unified session WebSocket connection error:", error);
      this.isConnected = false;
    };

    socket.onmessage = (event) => {
      if (isStale()) return;
      try {
        const data = JSON.parse(event.data);
        logger.debug("Unified session WebSocket received:", data);

        // Hydrate the ephemeral WebSocket device ID from the server's greeting
        if (data.type === "session_connected" && data.device_id) {
          this.deviceId = data.device_id;
          // Reset backoff only once the server has admitted us. Resetting on open
          // turns a socket that opens and then drops into a ~1s reconnect loop.
          this.reconnectAttempts = 0;
          useConnectionStore.getState().setSessionSocketDown(false);
        }

        // Never let an authority failure pass silently - this class of bug went
        // unnoticed for months because nothing listened for it.
        if (data.type === "permission_denied") {
          logger.error(
            `Action "${data.action}" rejected by server: ${data.reason}. This connection does not hold host authority.`,
          );
        } else if (data.type === "auth_failed") {
          logger.error(`Session authentication failed: ${data.reason}`);
        }

        // Emit the event to all registered listeners
        this.emit(data.type, data);
      } catch (error) {
        logger.error("Error parsing unified session WebSocket message:", error);
      }
    };
  }

  private scheduleReconnect() {
    if (!this.currentSessionId) {
      logger.debug("No session ID - not scheduling reconnect");
      return;
    }

    // Never give up reconnecting for personal use - just slow down the attempts
    if (this.reconnectTimeout) {
      clearTimeout(this.reconnectTimeout);
    }

    // Cap at 30 seconds, but never stop trying
    const delay = Math.min(1000 * Math.pow(1.5, this.reconnectAttempts), 30000);
    logger.debug(
      `Scheduling unified session WebSocket reconnect in ${delay / 1000}s (attempt ${this.reconnectAttempts + 1})`,
    );

    this.reconnectTimeout = setTimeout(() => {
      this.reconnectAttempts++;
      if (this.currentSessionId) {
        this.initializeConnection(socketUrl(this.currentSessionId));
      }
    }, delay);
  }

  private send(message: Record<string, unknown>) {
    if (this.websocket && this.websocket.readyState === WebSocket.OPEN) {
      this.websocket.send(JSON.stringify(message));
    } else {
      logger.warn(
        "Cannot send unified session message: WebSocket not connected",
      );
    }
  }

  private emit(eventName: string, data: EventData) {
    const eventListeners = this.listeners.get(eventName);
    if (eventListeners) {
      eventListeners.forEach((listener) => {
        try {
          listener(data);
        } catch (error) {
          logger.error(
            `Error in unified session ${eventName} listener:`,
            error,
          );
        }
      });
    }
  }

  /**
   * Add an event listener for session events
   */
  on<T extends keyof SessionWebSocketEvents>(
    event: T,
    listener: SessionWebSocketEvents[T],
  ) {
    if (!this.listeners.has(event)) {
      this.listeners.set(event, new Set());
    }
    // Cast the listener to match our storage type
    this.listeners.get(event)!.add(listener as (data: EventData) => void);

    // Return cleanup function
    return () => {
      this.off(event, listener);
    };
  }

  /**
   * Remove an event listener
   */
  off<T extends keyof SessionWebSocketEvents>(
    event: T,
    listener: SessionWebSocketEvents[T],
  ) {
    const eventListeners = this.listeners.get(event);
    if (eventListeners) {
      eventListeners.delete(listener as (data: EventData) => void);
      if (eventListeners.size === 0) {
        this.listeners.delete(event);
      }
    }
  }

  /**
   * Connect to a session.
   *
   * The server admits only session members: the opening `authenticate` message carries
   * `deviceId`, and host authority comes from the auth token in that same message - it
   * is never derived from the connection URL.
   *
   * @param sessionId The session ID to connect to
   * @param deviceId The device id minted when this device joined or created the session
   */
  connectToSession(sessionId: string, deviceId: string) {
    logger.debug(
      "Connecting to unified session WebSocket for session:",
      sessionId,
    );
    this.disconnect(); // Clean up any existing connection first
    this.currentSessionId = sessionId;
    this.memberDeviceId = deviceId;
    this.reconnectAttempts = 0;

    this.initializeConnection(socketUrl(sessionId));
  }

  /**
   * Check if WebSocket is connected
   */
  isConnectionActive(): boolean {
    return this.isConnected && this.websocket?.readyState === WebSocket.OPEN;
  }

  /**
   * Get current device ID (set after connection)
   */
  getDeviceId(): string | null {
    return this.deviceId;
  }

  // === PERFORMANCE CONTROL METHODS ===

  /** Open the lyrics options panel on the session's TV, for whoever has the mouse. */
  openLyricsOptions(mode: LyricsOptionsMode) {
    this.send({ type: "open_lyrics_options", mode });
  }

  closeLyricsOptions() {
    this.send({ type: "close_lyrics_options" });
  }

  /**
   * Update performance control (volume, lyrics, etc.)
   */
  updatePerformanceControl(control: string, value: ControlValue) {
    this.send({
      type: "update_performance_control",
      control,
      value,
    });
  }

  /**
   * Update player state (playback position, duration, etc.)
   */
  updatePlayerState(state: {
    isPlaying?: boolean;
    currentTime?: number;
    duration?: number;
  }) {
    this.send({
      type: "update_player_state",
      ...state,
    });
  }

  /**
   * Send play command
   */
  playback() {
    this.send({ type: "playback_play" });
  }

  /**
   * Send pause command
   */
  pause() {
    this.send({ type: "playback_pause" });
  }

  /**
   * Notify that a song has been loaded
   */
  songLoaded(songId: string, duration: number) {
    this.send({
      type: "song_loaded",
      songId,
      duration,
      currentTime: 0,
      isPlaying: false,
    });
  }

  /**
   * Notify that a song is ready to play
   */
  songReady(songId: string, duration: number) {
    this.send({
      type: "song_ready",
      songId,
      duration,
      currentTime: 0,
      isPlaying: false,
      isReady: true,
    });
  }

  /**
   * The song's audio didn't load. The server gives its turn back to the
   * singer, since nobody sang it.
   */
  songFailed(songId: string) {
    this.send({ type: "song_failed", songId });
  }

  // === PRESENCE ===

  /**
   * Report whether this page is on screen and whether it is the controls.
   *
   * Remembered, so a reconnect reports again without being asked. Sent only
   * when it changes - a phone flips visibility constantly, and each report the
   * server sees as a change goes out to the whole room.
   */
  setPresence(presence: PagePresence) {
    const previous = this.presence;
    this.presence = presence;
    if (
      previous &&
      previous.visible === presence.visible &&
      previous.onControls === presence.onControls
    ) {
      return;
    }
    if (this.isConnectionActive()) this.sendPresence(presence);
  }

  private sendPresence(presence: PagePresence) {
    this.send({
      type: "presence",
      visible: presence.visible,
      on_controls: presence.onControls,
    });
  }

  // === QUEUE MANAGEMENT METHODS ===

  /**
   * Request queue update
   */
  requestQueueUpdate() {
    this.send({ type: "request_queue_update" });
  }

  /**
   * Manually disconnect the WebSocket
   */
  disconnect() {
    if (this.reconnectTimeout) {
      clearTimeout(this.reconnectTimeout);
      this.reconnectTimeout = null;
    }

    if (this.websocket) {
      this.websocket.close(1000, "Manual disconnect"); // Normal closure
      this.websocket = null;
    }

    this.isConnected = false;
    this.reconnectAttempts = 0;
    useConnectionStore.getState().setSessionSocketDown(false);
    this.currentSessionId = null;
    this.memberDeviceId = null;
    this.deviceId = null; // cleared until next session_connected
  }

  /**
   * Manually reconnect the WebSocket
   */
  reconnect() {
    if (this.currentSessionId && this.memberDeviceId) {
      const sessionId = this.currentSessionId;
      const deviceId = this.memberDeviceId;
      this.disconnect();
      this.connectToSession(sessionId, deviceId);
    }
  }
}

// Create singleton instance
export const sessionWebSocketService = new SessionWebSocketService();

export default SessionWebSocketService;
