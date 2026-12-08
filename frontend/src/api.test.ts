import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, closeFile, getHealth, listFiles, onServiceUnreachable, ServiceUnreachableError } from "./api";

afterEach(() => vi.unstubAllGlobals());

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
