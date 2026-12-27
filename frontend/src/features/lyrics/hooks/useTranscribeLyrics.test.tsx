import type { ReactNode } from "react";
import { act, renderHook } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { apiFetch } = vi.hoisted(() => ({ apiFetch: vi.fn() }));
vi.mock("@/lib/apiFetch", () => ({ apiFetch }));

import { useTranscribeLyrics } from "./useTranscribeLyrics";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

/** Answer the start request, then each check with the next state (the last one repeats). */
function serve(states: string[], outcome: string | null = null) {
  let next = 0;
  apiFetch.mockImplementation((_url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      return Promise.resolve(json({ taskId: "task-1", status: "pending" }));
    }
    const state = states[Math.min(next++, states.length - 1)];
    if (state === "offline") return Promise.reject(new Error("offline"));
    return Promise.resolve(json({ state, outcome }));
  });
}

function setup() {
  const client = new QueryClient();
  const invalidate = vi.spyOn(client, "invalidateQueries");
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const view = renderHook(({ id }) => useTranscribeLyrics(id), {
    wrapper,
    initialProps: { id: "song-1" },
  });
  return { ...view, invalidate };
}

const wait = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

describe("useTranscribeLyrics", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    apiFetch.mockReset();
  });
  afterEach(() => vi.useRealTimers());

  it("stays busy until the run ends, then fetches the new lyrics", async () => {
    serve(["queued", "working", "done"], "ok");
    const { result, invalidate } = setup();

    act(() => result.current.transcribe());
    await wait(4500);
    expect(result.current.isWorking).toBe(true);
    expect(invalidate).not.toHaveBeenCalled();

    await wait(2000);
    expect(result.current.isWorking).toBe(false);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["songs", "song-1"] });
    expect(apiFetch).toHaveBeenLastCalledWith(
      "/api/lyrics/songs/song-1/align/task-1",
      expect.anything(),
    );
  });

  it("says so when the run fails, and can be tried again", async () => {
    serve(["working", "failed"], "transcription_failed");
    const { result } = setup();

    act(() => result.current.transcribe());
    await wait(4500);

    expect(result.current.run?.phase).toBe("failed");
    expect(result.current.run?.message).toMatch(/try again/i);
    expect(result.current.isWorking).toBe(false);
  });

  it("says when no words were heard", async () => {
    serve(["done"], "no_lyrics");
    const { result } = setup();

    act(() => result.current.transcribe());
    await wait(2500);

    expect(result.current.run?.message).toMatch(/no words heard/i);
  });

  it("rides out checks that don't get through", async () => {
    serve(["offline", "unknown", "working", "done"], "ok");
    const { result } = setup();

    act(() => result.current.transcribe());
    await wait(4500);
    expect(result.current.isWorking).toBe(true);
    await wait(4000);
    expect(result.current.run?.phase).toBe("done");
  });

  it("follows the run that replaced its own", async () => {
    apiFetch.mockImplementation((url: string, init?: RequestInit) =>
      Promise.resolve(
        init?.method === "POST"
          ? json({ taskId: "task-1" })
          : url.endsWith("task-1")
            ? json({ state: "working", outcome: null, taskId: "task-2" })
            : json({ state: "done", outcome: "ok", taskId: "task-2" }),
      ),
    );
    const { result } = setup();

    act(() => result.current.transcribe());
    await wait(4500);

    expect(result.current.run?.phase).toBe("done");
  });

  it("gives up on a run that was taken off the queue", async () => {
    serve(["unknown"]);
    const { result } = setup();

    act(() => result.current.transcribe());
    await wait(20000);

    expect(result.current.run?.phase).toBe("failed");
  });

  it("drops the last song's message when the song changes", async () => {
    serve(["failed"]);
    const { result, rerender } = setup();
    act(() => result.current.transcribe());
    await wait(2500);

    rerender({ id: "song-2" });

    expect(result.current.run).toBeNull();
  });
});
