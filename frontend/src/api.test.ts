import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  closeFile,
  FILE_NOT_SENT_MESSAGE,
  getFile,
  getHealth,
  getWaveform,
  listFiles,
  onFileNotHeld,
  onServiceUnreachable,
  openFile,
  REQUEST_NOT_COMPLETED_MESSAGE,
  ServiceUnreachableError,
} from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const HEALTH = { status: "ok", version: "0.1.0", schema_version: "1.0", tools: {}, max_upload_bytes: 1, processing: "local" };

/** A fetch whose health check answers (or not) while every other request is rejected by the browser. */
function failingFetch(health: "answers" | "rejects" | "hangs" | "500") {
  return vi.fn((input: string, init?: RequestInit) => {
    if (input !== "/api/health") return Promise.reject(new TypeError("Failed to fetch"));
    if (health === "answers") return Promise.resolve(respond(200, HEALTH));
    if (health === "500") return Promise.resolve(respond(500, { detail: "boom" }));
    if (health === "rejects") return Promise.reject(new TypeError("Failed to fetch"));
    return new Promise<Response>((_resolve, reject) => {
      init?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
    });
  });
}

const respond = (status: number, body: unknown) =>
  new Response(body === null ? null : JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("unreachable service", () => {
  it("reports a failed connection in plain words and tells listeners", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const heard = vi.fn();
    const stop = onServiceUnreachable(heard);
    const error = await getHealth().catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ServiceUnreachableError);
    expect((error as Error).message).toBe("The local Audio Workbench service is not reachable. Check that it is still running.");
    expect((error as Error).message).not.toContain("fetch");
    expect(heard).toHaveBeenCalledTimes(1);
    stop();
    await getHealth().catch(() => undefined);
    expect(heard).toHaveBeenCalledTimes(1);
  });

  it("does not report a request the caller aborted as an unreachable service", async () => {
    const controller = new AbortController();
    controller.abort();
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new DOMException("Aborted", "AbortError")));
    const heard = vi.fn();
    const stop = onServiceUnreachable(heard);
    const error = await getHealth(controller.signal).catch((e: unknown) => e);
    stop();
    expect(error).not.toBeInstanceOf(ServiceUnreachableError);
    expect(heard).not.toHaveBeenCalled();
  });
});

describe("closing a file", () => {
  it("rejects with a handled, readable error when the service is down (no unhandled rejection)", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    await expect(closeFile("abc")).rejects.toBeInstanceOf(ServiceUnreachableError);
  });
  it("treats a file the service no longer holds as closed", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(respond(404, { detail: "File not open in this session" })));
    await expect(closeFile("abc")).resolves.toBeUndefined();
  });
  it("reports any other failure, so the copy is not assumed deleted", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(respond(500, { detail: "boom" })));
    const error = await closeFile("abc").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(500);
  });
  it("succeeds on 204", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 204 })));
    await expect(closeFile("abc")).resolves.toBeUndefined();
  });
});

describe("files held by the service", () => {
  it("lists them from GET /api/files", async () => {
    const fetchMock = vi.fn().mockResolvedValue(respond(200, [{ file_id: "a", display_name: "a.wav", sha256: null }]));
    vi.stubGlobal("fetch", fetchMock);
    expect(await listFiles()).toEqual([{ file_id: "a", display_name: "a.wav", sha256: null }]);
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/files");
  });
});

describe("a request the browser could not make while the service is running", () => {
  // The reported cases: a folder dropped on the page, and a file changed on disk before
  // its upload began. Chromium rejects the fetch; the service was answering all along.
  it("does not call the service unreachable when a file cannot be sent, and says what to check", async () => {
    const fetchMock = failingFetch("answers");
    vi.stubGlobal("fetch", fetchMock);
    const heard = vi.fn();
    const stop = onServiceUnreachable(heard);
    const error = await openFile(new File(["x"], "Album folder")).catch((e: unknown) => e);
    stop();
    expect(error).toBeInstanceOf(ApiError);
    expect(error).not.toBeInstanceOf(ServiceUnreachableError);
    expect((error as Error).message).toBe(FILE_NOT_SENT_MESSAGE);
    expect((error as Error).message).toContain("folder");
    expect((error as Error).message).not.toContain("not reachable");
    expect((error as Error).message).not.toContain("fetch");
    expect(heard).not.toHaveBeenCalled();
    // The upload, then one health check to find out whether the service is there.
    expect(fetchMock.mock.calls.map((call) => call[0])).toEqual(["/api/files?name=Album%20folder", "/api/health"]);
  });

  it("says a request without a file did not complete, again without blaming the service", async () => {
    vi.stubGlobal("fetch", failingFetch("answers"));
    const heard = vi.fn();
    const stop = onServiceUnreachable(heard);
    const error = await listFiles().catch((e: unknown) => e);
    stop();
    expect(error).not.toBeInstanceOf(ServiceUnreachableError);
    expect((error as Error).message).toBe(REQUEST_NOT_COMPLETED_MESSAGE);
    expect(heard).not.toHaveBeenCalled();
  });

  it("reports the service as unreachable only when the health check fails too", async () => {
    for (const health of ["rejects", "500"] as const) {
      vi.stubGlobal("fetch", failingFetch(health));
      const heard = vi.fn();
      const stop = onServiceUnreachable(heard);
      const error = await openFile(new File(["x"], "a.wav")).catch((e: unknown) => e);
      stop();
      expect(error).toBeInstanceOf(ServiceUnreachableError);
      expect(heard).toHaveBeenCalledTimes(1);
    }
  });

  it("gives up on a health check that never answers and reports the service as unreachable", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", failingFetch("hangs"));
    const heard = vi.fn();
    const stop = onServiceUnreachable(heard);
    const outcome = openFile(new File(["x"], "a.wav")).catch((e: unknown) => e);
    await vi.advanceTimersByTimeAsync(2_900);
    expect(heard).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(200);
    expect(await outcome).toBeInstanceOf(ServiceUnreachableError);
    expect(heard).toHaveBeenCalledTimes(1);
    stop();
  });

  it("does not check health again when the failed request was the health check itself", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetchMock);
    await expect(getHealth()).rejects.toBeInstanceOf(ServiceUnreachableError);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe("a file the service no longer holds", () => {
  it("tells listeners when a file request answers 404, so the list can be compared with the service", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(respond(404, { detail: "File not open in this session" }))));
    const heard = vi.fn();
    const stop = onFileNotHeld(heard);
    await expect(getWaveform("gone", { buckets: 100 })).rejects.toMatchObject({ status: 404 });
    expect(heard).toHaveBeenCalledTimes(1);
    await expect(getFile("gone")).rejects.toMatchObject({ status: 404 });
    expect(heard).toHaveBeenCalledTimes(2);
    stop();
    await expect(getFile("gone")).rejects.toMatchObject({ status: 404 });
    expect(heard).toHaveBeenCalledTimes(2);
  });

  it("says nothing for other answers", async () => {
    const heard = vi.fn();
    const stop = onFileNotHeld(heard);
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(respond(500, { detail: "boom" }))));
    await expect(getFile("a")).rejects.toMatchObject({ status: 500 });
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(respond(200, []))));
    await listFiles();
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(respond(404, { detail: "Not Found" }))));
    await expect(getHealth()).rejects.toMatchObject({ status: 404 });
    stop();
    expect(heard).not.toHaveBeenCalled();
  });
});
