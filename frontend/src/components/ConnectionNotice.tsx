import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import LoadingSpinner from "@/components/ui/LoadingSpinner";
import { useConnectionStore } from "@/stores/connectionStore";

/**
 * Wait this long before showing the notice, so a reconnect that takes a moment
 * (a request retried once, a socket back within a second) shows nothing.
 */
const SHOW_AFTER_MS = 1500;

/**
 * "Reconnecting…" while the server can't be reached: a request is being
 * retried, or the session socket dropped and is coming back. A deploy
 * restarting the API is the usual cause, and it's over in seconds.
 */
export function ConnectionNotice() {
  const unreachable = useConnectionStore(
    (state) => state.retryingRequests > 0 || state.sessionSocketDown,
  );
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    if (!unreachable) {
      setVisible(false);
      return;
    }
    const timer = setTimeout(() => setVisible(true), SHOW_AFTER_MS);
    return () => clearTimeout(timer);
  }, [unreachable]);

  if (!visible) return null;

  return (
    <div
      role="status"
      className="pointer-events-none fixed inset-x-0 top-3 z-[100] flex justify-center"
    >
      <Badge
        variant="secondary"
        className="gap-2 px-3 py-1.5 text-sm shadow-lg"
      >
        <LoadingSpinner size={14} />
        Reconnecting…
      </Badge>
    </div>
  );
}
