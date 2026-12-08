import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Health, OpenedFile } from "./api";
import { FOLDER_MESSAGE } from "./droppedFiles";
import {
  browserPage,
  createSession,
  HEALTH_INTERVAL_MS,
  HEALTH_RETRY_MS,
  HEALTH_TIMEOUT_MS,
  type SessionApi,
  type SessionPage,
} from "./session";

const HEALTH: Health = {
  status: "ok",
  version: "0.1.0",
  schema_version: "1.0",
  tools: { ffmpeg: "7.1" },
  max_upload_bytes: 1,
  processing: "local",
};

const opened = (id: string): OpenedFile =>
  ({ file_id: id, display_name: `${id}.wav`, technical: {}, playback: { kind: "original", url: `/api/files/${id}/playback`, note: "" } }) as unknown as OpenedFile;

class Unreachable extends Error {}
class NotHeld extends Error {}
class Failed extends Error {}

/** A stand-in for the local service: holds files, and can be stopped, frozen or made to fail. */
function fakeService(initial: string[] = []) {
  const held = new Map(initial.map((id) => [id, opened(id)]));
  const unreachable = new Set<() => void>();
  const notHeld = new Set<() => void>();
  const calls: string[] = [];
  const service = {
    held,
    calls,
    /** "up", "down" (connection refused) or "frozen" (accepts, never answers). */
    mode: "up" as "up" | "down" | "frozen",
    listFails: 0,
    getFails: new Set<string>(),
    closeFails: false,
    /** While set, DELETE requests wait here before they are carried out. */
    holdClose: null as Promise<void> | null,
    count: (prefix: string) => calls.filter((call) => call.startsWith(prefix)).length,
    reportUnreachable: () => unreachable.forEach((listener) => listener()),
    reportNotHeld: () => notHeld.forEach((listener) => listener()),
  };
  const reach = () => {
    if (service.mode !== "up") {
      service.reportUnreachable();
      throw new Unreachable();
    }
  };
  const api: SessionApi = {
    getHealth: (signal) => {
      calls.push("health");
      if (service.mode === "down") return Promise.reject(new Unreachable());
      if (service.mode === "frozen") {
        return new Promise((_resolve, reject) => signal?.addEventListener("abort", () => reject(new Error("aborted"))));
      }
      return Promise.resolve({ ...HEALTH, tools: { ...HEALTH.tools } });
    },
    listFiles: async () => {
      calls.push("list");
      reach();
      if (service.listFails > 0) {
        service.listFails--;
        throw new Failed("500 Internal Server Error");
      }
      return [...held.values()].map((f) => ({ file_id: f.file_id, display_name: f.display_name, sha256: null }));
    },
    getFile: async (id) => {
      calls.push(`get ${id}`);
      reach();
      if (service.getFails.has(id)) throw new Failed("500");
      const file = held.get(id);
      if (!file) {
        service.reportNotHeld();
        throw new NotHeld();
      }
      return file;
    },
    openFile: async (file) => {
      calls.push(`open ${file.name}`);
      reach();
      if (file.name.startsWith("bad")) throw new Failed("Not an audio file");
      const id = file.name.replace(/\.wav$/, "");
      held.set(id, opened(id));
      return opened(id);
    },
    closeFile: async (id) => {
      calls.push(`close ${id}`);
      reach();
      if (service.holdClose) await service.holdClose;
      if (service.closeFails) throw new Failed("500");
      held.delete(id);
    },
    onServiceUnreachable: (listener) => {
      unreachable.add(listener);
      return () => void unreachable.delete(listener);
    },
    onFileNotHeld: (listener) => {
      notHeld.add(listener);
      return () => void notHeld.delete(listener);
    },
    isUnreachable: (error) => error instanceof Unreachable,
    isNotHeld: (error) => error instanceof NotHeld,
  };
  return { service, api };
}

