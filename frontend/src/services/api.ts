import { apiFetch } from "@/lib/apiFetch";
import { createLogger } from "@/lib/logger";
import { useAuthStore } from "@/stores/authStore";

const logger = createLogger("service:api");

export type HttpMethod = "GET" | "POST" | "PUT" | "DELETE" | "PATCH";

interface ApiOptions {
  method?: HttpMethod;
  headers?: Record<string, string>;
  body?: unknown;
}

export interface ApiResponse<T> {
  data: T | null;
  error: string | null;
}

/**
 * Base API request function
 */
export async function apiRequest<T>(
  endpoint: string,
  options: ApiOptions = {},
): Promise<ApiResponse<T>> {
  try {
    const { method = "GET", headers = {}, body } = options;

    const requestOptions: RequestInit = {
      method,
      headers: {
        "Content-Type": "application/json",
        ...headers,
      },
      credentials: "include",
    };

    if (body) {
      requestOptions.body = JSON.stringify(body);
    }

    const response = await apiFetch(`${endpoint}`, requestOptions);

    const contentType = response.headers.get("Content-Type") ?? "";
    if (!contentType.includes("application/json")) {
      if (!response.ok) {
        throw new Error(`API request failed with status ${response.status}`);
      }
      return { data: null, error: "Non-JSON response received" };
    }

    const data = await response.json();

    if (!response.ok) {
      const errorMessage =
        data.error ?? `API request failed with status ${response.status}`;
      throw new Error(errorMessage);
    }

    return { data, error: null };
  } catch (error) {
    logger.error("API request error:", error);
    return {
      data: null,
      error: error instanceof Error ? error.message : "Unknown error occurred",
    };
  }
}

/**
 * File upload function
 */
export async function uploadFile<T>(
  endpoint: string,
  file: File,
  additionalData?: Record<string, unknown>,
): Promise<ApiResponse<T>> {
  try {
    const formData = new FormData();
    formData.append("audio_file", file);

    if (additionalData) {
      Object.entries(additionalData).forEach(([key, value]) => {
        formData.append(key, String(value));
      });
    }

    const response = await apiFetch(`${endpoint}`, {
      method: "POST",
      body: formData,
      credentials: "include",
    });

    const data = await response.json();

    if (!response.ok) {
      const errorMessage =
        data.error ?? `File upload failed with status ${response.status}`;
      throw new Error(errorMessage);
    }

    return { data, error: null };
  } catch (error) {
    logger.error("File upload error:", error);
    return {
      data: null,
      error: error instanceof Error ? error.message : "Unknown error occurred",
    };
  }
}

// --- Session Playlist ---

export type PlaylistStatus = "pending" | "processing" | "ready" | "failed";

export interface SessionPlaylistStatus {
  status: PlaylistStatus;
  youtube_music_url?: string;
  youtube_music_playlist_id?: string;
  song_count: number;
  error_message?: string;
  created_at: string;
  completed_at?: string;
}

export async function generateSessionPlaylist(
  sessionId: string,
): Promise<ApiResponse<SessionPlaylistStatus>> {
  // Only the session's host may create it; the session itself has just ended.
  const token = useAuthStore.getState().token;
  return apiRequest<SessionPlaylistStatus>(
    `/api/sessions/${sessionId}/playlist`,
    {
      method: "POST",
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    },
  );
}

export async function getSessionPlaylist(
  sessionId: string,
): Promise<ApiResponse<SessionPlaylistStatus>> {
  const token = useAuthStore.getState().token;
  return apiRequest<SessionPlaylistStatus>(
    `/api/sessions/${sessionId}/playlist`,
    { headers: token ? { Authorization: `Bearer ${token}` } : {} },
  );
}

/**
 * Download file function
 */
export async function downloadFile(
  endpoint: string,
  filename: string,
): Promise<void> {
  try {
    // Track downloads require a bearer token; without it the request 401s and the
    // global 401 handler logs the user out.
    const token = useAuthStore.getState().token;
    const response = await apiFetch(`${endpoint}`, {
      method: "GET",
      credentials: "include",
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });

    if (!response.ok) {
      throw new Error(`Download failed with status ${response.status}`);
    }

    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.setAttribute("download", filename);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    window.URL.revokeObjectURL(url);
  } catch (error) {
    logger.error("Download error:", error);
    throw error;
  }
}
