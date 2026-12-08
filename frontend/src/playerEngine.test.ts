import { describe, expect, it } from "vitest";
import { createPlayerEngine, isPlaybackFailure, type MediaLike, type PlayerEnv } from "./playerEngine";

/** A stand-in for HTMLAudioElement: the test moves its clock and fires its events. */
class FakeMedia implements MediaLike {
  currentTime = 0;
  paused = true;
  ended = false;
  playbackRate = 1;
  preload = "";
  src = "";
  playCalls = 0;
  loadCalls = 0;
  /** What the next play() does. */
  playOutcome: "starts" | Error = "starts";
  private listeners = new Map<string, Set<() => void>>();

  play(): Promise<void> {
    this.playCalls++;
    if (this.playOutcome !== "starts") return Promise.reject(this.playOutcome);
    this.paused = false;
    this.ended = false;
    return Promise.resolve();
  }
  pause(): void {
    this.paused = true;
  }
  load(): void {
    this.loadCalls++;
  }
  removeAttribute(name: string): void {
    if (name === "src") this.src = "";
  }
  addEventListener(type: string, listener: () => void, options?: { once?: boolean }): void {
    const wrapped = options?.once
      ? () => {
          this.listeners.get(type)?.delete(wrapped);
          listener();
        }
      : listener;
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type)?.add(wrapped);
  }
  removeEventListener(type: string, listener: () => void): void {
    this.listeners.get(type)?.delete(listener);
  }
  fire(type: string): void {
    [...(this.listeners.get(type) ?? [])].forEach((listener) => listener());
  }
  listenerCount(): number {
    return [...this.listeners.values()].reduce((sum, set) => sum + set.size, 0);
  }
}

/** Animation frames and timers that only run when the test says so. */
function setup(options: { frames?: boolean } = {}) {
  const medias: FakeMedia[] = [];
  const frames = new Map<number, () => void>();
  const timers = new Map<number, { callback: () => void; ms: number }>();
  let handle = 0;
  const env: PlayerEnv = {
    createMedia: () => {
      const media = new FakeMedia();
      medias.push(media);
      return media;
    },
    requestFrame: (callback) => {
      handle++;
      // A background tab: frames are asked for and never delivered.
      if (options.frames !== false) frames.set(handle, callback);
      return handle;
    },
    cancelFrame: (id) => void frames.delete(id),
    setTimer: (callback, ms) => {
      handle++;
      timers.set(handle, { callback, ms });
      return handle;
    },
    clearTimer: (id) => void timers.delete(id as number),
  };
  const engine = createPlayerEngine(env);
  const heard: number[] = [];
  engine.subscribe((time) => heard.push(time));
  return {
    engine,
    medias,
    heard,
    frames,
    timers,
    media: () => medias.at(-1) as FakeMedia,
    runFrame: () => {
      const pending = [...frames.entries()];
      frames.clear();
      pending.forEach(([, callback]) => callback());
    },
    runTimers: () => {
      const pending = [...timers.entries()];
      timers.clear();
      pending.forEach(([, timer]) => timer.callback());
    },
  };
}

/** A loaded, ready player that has been asked to play, with the browser's `play` event delivered. */
function playing(options: { frames?: boolean } = {}) {
  const s = setup(options);
  s.engine.load("/api/files/a/playback");
  s.media().fire("canplay");
  return s;
}
const start = async (s: ReturnType<typeof setup>) => {
  s.engine.toggle();
  await Promise.resolve();
  s.media().fire("play");
};

