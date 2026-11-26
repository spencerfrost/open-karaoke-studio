/**
 * StageKeysCard - which keys drive the TV in stage mode, remappable.
 *
 * Saved per device, like the audio outputs: it describes the keyboard or
 * numpad plugged into this computer. Binding is "press the key you want";
 * while the card waits for that press the stage acts on no key.
 *
 * Every action keeps at least one key, and "Reset to defaults" is always a
 * click away, so a bad mapping can't strand anyone.
 */

import React, { useEffect, useState } from "react";
import { X } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  LOCKED_KEY,
  STAGE_ACTIONS,
  STAGE_ACTION_LABELS,
  actionForKey,
  isBindableKey,
  keyLabel,
  stageKeyTable,
  type StageAction,
} from "./stageKeys";
import { useStageKeysStore } from "./useStageKeysStore";

const HINTS: Partial<Record<StageAction, string>> = {
  playPause: "During a song",
  fixLine: "Hosts, during a song",
};

/** What a row shows after a key press it couldn't simply take. */
type Notice =
  | { kind: "move"; code: string; from: StageAction }
  | { kind: "lastKey"; code: string; from: StageAction }
  | { kind: "unbindable"; code: string };

const StageKeysCard: React.FC = () => {
  const overrides = useStageKeysStore((s) => s.overrides);
  const addKey = useStageKeysStore((s) => s.addKey);
  const removeKey = useStageKeysStore((s) => s.removeKey);
  const reset = useStageKeysStore((s) => s.reset);
  const setCapturing = useStageKeysStore((s) => s.setCapturing);
  const table = stageKeyTable(overrides);

  const [capturing, setCapturingFor] = useState<StageAction | null>(null);
  const [notice, setNotice] = useState<{
    action: StageAction;
    notice: Notice;
  } | null>(null);

  useEffect(() => {
    setCapturing(capturing !== null);
  }, [capturing, setCapturing]);
  useEffect(() => () => setCapturing(false), [setCapturing]);

  // Captured ahead of everything else on the page, so the press binds a key
  // and does nothing else.
  useEffect(() => {
    if (!capturing) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopPropagation();
      if (e.repeat) return;
      setCapturingFor(null);
      // Escape cancels: it is always Back, so it can't be bound anyway.
      if (e.code === LOCKED_KEY) return;
      if (!isBindableKey(e.code)) {
        setNotice({
          action: capturing,
          notice: { kind: "unbindable", code: e.code || e.key },
        });
        return;
      }
      const current = stageKeyTable(useStageKeysStore.getState().overrides);
      const owner = actionForKey(current, e.code);
      // A key another action has is moved only once the host says so.
      if (owner && owner !== capturing) {
        setNotice({
          action: capturing,
          notice: {
            kind: current[owner].length === 1 ? "lastKey" : "move",
            code: e.code,
            from: owner,
          },
        });
        return;
      }
      addKey(capturing, e.code);
      setNotice(null);
    };
    window.addEventListener("keydown", handleKeyDown, { capture: true });
    return () =>
      window.removeEventListener("keydown", handleKeyDown, { capture: true });
  }, [capturing, addKey]);

  const startCapture = (action: StageAction) => {
    setNotice(null);
    setCapturingFor(action);
  };

  return (
    <Card className="mb-4">
      <CardHeader>
        <CardTitle className="text-xl">Stage keys</CardTitle>
        <p className="text-sm text-muted-foreground">
          The keys that drive the TV in stage mode, saved on this device. To use
          a numpad, choose Add key and press the numpad key. Escape is always
          Back.
        </p>
      </CardHeader>
      <CardContent className="flex flex-col gap-1">
        {STAGE_ACTIONS.map((action) => {
          const keys = table[action];
          const rowNotice = notice?.action === action ? notice.notice : null;
          return (
            <div
              key={action}
              className="flex flex-col gap-2 border-b border-border py-3 last:border-b-0"
            >
              <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                <div className="w-32 shrink-0">
                  <p className="text-sm font-medium">
                    {STAGE_ACTION_LABELS[action]}
                  </p>
                  {HINTS[action] && (
                    <p className="text-xs text-muted-foreground">
                      {HINTS[action]}
                    </p>
                  )}
                </div>
                <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
                  {keys.map((code) => {
                    const removable = code !== LOCKED_KEY && keys.length > 1;
                    return (
                      <Badge
                        key={code}
                        variant="secondary"
                        className="h-7 gap-1 text-sm"
                      >
                        {keyLabel(code)}
                        {removable && (
                          <button
                            type="button"
                            className="-mr-1 rounded p-0.5 hover:bg-surface-hover"
                            aria-label={`Remove ${keyLabel(code)} from ${STAGE_ACTION_LABELS[action]}`}
                            onClick={() => removeKey(action, code)}
                          >
                            <X className="size-3.5" />
                          </button>
                        )}
                      </Badge>
                    );
                  })}
                </div>
                {capturing === action ? (
                  <div className="flex items-center gap-2">
                    <span
                      className="text-sm font-medium text-primary"
                      aria-live="polite"
                    >
                      Press a key…
                    </span>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => setCapturingFor(null)}
                    >
                      Cancel
                    </Button>
                  </div>
                ) : (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => startCapture(action)}
                  >
                    Add key
                  </Button>
                )}
              </div>
              {rowNotice && (
                <RowNotice
                  action={action}
                  notice={rowNotice}
                  onMove={() => {
                    if (rowNotice.kind === "move") {
                      addKey(action, rowNotice.code);
                    }
                    setNotice(null);
                  }}
                  onDismiss={() => setNotice(null)}
                />
              )}
            </div>
          );
        })}
        <div className="pt-3">
          <Button variant="outline" onClick={reset}>
            Reset to defaults
          </Button>
        </div>
      </CardContent>
    </Card>
  );
};

const RowNotice: React.FC<{
  action: StageAction;
  notice: Notice;
  onMove: () => void;
  onDismiss: () => void;
}> = ({ action, notice, onMove, onDismiss }) => {
  const key = keyLabel(notice.code);
  if (notice.kind === "unbindable") {
    return (
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span>{key} can't be used for stage keys.</span>
        <Button variant="ghost" size="sm" onClick={onDismiss}>
          OK
        </Button>
      </div>
    );
  }
  const from = STAGE_ACTION_LABELS[notice.from];
  if (notice.kind === "lastKey") {
    return (
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span>
          {key} is the only key for {from}. Give {from} another key first.
        </span>
        <Button variant="ghost" size="sm" onClick={onDismiss}>
          OK
        </Button>
      </div>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <span>
        {key} is already {from}. Move it to {STAGE_ACTION_LABELS[action]}?
      </span>
      <Button size="sm" onClick={onMove}>
        Move
      </Button>
      <Button variant="ghost" size="sm" onClick={onDismiss}>
        Cancel
      </Button>
    </div>
  );
};

export default StageKeysCard;
