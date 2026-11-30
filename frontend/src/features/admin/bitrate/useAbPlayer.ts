import { useCallback, useEffect, useRef, useState } from "react";

import {
  fetchBitrateSample,
  type BitrateStem,
  type BitrateVersion,
} from "@/hooks/api/useBitrateCompare";
import { createLogger } from "@/lib/logger";

const logger = createLogger("admin:bitrate-ab-player");

export const VERSIONS: BitrateVersion[] = ["128", "320", "lossless"];

/** How fast a switch fades: short enough to sound instant, long enough not
 * to click. */
const SWITCH_TIME_CONSTANT_S = 0.003;
/** Sources are scheduled this far ahead so all three start on the same sample. */
const START_AHEAD_S = 0.03;
/** A loop shorter than this isn't one. */
const MIN_LOOP_S = 0.5;

export interface Loop {
  start: number;
  end: number;
}

type Status = "loading" | "ready" | "error";

let sharedContext: AudioContext | null = null;
function audioContext(): AudioContext {
  sharedContext ??= new AudioContext();
  return sharedContext;
}

/**
 * Plays the three versions of one stem together, sample-locked, with only
 * one of them audible. Switching moves a gain, so it's instant and keeps the
 * place: what changes is the encode, never the moment.
 */
export function useAbPlayer(songId: string, stem: BitrateStem) {
  const [status, setStatus] = useState<Status>("loading");
  const [error, setError] = useState<string | null>(null);
  const [duration, setDuration] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [active, setActive] = useState<BitrateVersion>("128");
  const [loop, setLoopState] = useState<Loop | null>(null);
  const [volume, setVolumeState] = useState(1);

  const buffers = useRef<Partial<Record<BitrateVersion, AudioBuffer>>>({});
  const gains = useRef<Partial<Record<BitrateVersion, GainNode>>>({});
  const master = useRef<GainNode | null>(null);
  const sources = useRef<AudioBufferSourceNode[]>([]);
  // Where playback (re)started: the context time and the song time then.
  const started = useRef<{ at: number; offset: number } | null>(null);
  const pausedAt = useRef(0);
  const activeRef = useRef(active);
  const loopRef = useRef(loop);
  const durationRef = useRef(0);

  const stopSources = useCallback(() => {
    for (const source of sources.current) {
      source.onended = null;
      try {
        source.stop();
      } catch {
        // Never started.
      }
      source.disconnect();
    }
    sources.current = [];
  }, []);

  /** The song time now, following the loop round. */
  const getTime = useCallback((): number => {
    const start = started.current;
    if (!start) return pausedAt.current;
    const elapsed = Math.max(0, audioContext().currentTime - start.at);
    let time = start.offset + elapsed;
    const current = loopRef.current;
    if (current && time >= current.end) {
      const length = current.end - current.start;
      time = current.start + ((time - current.start) % length);
    }
    return Math.min(time, durationRef.current);
  }, []);

  const startAt = useCallback(
    (offset: number) => {
      const ctx = audioContext();
      stopSources();
      const current = loopRef.current;
      // A loop only bites from inside it; start there.
      let from = Math.min(Math.max(offset, 0), durationRef.current);
      if (current && (from < current.start || from >= current.end)) {
        from = current.start;
      }
      const at = ctx.currentTime + START_AHEAD_S;
      const next: AudioBufferSourceNode[] = [];
      for (const version of VERSIONS) {
        const buffer = buffers.current[version];
        const gain = gains.current[version];
        if (!buffer || !gain) continue;
        const source = ctx.createBufferSource();
        source.buffer = buffer;
        if (current) {
          source.loop = true;
          source.loopStart = current.start;
          source.loopEnd = current.end;
        }
        source.connect(gain);
        source.start(at, from);
        next.push(source);
      }
      next[0].onended = () => {
        // Only a source that ran to the end: stopping one clears this first.
        started.current = null;
        pausedAt.current = 0;
        setPlaying(false);
      };
      sources.current = next;
      started.current = { at, offset: from };
      setPlaying(true);
    },
    [stopSources],
  );

  const pause = useCallback(() => {
    pausedAt.current = getTime();
    started.current = null;
    stopSources();
    setPlaying(false);
  }, [getTime, stopSources]);

  const play = useCallback(async () => {
    if (status !== "ready") return;
    await audioContext().resume();
    startAt(pausedAt.current);
  }, [startAt, status]);

  const toggle = useCallback(() => {
    if (started.current) pause();
    else void play();
  }, [pause, play]);

  const seek = useCallback(
    (time: number) => {
      const to = Math.min(Math.max(time, 0), durationRef.current);
      if (started.current) startAt(to);
      else pausedAt.current = to;
    },
    [startAt],
  );

  const select = useCallback((version: BitrateVersion) => {
    activeRef.current = version;
    setActive(version);
    const now = audioContext().currentTime;
    for (const v of VERSIONS) {
      gains.current[v]?.gain.setTargetAtTime(
        v === version ? 1 : 0,
        now,
        SWITCH_TIME_CONSTANT_S,
      );
    }
  }, []);

  const setLoop = useCallback(
    (next: Loop | null) => {
      const valid = next && next.end - next.start >= MIN_LOOP_S ? next : null;
      const time = getTime();
      loopRef.current = valid;
      setLoopState(valid);
      if (started.current) startAt(time);
    },
    [getTime, startAt],
  );

  const setVolume = useCallback((value: number) => {
    setVolumeState(value);
    master.current?.gain.setTargetAtTime(
      value,
      audioContext().currentTime,
      SWITCH_TIME_CONSTANT_S,
    );
  }, []);

  // Load and decode the three versions of this stem; drop them on the way out.
  useEffect(() => {
    const ctx = audioContext();
    const controller = new AbortController();
    setStatus("loading");
    setError(null);
    setPlaying(false);
    started.current = null;
    pausedAt.current = 0;
    loopRef.current = null;
    setLoopState(null);

    const out = ctx.createGain();
    out.gain.value = volume;
    out.connect(ctx.destination);
    master.current = out;
    const nodes: Partial<Record<BitrateVersion, GainNode>> = {};
    for (const version of VERSIONS) {
      const gain = ctx.createGain();
      gain.gain.value = version === activeRef.current ? 1 : 0;
      gain.connect(out);
      nodes[version] = gain;
    }
    gains.current = nodes;

    void (async () => {
      try {
        const decoded = await Promise.all(
          VERSIONS.map(async (version) => {
            const bytes = await fetchBitrateSample(
              songId,
              stem,
              version,
              controller.signal,
            );
            return [version, await ctx.decodeAudioData(bytes)] as const;
          }),
        );
        if (controller.signal.aborted) return;
        buffers.current = Object.fromEntries(decoded);
        const length = Math.min(
          ...decoded.map(([, buffer]) => buffer.duration),
        );
        durationRef.current = length;
        setDuration(length);
        setStatus("ready");
      } catch (err) {
        if (controller.signal.aborted) return;
        logger.error("Couldn't load the samples", err);
        setError(err instanceof Error ? err.message : String(err));
        setStatus("error");
      }
    })();

    return () => {
      controller.abort();
      stopSources();
      started.current = null;
      buffers.current = {};
      out.disconnect();
      for (const gain of Object.values(nodes)) gain?.disconnect();
    };
    // volume is read once for the new chain; setVolume keeps it current after.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [songId, stem, stopSources]);

  return {
    status,
    error,
    duration,
    playing,
    active,
    loop,
    volume,
    getTime,
    play,
    pause,
    toggle,
    seek,
    select,
    setLoop,
    setVolume,
  };
}

export type AbPlayer = ReturnType<typeof useAbPlayer>;
