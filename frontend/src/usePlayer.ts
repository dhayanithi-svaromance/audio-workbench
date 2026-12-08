import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { playStart, selectionBoundary } from "./playback";
import type { Selection } from "./timeline";

/** "idle": there is nothing to play (no source given). */
export type PlayerStatus = "idle" | "loading" | "ready" | "error";

export type PlayheadListener = (time: number) => void;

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

/**
 * Playback through an HTMLAudioElement. `url` null means nothing is loaded (and
 * nothing is requested); the playhead position is kept and restored when a source
 * is given again.
 *
 * When a selection exists and playback crosses its end, playback stops there, or
 * jumps back to the selection start if `loop` is set (see playback.ts for the exact
 * rules). The end is checked on every animation frame, on the media element's
 * `timeupdate` events and by a timer set for the moment the end is due, so it still
 * works when the browser stops delivering animation frames (a background tab).
 *
 * Accuracy limit: the media element reports its position a few milliseconds late
 * and takes time to seek, so the end is overshot slightly and every loop pass has a
 * short gap. Selection playback is for auditioning, not for sample-accurate loops.
 */
export function usePlayer(url: string | null, selection: Selection | null, loop: boolean): Player {
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const [status, setStatus] = useState<PlayerStatus>(url ? "loading" : "idle");
  const [playing, setPlaying] = useState(false);

  const timeRef = useRef(0);
  /** Last position seen while playing (or the last seek target): the "before" of a boundary crossing. */
  const previousRef = useRef(0);
  const listeners = useRef(new Set<PlayheadListener>());
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const statusRef = useRef(status);
  statusRef.current = status;
  const lastUrl = useRef<string | null>(null);

  const selectionRef = useRef(selection);
  const loopRef = useRef(loop);
  selectionRef.current = selection;
  loopRef.current = loop;

  const notify = useCallback((time: number) => {
    timeRef.current = time;
    listeners.current.forEach((listener) => listener(time));
  }, []);

  const clearTimer = useCallback(() => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
  }, []);

  /** The single place where the selection end is enforced. Safe to call at any time. */
  const check = useCallback(() => {
    const audio = audioRef.current;
    if (!audio) return;
    clearTimer();
    const time = audio.currentTime;
    if (audio.paused) {
      notify(time);
      return;
    }
    const action = selectionBoundary(previousRef.current, time, selectionRef.current, loopRef.current);
    if (action.kind === "continue") {
      previousRef.current = time;
      notify(time);
      if (action.secondsToEnd !== null) {
        const rate = audio.playbackRate > 0 ? audio.playbackRate : 1;
        timer.current = setTimeout(check, Math.max(0, (action.secondsToEnd / rate) * 1000));
      }
      return;
    }
    if (action.kind === "stop") audio.pause();
    audio.currentTime = action.seekTo;
    previousRef.current = action.seekTo;
    notify(action.seekTo);
    if (action.kind === "loop") check();
  }, [clearTimer, notify]);

  useEffect(() => {
    if (!url) {
      setStatus("idle");
      setPlaying(false);
      return;
    }
    if (lastUrl.current !== null && lastUrl.current !== url) {
      previousRef.current = 0;
      notify(0);
    }
    lastUrl.current = url;

    const audio = new Audio();
    audio.preload = "auto";
    audioRef.current = audio;
    setStatus("loading");
    setPlaying(false);

    const onReady = () => setStatus("ready");
    const onError = () => setStatus("error");
    const onMetadata = () => {
      // A source loaded again (the file's view was hidden and is shown again): put the playhead back.
      if (timeRef.current > 0) audio.currentTime = timeRef.current;
    };
    const onPlay = () => {
      // previousRef is set by whoever asked for playback (toggle, or the loop restart);
      // by the time this event arrives the position may already have run on.
      setPlaying(true);
      check();
    };
    const onPause = () => {
      // At the natural end `pause` fires just before `ended`, which decides whether to loop.
      if (audio.ended) return;
      clearTimer();
      setPlaying(false);
      notify(audio.currentTime);
    };
    const onEnded = () => {
      clearTimer();
      // The end of the file is also the end of any selection that reaches it.
      const action = selectionBoundary(previousRef.current, Infinity, selectionRef.current, loopRef.current);
      if (action.kind === "loop") {
        // Resume only once the seek has landed: play() on an element that has just
        // ended can otherwise start, and end again, at the old position.
        const resume = () => {
          audio.play().catch(() => setPlaying(false));
        };
        audio.addEventListener("seeked", resume, { once: true });
        audio.currentTime = action.seekTo;
        previousRef.current = action.seekTo;
        notify(action.seekTo);
        return;
      }
      setPlaying(false);
      notify(audio.currentTime);
    };
    const onSeeked = () => {
      if (audio.paused) notify(audio.currentTime);
    };
    audio.addEventListener("canplay", onReady);
    audio.addEventListener("error", onError);
    audio.addEventListener("loadedmetadata", onMetadata);
    audio.addEventListener("play", onPlay);
    audio.addEventListener("pause", onPause);
    audio.addEventListener("ended", onEnded);
    audio.addEventListener("seeked", onSeeked);
    audio.addEventListener("timeupdate", check);
    audio.src = url;

    return () => {
      clearTimer();
      audio.pause();
      audio.removeEventListener("canplay", onReady);
      audio.removeEventListener("error", onError);
      audio.removeEventListener("loadedmetadata", onMetadata);
      audio.removeEventListener("play", onPlay);
      audio.removeEventListener("pause", onPause);
      audio.removeEventListener("ended", onEnded);
      audio.removeEventListener("seeked", onSeeked);
      audio.removeEventListener("timeupdate", check);
      audio.removeAttribute("src");
      audio.load();
      audioRef.current = null;
    };
  }, [url, check, clearTimer, notify]);

  // Smooth playhead while frames are delivered; `timeupdate` and the timer cover the rest.
  useEffect(() => {
    if (!playing) return;
    let frame = 0;
    const tick = () => {
      check();
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing, check]);

  // A changed selection or loop setting moves the moment the end is due.
  useEffect(() => {
    if (playing) check();
  }, [selection, loop, playing, check]);

  const getTime = useCallback(() => timeRef.current, []);

  const subscribe = useCallback((listener: PlayheadListener) => {
    listeners.current.add(listener);
    return () => {
      listeners.current.delete(listener);
    };
  }, []);

  const seek = useCallback(
    (time: number) => {
      const audio = audioRef.current;
      if (audio) audio.currentTime = time;
      // A seek is the user's choice of position: it is the new "before" for the selection end.
      previousRef.current = time;
      notify(time);
      if (audio && !audio.paused) check();
    },
    [check, notify],
  );

  const toggle = useCallback(() => {
    const audio = audioRef.current;
    // Same readiness rule for the button and the keyboard: nothing happens until the audio can play.
    if (!audio || statusRef.current !== "ready") return;
    if (!audio.paused) {
      audio.pause();
      return;
    }
    const start = playStart(audio.ended ? 0 : audio.currentTime, selectionRef.current);
    if (start !== audio.currentTime) audio.currentTime = start;
    previousRef.current = start;
    audio.play().catch((err: unknown) => {
      // AbortError only means a pause arrived before playback began; it is not a playback failure.
      if (err instanceof DOMException && err.name === "NotSupportedError") setStatus("error");
    });
  }, []);

  return useMemo(
    () => ({ status, playing, getTime, subscribe, toggle, seek }),
    [status, playing, getTime, subscribe, toggle, seek],
  );
}
