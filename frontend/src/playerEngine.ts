/**
 * Playback through a media element, without React. Everything the player decides
 * lives here, written against the small part of HTMLMediaElement it uses, so the
 * behaviour can be tested with a stand-in element and stand-in clocks. usePlayer.ts
 * is only the binding to React.
 *
 * When a selection exists and playback crosses its end, playback stops there, or
 * jumps back to the selection start if looping is on (see playback.ts for the exact
 * rules). The end is checked on every animation frame, on the media element's
 * `timeupdate` events and by a timer set for the moment the end is due, so it still
 * works when the browser stops delivering animation frames (a background tab).
 *
 * Accuracy limit: the media element reports its position a few milliseconds late
 * and takes time to seek, so the end is overshot slightly and every loop pass has a
 * short gap. Selection playback is for auditioning, not for sample-accurate loops.
 */
import { playStart, selectionBoundary } from "./playback";
import type { Selection } from "./timeline";

/** "idle": there is nothing to play (no source given). */
export type PlayerStatus = "idle" | "loading" | "ready" | "error";

export type PlayheadListener = (time: number) => void;

/** The part of HTMLMediaElement the player uses. */
export interface MediaLike {
  currentTime: number;
  readonly paused: boolean;
  readonly ended: boolean;
  readonly playbackRate: number;
  preload: string;
  src: string;
  play: () => Promise<void>;
  pause: () => void;
  load: () => void;
  removeAttribute: (name: string) => void;
  addEventListener: (type: string, listener: () => void, options?: { once?: boolean }) => void;
  removeEventListener: (type: string, listener: () => void) => void;
}

/** What the player needs from its surroundings. */
export interface PlayerEnv {
  createMedia: () => MediaLike;
  requestFrame: (callback: () => void) => number;
  cancelFrame: (handle: number) => void;
  setTimer: (callback: () => void, milliseconds: number) => unknown;
  clearTimer: (handle: unknown) => void;
}

export interface PlayerSnapshot {
  status: PlayerStatus;
  playing: boolean;
}

export interface PlayerEngine {
  /** Status and playing flag; the same object until one of them changes. */
  getSnapshot: () => PlayerSnapshot;
  /** Be called when the snapshot changes. Returns an unsubscribe function. */
  subscribeState: (listener: () => void) => () => void;
  /**
   * Use this source, or none (null): nothing is requested without one. The
   * playhead position is kept and restored when the same source is given again.
   */
  load: (url: string | null) => void;
  /** Let go of the media element without changing what is reported (the view is going away). */
  release: () => void;
  setSelection: (selection: Selection | null, loop: boolean) => void;
  /** Current playhead position in seconds. */
  getTime: () => number;
  /**
   * Be called whenever the playhead moves: every animation frame during playback,
   * and on seek, pause and end. Returns an unsubscribe function.
   */
  subscribe: (listener: PlayheadListener) => () => void;
  toggle: () => void;
  seek: (time: number) => void;
}

/**
 * Whether a rejected play() means the audio cannot be played. An AbortError only
 * means a pause arrived before playback began, and NotAllowedError that the browser
 * wants a user gesture first; neither says anything about the audio.
 */
export function isPlaybackFailure(error: unknown): boolean {
  return typeof error === "object" && error !== null && (error as { name?: unknown }).name === "NotSupportedError";
}

