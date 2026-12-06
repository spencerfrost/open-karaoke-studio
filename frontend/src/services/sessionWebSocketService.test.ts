import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import SessionWebSocketService from "./sessionWebSocketService";

/** A socket whose events the test fires, so `onclose` can arrive late. */
class FakeSocket {
  static readonly OPEN = 1;
  static all: FakeSocket[] = [];
  readyState = 0;
  sent: { type: string }[] = [];
  onopen?: () => void;
  onclose?: (event: { code: number; reason: string }) => void;
  onerror?: (event: unknown) => void;
  onmessage?: (event: { data: string }) => void;

  constructor() {
    FakeSocket.all.push(this);
  }
  send(data: string) {
    this.sent.push(JSON.parse(data));
  }
  close() {
    this.readyState = 2;
  }
  open() {
    this.readyState = FakeSocket.OPEN;
    this.onopen?.();
  }
  closed(code: number) {
    this.readyState = 3;
    this.onclose?.({ code, reason: "" });
  }
}

describe("SessionWebSocketService connecting twice", () => {
  beforeEach(() => {
    FakeSocket.all = [];
    vi.useFakeTimers();
    vi.stubGlobal("WebSocket", FakeSocket);
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("keeps sending on the live socket when the dropped one closes late", () => {
    const service = new SessionWebSocketService();
    service.connectToSession("ABCD", "device");
    service.connectToSession("ABCD", "device");
    const [dropped, live] = FakeSocket.all;

    dropped.closed(1006);
    live.open();
    vi.advanceTimersByTime(60_000);

    // The live one authenticated, and no third socket was opened.
    expect(live.sent[0].type).toBe("authenticate");
    expect(FakeSocket.all).toHaveLength(2);
    service.updatePerformanceControl("vocal_volume", 0.5);
    expect(live.sent[live.sent.length - 1]).toEqual({
      type: "update_performance_control",
      control: "vocal_volume",
      value: 0.5,
    });
  });

  it("still reconnects when the live socket drops", () => {
    const service = new SessionWebSocketService();
    service.connectToSession("ABCD", "device");
    FakeSocket.all[0].open();

    FakeSocket.all[0].closed(1006);
    vi.advanceTimersByTime(2_000);

    expect(FakeSocket.all).toHaveLength(2);
    service.disconnect();
  });
});
