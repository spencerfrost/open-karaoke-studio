import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { apiFetch, RETRY_WINDOW_MS } from "./apiFetch";
import { useConnectionStore } from "@/stores/connectionStore";

const ok = () => new Response("{}", { status: 200 });
const status = (code: number) => new Response("", { status: code });

describe("apiFetch", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", fetchMock);
    fetchMock.mockReset();
    useConnectionStore.setState({ retryingRequests: 0 });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("returns a good response without retrying", async () => {
    fetchMock.mockResolvedValueOnce(ok());
    const response = await apiFetch("/api/songs");
    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("retries a read through a restart, showing the notice meanwhile", async () => {
    fetchMock
      .mockResolvedValueOnce(status(502))
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce(ok());

    const pending = apiFetch("/api/karaoke-queue");
    await vi.advanceTimersByTimeAsync(0);
    expect(useConnectionStore.getState().retryingRequests).toBe(1);

    await vi.advanceTimersByTimeAsync(5000);
    expect((await pending).status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(useConnectionStore.getState().retryingRequests).toBe(0);
  });

  it("retries an action on 502, which never reached the API", async () => {
    fetchMock.mockResolvedValueOnce(status(502)).mockResolvedValueOnce(ok());
    const pending = apiFetch("/api/karaoke-queue", { method: "POST" });
    await vi.advanceTimersByTimeAsync(5000);
    expect((await pending).status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("doesn't resend an action after a network error or a 504", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(
      apiFetch("/api/karaoke-queue", { method: "POST" }),
    ).rejects.toThrow("Failed to fetch");

    fetchMock.mockResolvedValueOnce(status(504));
    const response = await apiFetch("/api/karaoke-queue", { method: "POST" });
    expect(response.status).toBe(504);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("doesn't retry an answer from the API itself", async () => {
    fetchMock.mockResolvedValueOnce(status(404));
    expect((await apiFetch("/api/songs/x")).status).toBe(404);
    // The API sends 503 itself ("every demo seat is taken")
    fetchMock.mockResolvedValueOnce(status(503));
    expect((await apiFetch("/api/demo/start", { method: "POST" })).status).toBe(
      503,
    );
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("gives up after the retry window with the last response", async () => {
    fetchMock.mockImplementation(async () => status(502));
    const pending = apiFetch("/api/songs");
    await vi.advanceTimersByTimeAsync(RETRY_WINDOW_MS + 5000);
    expect((await pending).status).toBe(502);
    expect(useConnectionStore.getState().retryingRequests).toBe(0);
  });
});
