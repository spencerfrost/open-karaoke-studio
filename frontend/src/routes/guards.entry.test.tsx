import { describe, expect, it, vi } from "vitest";
import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderRoute } from "@/test/routing";
import { render } from "@/test/utils";
import { useAuthStore } from "@/stores/authStore";
import { updateStore } from "@/test/zustand";
import AppRoutes from "./AppRoutes";

// Entry is deliberately left unmocked here (unlike guards.test.tsx) so these
// two tests exercise the real return-to / QR-prefill behaviour end to end.
vi.mock("../pages/Library", () => ({
  default: () => <div>library-page</div>,
}));
vi.mock("../pages/AddSong", () => ({
  default: () => <div>add-page</div>,
}));
vi.mock("../pages/Settings", () => ({
  default: () => <div>settings-page</div>,
}));
vi.mock("../pages/Stage", () => ({
  default: () => <div>stage-page</div>,
}));
vi.mock("../pages/PerformanceControlsPage", () => ({
  default: () => <div>controls-page</div>,
}));
vi.mock("../pages/AdminPanel", () => ({
  default: () => <div>admin-page</div>,
}));
vi.mock("../pages/AdminThreeTrackComparePage", () => ({
  default: () => <div>admin-compare-page</div>,
}));

const ANON = {
  auth: { isAuthenticated: false, user: null },
  session: {
    sessionId: null,
    isStageDevice: false,
    isSessionOwner: false,
    isRecovering: false,
    displayName: null,
  },
};

describe("Entry - return to and QR prefill", () => {
  it("carries the originally requested route through sign-in", async () => {
    renderRoute(<AppRoutes />, "/settings", ANON);

    // Redirected to the entry screen, which opens on sign-in and says why.
    expect(
      await screen.findByRole("heading", { name: "Sign in" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Sign in to open settings.")).toBeInTheDocument();

    // Sign in (bypassing the form - authStore.login talks to a real API).
    updateStore(useAuthStore, {
      isAuthenticated: true,
      user: { id: "1", isAdmin: false, isHost: true, displayName: "Host" },
    });

    expect(await screen.findByText("settings-page")).toBeInTheDocument();
  });

  it("prefills the code from a scanned QR link", () => {
    renderRoute(<AppRoutes />, "/join/WXYZ", ANON);

    expect(screen.getByText("You're joining")).toBeInTheDocument();
    expect(screen.getByText("WXYZ")).toBeInTheDocument();
  });

  // Auto-join from a QR link once fired on the first letter typed, joining
  // guests as "S" and labelling their songs with it.
  it("waits for Join before joining with a name being typed", async () => {
    const joinSession = vi.fn().mockResolvedValue(undefined);
    renderRoute(<AppRoutes />, "/join/WXYZ", {
      ...ANON,
      session: { ...ANON.session, joinSession },
    });

    const user = userEvent.setup();
    await user.type(screen.getByLabelText("What should we call you?"), "Sam");
    expect(joinSession).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Join" }));
    expect(joinSession).toHaveBeenCalledOnce();
    expect(joinSession).toHaveBeenCalledWith("WXYZ", "performer", "Sam");
  });

  it("auto-joins a scanned QR link with the name this browser remembers", async () => {
    const joinSession = vi.fn().mockResolvedValue(undefined);
    renderRoute(<AppRoutes />, "/join/WXYZ", {
      ...ANON,
      session: { ...ANON.session, joinSession },
    });
    // renderRoute clears localStorage, so remember the name and re-mount.
    localStorage.setItem("karaokeDisplayName", "Sam");
    cleanup();
    render(<AppRoutes />, { initialEntries: ["/join/WXYZ"], withRouter: true });

    await waitFor(() =>
      expect(joinSession).toHaveBeenCalledWith("WXYZ", "performer", "Sam"),
    );
  });
});