describe("loading audio", () => {
  it("requests nothing without a source (a file with no decoded samples, or a hidden view)", () => {
    const s = setup();
    s.engine.load(null);
    expect(s.medias).toHaveLength(0);
    expect(s.engine.getSnapshot()).toEqual({ status: "idle", playing: false });
    s.engine.toggle();
    expect(s.medias).toHaveLength(0);
  });

  it("loads a source once and reports loading, then ready", () => {
    const s = setup();
    s.engine.load("/api/files/a/playback");
    expect(s.medias).toHaveLength(1);
    expect(s.media().src).toBe("/api/files/a/playback");
    expect(s.engine.getSnapshot().status).toBe("loading");
    s.media().fire("canplay");
    expect(s.engine.getSnapshot().status).toBe("ready");
    s.media().fire("error");
    expect(s.engine.getSnapshot().status).toBe("error");
  });

  it("lets go of the element completely: no listeners, no source, no pending work", async () => {
    const s = playing();
    await start(s);
    const media = s.media();
    s.engine.release();
    expect(media.paused).toBe(true);
    expect(media.src).toBe("");
    expect(media.loadCalls).toBe(1);
    expect(media.listenerCount()).toBe(0);
    expect(s.frames.size).toBe(0);
    expect(s.timers.size).toBe(0);
  });

  it("keeps the playhead for the same source and starts a different source from zero", () => {
    const s = playing();
    s.engine.seek(7.5);
    s.engine.load(null);
    expect(s.engine.getTime()).toBe(7.5);
    s.engine.load("/api/files/a/playback");
    s.media().fire("loadedmetadata");
    expect(s.media().currentTime).toBe(7.5);
    s.engine.load("/api/files/b/playback");
    expect(s.engine.getTime()).toBe(0);
    s.media().fire("loadedmetadata");
    expect(s.media().currentTime).toBe(0);
  });
});

describe("play and pause", () => {
  it("ignores play until the audio is ready, for the button and the keyboard alike", () => {
    // The reported case: Space pressed twice while the audio was still loading
    // produced a false "could not play this audio" warning.
    const s = setup();
    s.engine.load("/api/files/a/playback");
    s.engine.toggle();
    s.engine.toggle();
    expect(s.media().playCalls).toBe(0);
    expect(s.engine.getSnapshot().status).toBe("loading");
    s.media().fire("canplay");
    s.engine.toggle();
    expect(s.media().playCalls).toBe(1);
  });

  it("treats only an unsupported source as a playback failure", async () => {
    expect(isPlaybackFailure(new DOMException("no", "NotSupportedError"))).toBe(true);
    expect(isPlaybackFailure(new DOMException("interrupted by pause", "AbortError"))).toBe(false);
    expect(isPlaybackFailure(new DOMException("gesture needed", "NotAllowedError"))).toBe(false);
    expect(isPlaybackFailure(new Error("other"))).toBe(false);
    expect(isPlaybackFailure(null)).toBe(false);

    for (const [name, status] of [
      ["AbortError", "ready"],
      ["NotAllowedError", "ready"],
      ["NotSupportedError", "error"],
    ] as const) {
      const s = playing();
      s.media().playOutcome = new DOMException("x", name);
      s.engine.toggle();
      await Promise.resolve();
      await Promise.resolve();
      expect(s.engine.getSnapshot().status).toBe(status);
    }
  });

  it("reports playing from the element's own events and pauses on a second toggle", async () => {
    const s = playing();
    const states: boolean[] = [];
    s.engine.subscribeState(() => states.push(s.engine.getSnapshot().playing));
    await start(s);
    expect(s.engine.getSnapshot().playing).toBe(true);
    s.engine.toggle();
    expect(s.media().paused).toBe(true);
    s.media().fire("pause");
    expect(s.engine.getSnapshot().playing).toBe(false);
    expect(states).toEqual([true, false]);
  });

  it("asks for animation frames only while playing", async () => {
    const s = playing();
    expect(s.frames.size).toBe(0);
    await start(s);
    expect(s.frames.size).toBe(1);
    s.media().currentTime = 0.5;
    s.runFrame();
    expect(s.heard.at(-1)).toBe(0.5);
    expect(s.frames.size).toBe(1);
    s.media().pause();
    s.media().fire("pause");
    expect(s.frames.size).toBe(0);
  });
});

describe("telling views where the playhead is", () => {
  it("reports the final position on pause, so the clock is not left a frame behind", async () => {
    const s = playing();
    await start(s);
    s.media().currentTime = 3.21;
    s.media().pause();
    s.media().fire("pause");
    expect(s.heard.at(-1)).toBe(3.21);
    expect(s.engine.getTime()).toBe(3.21);
  });

  it("reports the position at the natural end and after a seek while paused", async () => {
    const s = playing();
    await start(s);
    s.media().currentTime = 20;
    s.media().ended = true;
    s.media().paused = true;
    s.media().fire("pause"); // fires just before `ended`; must not be taken as a user pause
    expect(s.engine.getSnapshot().playing).toBe(true);
    s.media().fire("ended");
    expect(s.engine.getSnapshot().playing).toBe(false);
    expect(s.heard.at(-1)).toBe(20);

    s.media().currentTime = 4;
    s.media().fire("seeked");
    expect(s.heard.at(-1)).toBe(4);
    s.engine.seek(6);
    expect(s.media().currentTime).toBe(6);
    expect(s.heard.at(-1)).toBe(6);
  });

  it("stops telling a listener that unsubscribed", () => {
    const s = playing();
    const heard: number[] = [];
    const stop = s.engine.subscribe((time) => heard.push(time));
    s.engine.seek(1);
    stop();
    s.engine.seek(2);
    expect(heard).toEqual([1]);
  });
});

