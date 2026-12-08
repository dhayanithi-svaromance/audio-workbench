import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, getSpectrogramTile, getWaveform, ServiceUnreachableError } from "./api";
import { ensureReady, isTerminal, progressText, type Job, type JobState } from "./jobs";

afterEach(() => vi.unstubAllGlobals());

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function job(state: JobState, progress: number | null = null, extra: Partial<Job> = {}): Job {
  return {
    id: "j1",
    kind: "decode",
    file_id: "f1",
    params: {},
    state,
    progress,
    message: "",
    error: null,
    cancel_requested: false,
    created_at: 0,
    started_at: null,
    finished_at: null,
    revision: 0,
    ...extra,
  };
}

/** Answer each request with the next prepared response; fail loudly if more are made. */
function script(...responses: (Response | Error)[]) {
  const calls: { url: string; method: string; body: unknown }[] = [];
  const queue = [...responses];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, method: init?.method ?? "GET", body: init?.body ? JSON.parse(init.body as string) : undefined });
      const next = queue.shift();
      if (next === undefined) throw new Error(`unexpected request to ${url}`);
      if (next instanceof Error) throw next;
      return next;
    }),
  );
  return calls;
}

describe("ensureReady", () => {
  it("returns at once when the product already exists, without polling", async () => {
    const calls = script(json(200, { ready: true, job: null }));
    const seen: (Job | null)[] = [];
    const outcome = await ensureReady("f1", "decode", {}, { onJob: (j) => seen.push(j) });
    expect(outcome).toEqual({ status: "ready" });
    expect(calls).toEqual([{ url: "/api/files/f1/jobs", method: "POST", body: { kind: "decode", params: {} } }]);
    expect(seen).toEqual([null]);
  });

  it("sends the parameters it was given and follows the job to success", async () => {
    const calls = script(
      json(202, { ready: false, job: job("queued") }),
      json(200, job("running", 0.25)),
      json(200, job("running", 0.75)),
      json(200, job("succeeded", 1)),
    );
    const seen: (number | null)[] = [];
    const outcome = await ensureReady(
      "f1",
      "spectrogram",
      { n_fft: 2048, channel: "max" },
      { intervalMs: 0, onJob: (j) => seen.push(j?.progress ?? null) },
    );
    expect(outcome).toEqual({ status: "ready" });
    expect(calls[0]?.body).toEqual({ kind: "spectrogram", params: { n_fft: 2048, channel: "max" } });
    expect(calls.slice(1).map((c) => c.url)).toEqual(["/api/jobs/j1", "/api/jobs/j1", "/api/jobs/j1"]);
    expect(seen).toEqual([null, 0.25, 0.75, 1]);
  });

  it("reports a failed job with the service's code and message", async () => {
    script(
      json(202, { ready: false, job: job("running") }),
      json(200, job("failed", null, { error: { code: "decode_failed", message: "FFmpeg could not decode the stream." } })),
    );
    const outcome = await ensureReady("f1", "decode", {}, { intervalMs: 0 });
    expect(outcome).toEqual({ status: "failed", code: "decode_failed", message: "FFmpeg could not decode the stream." });
  });

  it("reports a cancelled job as cancelled, not as a failure", async () => {
    script(json(202, { ready: false, job: job("running") }), json(200, job("cancelled")));
    expect(await ensureReady("f1", "decode", {}, { intervalMs: 0 })).toEqual({ status: "cancelled" });
  });

  it("turns a refusal to start (4xx) into a failed outcome with its code", async () => {
    script(json(422, { detail: "Playback of more than 8 channels is not available.", code: "proxy_unsupported" }));
    const outcome = await ensureReady("f1", "proxy", {}, { intervalMs: 0 });
    expect(outcome).toEqual({
      status: "failed",
      code: "proxy_unsupported",
      message: "Playback of more than 8 channels is not available.",
    });
  });

  it("asks again when the service has forgotten the job, and gives up after a few rounds", async () => {
    const forgotten = () => [json(202, { ready: false, job: job("running") }), json(404, { detail: "No such job" })];
    const calls = script(...forgotten(), json(200, { ready: true, job: null }));
    expect(await ensureReady("f1", "decode", {}, { intervalMs: 0 })).toEqual({ status: "ready" });
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(2);

    script(...forgotten(), ...forgotten(), ...forgotten(), ...forgotten());
    const outcome = await ensureReady("f1", "decode", {}, { intervalMs: 0 });
    expect(outcome).toMatchObject({ status: "failed", code: "job_lost" });
  });

  it("rejects when the service cannot be reached, so the caller can say so", async () => {
    script(new TypeError("Failed to fetch"));
    await expect(ensureReady("f1", "decode", {}, { intervalMs: 0 })).rejects.toBeInstanceOf(ServiceUnreachableError);
  });

  it("rejects on a server error instead of calling it a failed job", async () => {
    script(json(500, { detail: "Internal Server Error" }));
    const error = await ensureReady("f1", "decode", {}, { intervalMs: 0 }).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(500);
  });

  it("stops polling as soon as it is aborted", async () => {
    const controller = new AbortController();
    const calls = script(json(202, { ready: false, job: job("running") }));
    const pending = ensureReady("f1", "decode", {}, { intervalMs: 10_000, signal: controller.signal });
    await new Promise((resolve) => setTimeout(resolve, 0));
    controller.abort();
    const error = await pending.catch((e: unknown) => e);
    expect((error as DOMException).name).toBe("AbortError");
    expect(calls).toHaveLength(1);
  });

  it("does not start anything when it is already aborted", async () => {
    const controller = new AbortController();
    controller.abort();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.signal?.aborted) throw new DOMException("Aborted", "AbortError");
        return json(200, { ready: true, job: null });
      }),
    );
    const error = await ensureReady("f1", "decode", {}, { signal: controller.signal }).catch((e: unknown) => e);
    expect((error as DOMException).name).toBe("AbortError");
  });
});