export function createPlayerEngine(env: PlayerEnv): PlayerEngine {
  let audio: MediaLike | null = null;
  let detach: (() => void) | null = null;
  let snapshot: PlayerSnapshot = { status: "idle", playing: false };
  const stateListeners = new Set<() => void>();
  const listeners = new Set<PlayheadListener>();
  let time = 0;
  /** Last position seen while playing (or the last seek target): the "before" of a boundary crossing. */
  let previous = 0;
  let timer: unknown = null;
  let frame: number | null = null;
  let lastUrl: string | null = null;
  let selection: Selection | null = null;
  let loop = false;

  const setState = (change: Partial<PlayerSnapshot>) => {
    const next = { ...snapshot, ...change };
    if (next.status === snapshot.status && next.playing === snapshot.playing) return;
    const wasPlaying = snapshot.playing;
    snapshot = next;
    if (next.playing !== wasPlaying) {
      if (next.playing) startFrames();
      else stopFrames();
    }
    stateListeners.forEach((listener) => listener());
  };

  const notify = (position: number) => {
    time = position;
    listeners.forEach((listener) => listener(position));
  };

  const clearTimer = () => {
    if (timer !== null) env.clearTimer(timer);
    timer = null;
  };

  /** The single place where the selection end is enforced. Safe to call at any time. */
  const check = () => {
    if (!audio) return;
    clearTimer();
    const position = audio.currentTime;
    if (audio.paused) {
      notify(position);
      return;
    }
    const action = selectionBoundary(previous, position, selection, loop);
    if (action.kind === "continue") {
      previous = position;
      notify(position);
      if (action.secondsToEnd !== null) {
        const rate = audio.playbackRate > 0 ? audio.playbackRate : 1;
        timer = env.setTimer(check, Math.max(0, (action.secondsToEnd / rate) * 1000));
      }
      return;
    }
    if (action.kind === "stop") audio.pause();
    audio.currentTime = action.seekTo;
    previous = action.seekTo;
    notify(action.seekTo);
    if (action.kind === "loop") check();
  };

  // Smooth playhead while frames are delivered; `timeupdate` and the timer cover the rest.
  function startFrames() {
    stopFrames();
    const tick = () => {
      check();
      frame = env.requestFrame(tick);
    };
    frame = env.requestFrame(tick);
  }
  function stopFrames() {
    if (frame !== null) env.cancelFrame(frame);
    frame = null;
  }

  const release = () => {
    clearTimer();
    stopFrames();
    detach?.();
    detach = null;
    audio = null;
  };

  const load = (url: string | null) => {
    release();
    if (!url) {
      setState({ status: "idle", playing: false });
      return;
    }
    if (lastUrl !== null && lastUrl !== url) {
      previous = 0;
      notify(0);
    }
    lastUrl = url;

    const media = env.createMedia();
    media.preload = "auto";
    audio = media;
    setState({ status: "loading", playing: false });

    const onReady = () => setState({ status: "ready" });
    const onError = () => setState({ status: "error" });
    const onMetadata = () => {
      // A source loaded again (the file's view was hidden and is shown again): put the playhead back.
      if (time > 0) media.currentTime = time;
    };
    const onPlay = () => {
      // `previous` is set by whoever asked for playback (toggle, or the loop restart);
      // by the time this event arrives the position may already have run on.
      setState({ playing: true });
      check();
    };
    const onPause = () => {
      // At the natural end `pause` fires just before `ended`, which decides whether to loop.
      if (media.ended) return;
      clearTimer();
      setState({ playing: false });
      notify(media.currentTime);
    };
    const onEnded = () => {
      clearTimer();
      // The end of the file is also the end of any selection that reaches it.
      const action = selectionBoundary(previous, Infinity, selection, loop);
      if (action.kind === "loop") {
        // Resume only once the seek has landed: play() on an element that has just
        // ended can otherwise start, and end again, at the old position.
        const resume = () => {
          media.play().catch(() => setState({ playing: false }));
        };
        media.addEventListener("seeked", resume, { once: true });
        media.currentTime = action.seekTo;
        previous = action.seekTo;
        notify(action.seekTo);
        return;
      }
      setState({ playing: false });
      notify(media.currentTime);
    };
    const onSeeked = () => {
      if (media.paused) notify(media.currentTime);
    };
    const events: [string, () => void][] = [
      ["canplay", onReady],
      ["error", onError],
      ["loadedmetadata", onMetadata],
      ["play", onPlay],
      ["pause", onPause],
      ["ended", onEnded],
      ["seeked", onSeeked],
      ["timeupdate", check],
    ];
    for (const [type, listener] of events) media.addEventListener(type, listener);
    media.src = url;

    detach = () => {
      media.pause();
      for (const [type, listener] of events) media.removeEventListener(type, listener);
      media.removeAttribute("src");
      media.load();
    };
  };

  const seek = (position: number) => {
    if (audio) audio.currentTime = position;
    // A seek is the user's choice of position: it is the new "before" for the selection end.
    previous = position;
    notify(position);
    if (audio && !audio.paused) check();
  };

  const toggle = () => {
    // Same readiness rule for the button and the keyboard: nothing happens until the audio can play.
    if (!audio || snapshot.status !== "ready") return;
    if (!audio.paused) {
      audio.pause();
      return;
    }
    const start = playStart(audio.ended ? 0 : audio.currentTime, selection);
    if (start !== audio.currentTime) audio.currentTime = start;
    previous = start;
    audio.play().catch((error: unknown) => {
      if (isPlaybackFailure(error)) setState({ status: "error" });
    });
  };

  return {
    getSnapshot: () => snapshot,
    subscribeState: (listener) => {
      stateListeners.add(listener);
      return () => {
        stateListeners.delete(listener);
      };
    },
    load,
    release,
    setSelection: (nextSelection, nextLoop) => {
      selection = nextSelection;
      loop = nextLoop;
      // A changed selection or loop setting moves the moment the end is due.
      if (snapshot.playing) check();
    },
    getTime: () => time,
    subscribe: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    toggle,
    seek,
  };
}
