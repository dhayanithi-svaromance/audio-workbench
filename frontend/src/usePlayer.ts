import { useEffect, useLayoutEffect, useMemo, useState, useSyncExternalStore } from "react";
import { createPlayerEngine, type PlayerEnv, type PlayerStatus, type PlayheadListener } from "./playerEngine";
import type { Selection } from "./timeline";

export type { PlayerStatus, PlayheadListener };

export interface Player {
  status: PlayerStatus;
  playing: boolean;
  /** Current playhead position in seconds. Read it when needed; it is not React state. */
  getTime: () => number;
  /**
   * Be called whenever the playhead moves: every animation frame during playback,
   * and on seek, pause and end. Returns an unsubscribe function. Views draw the
   * playhead from this instead of re-rendering 60 times a second.
   */
  subscribe: (listener: PlayheadListener) => () => void;
  toggle: () => void;
  seek: (time: number) => void;
}

/** The browser's media element, animation frames and timers. Only touched once audio is loaded. */
const browserEnv: PlayerEnv = {
  createMedia: () => new Audio(),
  requestFrame: (callback) => requestAnimationFrame(callback),
  cancelFrame: (handle) => cancelAnimationFrame(handle),
  setTimer: (callback, milliseconds) => setTimeout(callback, milliseconds),
  clearTimer: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
};

/**
 * Playback through an HTMLAudioElement. `url` null means nothing is loaded (and
 * nothing is requested); the playhead position is kept and restored when a source
 * is given again. What the player does, including how a selection end and a loop
 * are enforced and how accurate that is, is in playerEngine.ts; this hook only
 * binds that engine to React.
 */
export function usePlayer(url: string | null, selection: Selection | null, loop: boolean): Player {
  const [engine] = useState(() => createPlayerEngine(browserEnv));
  const snapshot = useSyncExternalStore(engine.subscribeState, engine.getSnapshot, engine.getSnapshot);

  // Before the first effect has run the engine has not been given its source yet.
  useLayoutEffect(() => engine.setSelection(selection, loop), [engine, selection, loop]);
  useEffect(() => {
    engine.load(url);
    return engine.release;
  }, [engine, url]);

  const status: PlayerStatus = url && snapshot.status === "idle" ? "loading" : snapshot.status;
  const playing = snapshot.playing;
  return useMemo(
    () => ({ status, playing, getTime: engine.getTime, subscribe: engine.subscribe, toggle: engine.toggle, seek: engine.seek }),
    [status, playing, engine],
  );
}