describe("a request abandoned before its answer", () => {
  it("hands over the job the service started, so it can be cancelled", async () => {
    const controller = new AbortController();
    let answer: (r: Response) => void = () => undefined;
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((resolve) => (answer = resolve))));
    const abandoned: string[] = [];
    const pending = ensureReady("f1", "spectrogram", { n_fft: 512 }, { signal: controller.signal, onAbandoned: (j) => abandoned.push(j.id) });
    await new Promise((resolve) => setTimeout(resolve, 0));
    controller.abort(); // the user picked another window size
    answer(json(202, { ready: false, job: job("queued") }));
    const error = await pending.catch((e: unknown) => e);
    expect((error as DOMException).name).toBe("AbortError");
    expect(abandoned).toEqual(["j1"]);
  });

  it("hands over nothing when no job was needed", async () => {
    const controller = new AbortController();
    let answer: (r: Response) => void = () => undefined;
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((resolve) => (answer = resolve))));
    const abandoned: string[] = [];
    const pending = ensureReady("f1", "spectrogram", {}, { signal: controller.signal, onAbandoned: (j) => abandoned.push(j.id) });
    await new Promise((resolve) => setTimeout(resolve, 0));
    controller.abort();
    answer(json(200, { ready: true, job: null }));
    await pending.catch(() => undefined);
    expect(abandoned).toEqual([]);
  });
});

describe("job helpers", () => {
  it("knows which states are final", () => {
    expect((["queued", "running", "succeeded", "failed", "cancelled"] as JobState[]).map(isTerminal)).toEqual([
      false,
      false,
      true,
      true,
      true,
    ]);
  });

  it("shows a percentage only when the service reported a real fraction", () => {
    expect(progressText(null)).toBe("");
    expect(progressText(job("running", null))).toBe("");
    expect(progressText(job("running", 0))).toBe("0 %");
    expect(progressText(job("running", 0.999))).toBe("99 %"); // never "100 %" before it is done
    expect(progressText(job("succeeded", 1))).toBe("100 %");
  });
});

describe("derived data requests", () => {
  it("carries the service's code and job on a 409, so the UI can follow the job", async () => {
    script(json(409, { detail: "The audio is still being decoded.", code: "decode_pending", job: { id: "j9", state: "running" } }));
    const error = (await getWaveform("f1", { buckets: 100 }).catch((e: unknown) => e)) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(409);
    expect(error.code).toBe("decode_pending");
    expect(error.job).toEqual({ id: "j9", state: "running" });
    expect(error.message).toBe("The audio is still being decoded.");
  });

  const tileMeta = {
    n_fft: 2048, hop: 512, channel: "max", sample_rate_hz: 48000, decoded_frames: 96000, first_sample: 0,
    samples_per_column: 512, frames_per_column: 1, columns: 3, rows: 2, scale: "log", fmin_hz: 20, fmax_hz: 24000, level: 0,
  };
  const tile = (bytes: number[], header: string | null) =>
    new Response(new Uint8Array(bytes), {
      status: 200,
      headers: header === null ? {} : { "X-AWB-Tile": header, "Content-Type": "application/octet-stream" },
    });
  const query = {
    start_sample: 0, end_sample: 1536, max_columns: 3, rows: 2, scale: "log" as const,
    fmin_hz: 20, fmax_hz: 24000, n_fft: 2048, channel: "max",
  };

  it("returns a tile's bytes with its description", async () => {
    const calls = script(tile([1, 2, 3, 4, 5, 6], JSON.stringify(tileMeta)));
    const { meta, data } = await getSpectrogramTile("f1", query);
    expect(meta.columns).toBe(3);
    expect(Array.from(data)).toEqual([1, 2, 3, 4, 5, 6]);
    expect(calls[0]?.url).toContain("/api/files/f1/spectrogram/tile?");
    expect(calls[0]?.url).toContain("n_fft=2048");
    expect(calls[0]?.url).toContain("end_sample=1536");
  });

  it("refuses a tile whose size does not match its description", async () => {
    script(tile([1, 2, 3, 4, 5], JSON.stringify(tileMeta)));
    await expect(getSpectrogramTile("f1", query)).rejects.toMatchObject({ code: "bad_tile" });
  });

  it("refuses a tile without a readable description", async () => {
    script(tile([1, 2, 3, 4, 5, 6], null));
    await expect(getSpectrogramTile("f1", query)).rejects.toMatchObject({ code: "bad_tile" });
    script(tile([1, 2, 3, 4, 5, 6], "{not json"));
    await expect(getSpectrogramTile("f1", query)).rejects.toMatchObject({ code: "bad_tile" });
  });

  it("passes on the service's refusal for a tile", async () => {
    script(json(409, { detail: "The spectrogram has not been computed.", code: "spectrogram_not_started" }));
    await expect(getSpectrogramTile("f1", query)).rejects.toMatchObject({ status: 409, code: "spectrogram_not_started" });
  });
});