describe("selection end without animation frames (a background tab)", () => {
  const selection = { start: 1, end: 2 };

  it("stops at the selection end on a timeupdate event", async () => {
    const s = playing({ frames: false });
    s.engine.setSelection(selection, false);
    await start(s);
    expect(s.media().currentTime).toBe(1); // play starts at the selection start
    s.media().currentTime = 1.6;
    s.media().fire("timeupdate");
    expect(s.media().paused).toBe(false);
    s.media().currentTime = 2.2; // a quarter of a second between events
    s.media().fire("timeupdate");
    expect(s.media().paused).toBe(true);
    expect(s.media().currentTime).toBe(2);
    expect(s.heard.at(-1)).toBe(2);
  });

  it("loops on a timeupdate event", async () => {
    const s = playing({ frames: false });
    s.engine.setSelection(selection, true);
    await start(s);
    s.media().currentTime = 2.2;
    s.media().fire("timeupdate");
    expect(s.media().paused).toBe(false);
    expect(s.media().currentTime).toBe(1);
    expect(s.heard.at(-1)).toBe(1);
  });

  it("sets a timer for the moment the end is due, and stops when it fires with no other event", async () => {
    const s = playing({ frames: false });
    s.engine.setSelection(selection, false);
    await start(s);
    expect([...s.timers.values()].map((timer) => timer.ms)).toEqual([1000]);
    s.media().currentTime = 2.01;
    s.runTimers();
    expect(s.media().paused).toBe(true);
    expect(s.media().currentTime).toBe(2);
    expect(s.timers.size).toBe(0);
  });

  it("allows for the playback rate and re-arms the timer when it fires early", async () => {
    const s = playing({ frames: false });
    s.media().playbackRate = 2;
    s.engine.setSelection(selection, false);
    await start(s);
    expect([...s.timers.values()].map((timer) => timer.ms)).toEqual([500]);
    s.media().currentTime = 1.9; // the timer fired before the element got there
    s.runTimers();
    expect(s.media().paused).toBe(false);
    expect([...s.timers.values()][0]?.ms).toBeCloseTo(50, 6);
  });

  it("moves the timer when the selection changes during playback", async () => {
    const s = playing({ frames: false });
    s.engine.setSelection(selection, false);
    await start(s);
    s.engine.setSelection({ start: 1, end: 1.5 }, false);
    expect([...s.timers.values()].map((timer) => timer.ms)).toEqual([500]);
    s.engine.setSelection(null, false);
    expect(s.timers.size).toBe(0);
  });
});

describe("selection rules during playback", () => {
  it("does not stop or move playback when a selection is made behind the playhead", async () => {
    const s = playing();
    await start(s);
    s.media().currentTime = 5;
    s.runFrame();
    s.engine.setSelection({ start: 1, end: 2 }, false);
    s.runFrame();
    expect(s.media().paused).toBe(false);
    expect(s.media().currentTime).toBe(5);
  });

  it("honours a seek to a point after the selection", async () => {
    const s = playing();
    s.engine.setSelection({ start: 1, end: 2 }, false);
    await start(s);
    s.engine.seek(6);
    s.media().currentTime = 6.1;
    s.runFrame();
    expect(s.media().paused).toBe(false);
  });

  it("loops a selection that reaches the end of the file, resuming once the seek has landed", async () => {
    const s = playing();
    s.engine.setSelection({ start: 15, end: 20 }, true);
    await start(s);
    s.media().currentTime = 20;
    s.media().ended = true;
    s.media().paused = true;
    s.media().fire("pause");
    s.media().fire("ended");
    expect(s.media().currentTime).toBe(15);
    expect(s.media().playCalls).toBe(1);
    expect(s.engine.getSnapshot().playing).toBe(true);
    s.media().fire("seeked");
    expect(s.media().playCalls).toBe(2);
  });
});