function fakePage() {
  const listeners = new Set<() => void>();
  const page: SessionPage = {
    onShown: (listener) => {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
  };
  return { page, show: () => listeners.forEach((listener) => listener()), listeners };
}

function begin(initial: string[] = []) {
  const { service, api } = fakeService(initial);
  const { page, show, listeners } = fakePage();
  const session = createSession(api, page);
  let changes = 0;
  session.subscribe(() => changes++);
  const names = () => session.getState().list.files.map((f) => f.display_name);
  return { service, session, show, pageListeners: listeners, names, changes: () => changes };
}

const settle = () => vi.advanceTimersByTimeAsync(0);
const file = (name: string) => new File(["x"], name);

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("files the service already holds (a reloaded page, a second tab)", () => {
  it("lists them at start, so they can be viewed and closed", async () => {
    const t = begin(["a", "b"]);
    expect(t.session.getState().listState).toBe("unknown");
    const stop = t.session.start();
    await settle();
    expect(t.session.getState().service.status).toBe("ok");
    expect(t.session.getState().listState).toBe("known");
    expect(t.names()).toEqual(["a.wav", "b.wav"]);
    expect(t.session.getState().list.activeId).toBe("a");

    t.session.closeFile("b");
    expect(t.names()).toEqual(["a.wav"]);
    await settle();
    expect(t.service.calls).toContain("close b");
    expect([...t.service.held.keys()]).toEqual(["a"]);
    stop();
  });

  it("knows there are none only once the service has said so", async () => {
    const t = begin();
    const stop = t.session.start();
    expect(t.session.getState().listState).toBe("unknown");
    await settle();
    expect(t.session.getState().listState).toBe("known");
    expect(t.names()).toEqual([]);
    stop();
  });

  it("skips a file that was closed while it was being adopted, and asks again for one it could not fetch", async () => {
    const t = begin(["a", "b"]);
    t.service.getFails.add("b");
    const stop = t.session.start();
    await settle();
    expect(t.names()).toEqual(["a.wav"]);
    t.service.getFails.clear();
    await vi.advanceTimersByTimeAsync(HEALTH_INTERVAL_MS);
    expect(t.names()).toEqual(["a.wav", "b.wav"]);
    stop();
  });
});

describe("service status", () => {
  it("keeps asking, and tells nobody while the answer stays the same", async () => {
    const t = begin(["a"]);
    const stop = t.session.start();
    await settle();
    const before = t.session.getState();
    const changes = t.changes();
    await vi.advanceTimersByTimeAsync(HEALTH_INTERVAL_MS * 4);
    expect(t.service.count("health")).toBe(5);
    // Nothing changed, so the page is not asked to draw anything.
    expect(t.session.getState()).toBe(before);
    expect(t.changes()).toBe(changes);
    // The list is not asked for again on a routine check.
    expect(t.service.count("list")).toBe(1);
    stop();
  });

  it("reports a stopped service, asks more often, and recovers by itself", async () => {
    const t = begin(["a"]);
    const stop = t.session.start();
    await settle();
    t.service.mode = "down";
    await vi.advanceTimersByTimeAsync(HEALTH_INTERVAL_MS);
    expect(t.session.getState().service.status).toBe("down");
    expect(t.names()).toEqual(["a.wav"]); // not known to be gone yet
    const asked = t.service.count("health");
    await vi.advanceTimersByTimeAsync(HEALTH_RETRY_MS * 2);
    expect(t.service.count("health")).toBe(asked + 2);

    // It comes back restarted, with an empty workspace.
    t.service.held.clear();
    t.service.mode = "up";
    await vi.advanceTimersByTimeAsync(HEALTH_RETRY_MS);
    expect(t.session.getState().service.status).toBe("ok");
    expect(t.names()).toEqual([]);
    expect(t.session.getState().list.lost).toEqual(["a.wav"]);
    t.session.acknowledgeLost();
    expect(t.session.getState().list.lost).toEqual([]);
    stop();
  });

  it("counts a service that accepts the connection and never answers as unreachable", async () => {
    const t = begin();
    const stop = t.session.start();
    await settle();
    t.service.mode = "frozen";
    await vi.advanceTimersByTimeAsync(HEALTH_INTERVAL_MS + HEALTH_TIMEOUT_MS - 1);
    expect(t.session.getState().service.status).toBe("ok");
    await vi.advanceTimersByTimeAsync(1);
    expect(t.session.getState().service.status).toBe("down");
    stop();
  });

  it("goes down at once when any request reports the service unreachable, then checks again", async () => {
    const t = begin();
    const stop = t.session.start();
    await settle();
    t.service.mode = "down";
    await t.session.openFiles([file("a.wav")]);
    expect(t.session.getState().service.status).toBe("down");
    expect(t.session.getState().pending[0]?.status).toBe("failed");
    t.service.mode = "up";
    await vi.advanceTimersByTimeAsync(HEALTH_RETRY_MS);
    expect(t.session.getState().service.status).toBe("ok");
    stop();
  });

  it("starts as 'checking' and stops asking when stopped", async () => {
    const t = begin();
    expect(t.session.getState().service.status).toBe("checking");
    const stop = t.session.start();
    await settle();
    stop();
    const asked = t.service.count("health");
    await vi.advanceTimersByTimeAsync(HEALTH_INTERVAL_MS * 3);
    expect(t.service.count("health")).toBe(asked);
    expect(vi.getTimerCount()).toBe(0);
    expect(t.pageListeners.size).toBe(0);
  });
});

describe("a listing that fails", () => {
  it("does not leave the page waiting: it says so, lets files be opened, and asks again", async () => {
    // The reported case: one failed GET /api/files at start left "Checking..." and no drop zone for good.
    const t = begin(["a"]);
    t.service.listFails = 1;
    const stop = t.session.start();
    await settle();
    expect(t.session.getState().service.status).toBe("ok");
    expect(t.session.getState().listState).toBe("failed");
    expect(t.names()).toEqual([]);

    await t.session.openFiles([file("b.wav")]);
    expect(t.names()).toEqual(["b.wav"]);

    await vi.advanceTimersByTimeAsync(HEALTH_INTERVAL_MS);
    expect(t.service.count("list")).toBe(2);
    expect(t.session.getState().listState).toBe("known");
    expect(t.names()).toEqual(["b.wav", "a.wav"]);
    stop();
  });

  it("keeps a list it already has when a later comparison fails, and tries again", async () => {
    const t = begin(["a"]);
    const stop = t.session.start();
    await settle();
    t.service.listFails = 1;
    t.show();
    await settle();
    expect(t.session.getState().listState).toBe("known");
    expect(t.names()).toEqual(["a.wav"]);
    await vi.advanceTimersByTimeAsync(HEALTH_INTERVAL_MS);
    expect(t.service.count("list")).toBe(3);
    stop();
  });
});

describe("a file closed somewhere else", () => {
  it("is dropped, with a notice, when the user comes back to the page", async () => {
    // The reported case: a second tab closed b; this tab went on listing it.
    const t = begin(["a", "b", "c"]);
    const stop = t.session.start();
    await settle();
    t.service.held.delete("b");
    t.show();
    await settle();
    expect(t.names()).toEqual(["a.wav", "c.wav"]);
    expect(t.session.getState().list.lost).toEqual(["b.wav"]);
    stop();
  });

  it("is dropped as soon as the service answers 404 for it", async () => {
    const t = begin(["a", "b"]);
    const stop = t.session.start();
    await settle();
    t.service.held.delete("b");
    t.service.reportNotHeld(); // what api.ts does when a file request answers 404
    await settle();
    expect(t.names()).toEqual(["a.wav"]);
    expect(t.session.getState().list.lost).toEqual(["b.wav"]);
    stop();
  });

  it("picks up a file opened somewhere else the same way", async () => {
    const t = begin(["a"]);
    const stop = t.session.start();
    await settle();
    t.service.held.set("z", opened("z"));
    t.show();
    await settle();
    expect(t.names()).toEqual(["a.wav", "z.wav"]);
    stop();
  });

  it("folds comparisons asked for while one is running into one more, and never loops", async () => {
    const t = begin(["a"]);
    const stop = t.session.start();
    await settle();
    const before = t.service.count("list");
    for (let i = 0; i < 10; i++) t.service.reportNotHeld();
    await settle();
    expect(t.service.count("list") - before).toBe(2);
    stop();
  });
});

describe("closing", () => {
  it("does not list a file again while its close is still on the way to the service", async () => {
    const t = begin(["a", "b"]);
    const stop = t.session.start();
    await settle();
    let release: () => void = () => undefined;
    t.service.holdClose = new Promise((resolve) => (release = resolve));
    t.session.closeFile("b");
    t.show(); // a comparison while the service still lists b
    await settle();
    expect(t.names()).toEqual(["a.wav"]);
    release();
    await settle();
    expect([...t.service.held.keys()]).toEqual(["a"]);
    expect(t.session.getState().list.lost).toEqual([]);
    stop();
  });

  it("shows a file again when the service could not delete it, instead of pretending it is gone", async () => {
    const t = begin(["a"]);
    const stop = t.session.start();
    await settle();
    t.service.closeFails = true;
    t.session.closeFile("a");
    expect(t.names()).toEqual([]);
    await settle();
    expect(t.names()).toEqual(["a.wav"]);
    stop();
  });

  it("handles a close that cannot reach the service: no unhandled rejection, status goes down", async () => {
    const t = begin(["a"]);
    const stop = t.session.start();
    await settle();
    t.service.mode = "down";
    t.session.closeFile("a");
    await settle();
    expect(t.session.getState().service.status).toBe("down");
    stop();
  });
});

describe("opening", () => {
  it("opens files one after another and carries on after one fails", async () => {
    const t = begin();
    const stop = t.session.start();
    await settle();
    const done = t.session.openFiles([file("a.wav"), file("bad.txt"), file("c.wav")]);
    expect(t.session.getState().pending.map((p) => [p.name, p.status])).toEqual([
      ["a.wav", "opening"],
      ["bad.txt", "opening"],
      ["c.wav", "opening"],
    ]);
    await done;
    expect(t.names()).toEqual(["a.wav", "c.wav"]);
    expect(t.session.getState().pending).toEqual([
      { key: expect.any(String) as string, name: "bad.txt", status: "failed", message: "Not an audio file" },
    ]);
    t.session.dismissPending(t.session.getState().pending[0]?.key ?? "");
    expect(t.session.getState().pending).toEqual([]);
    stop();
  });

  it("does not send a dropped folder: it is listed with the reason", async () => {
    const t = begin();
    const stop = t.session.start();
    await settle();
    await t.session.openFiles([file("a.wav")], ["Album folder"]);
    expect(t.service.calls.filter((call) => call.startsWith("open"))).toEqual(["open a.wav"]);
    expect(t.session.getState().pending).toEqual([
      { key: expect.any(String) as string, name: "Album folder", status: "failed", message: FOLDER_MESSAGE },
    ]);
    expect(t.session.getState().service.status).toBe("ok");
    stop();
  });

  it("keeps a file opened while a comparison was running", async () => {
    const t = begin(["a"]);
    const stop = t.session.start();
    await settle();
    t.show(); // comparison starts; its answer will not include the file opened next
    const done = t.session.openFiles([file("n.wav")]);
    await done;
    await settle();
    expect(t.names()).toEqual(["a.wav", "n.wav"]);
    expect(t.session.getState().list.lost).toEqual([]);
    stop();
  });

  it("shows another file when asked", async () => {
    const t = begin(["a", "b"]);
    const stop = t.session.start();
    await settle();
    t.session.activate("b");
    expect(t.session.getState().list.activeId).toBe("b");
    expect(t.session.getState().list.visited).toEqual(["a", "b"]);
    stop();
  });
});

describe("the browser page", () => {
  /** Minimal event target: enough for visibilitychange, focus and online. */
  function target() {
    const listeners = new Map<string, Set<() => void>>();
    return {
      addEventListener: (type: string, listener: () => void) => {
        if (!listeners.has(type)) listeners.set(type, new Set());
        listeners.get(type)?.add(listener);
      },
      removeEventListener: (type: string, listener: () => void) => void listeners.get(type)?.delete(listener),
      fire: (type: string) => listeners.get(type)?.forEach((listener) => listener()),
      count: () => [...listeners.values()].reduce((sum, set) => sum + set.size, 0),
    };
  }

  it("counts as shown when it becomes visible, gains focus or comes back online, but only while visible", () => {
    const doc = Object.assign(target(), { visibilityState: "visible" });
    const win = target();
    const shown = vi.fn();
    const stop = browserPage(doc, win).onShown(shown);
    doc.fire("visibilitychange");
    win.fire("focus");
    win.fire("online");
    expect(shown).toHaveBeenCalledTimes(3);
    doc.visibilityState = "hidden";
    doc.fire("visibilitychange");
    win.fire("focus");
    expect(shown).toHaveBeenCalledTimes(3);
    stop();
    expect(doc.count() + win.count()).toBe(0);
  });
});
