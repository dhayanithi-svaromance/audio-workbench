/**
 * Background jobs on the local service (decode, playback proxy, spectrogram).
 *
 * "Ensure" is idempotent: it answers that the product already exists, or returns the job
 * that is making it. Asking again after a failure or a cancel starts a new job; that is
 * how Retry works. Progress is null until the service knows a real fraction.
 */

import { ApiError, parse, request } from "./api";

export type JobKind = "decode" | "proxy" | "spectrogram";
export type JobState = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export interface Job {
  id: string;
  kind: JobKind;
  file_id: string;
  params: Record<string, unknown>;
  state: JobState;
  progress: number | null;
  message: string;
  error: { code: string; message: string } | null;
  cancel_requested: boolean;
  created_at: number;
  started_at: number | null;
  finished_at: number | null;
  revision: number;
}

export interface EnsureResponse {
  ready: boolean;
  job: Job | null;
}

export type Outcome =
  | { status: "ready" }
  | { status: "failed"; code: string; message: string }
  | { status: "cancelled" };

export const POLL_INTERVAL_MS = 250;

export function isTerminal(state: JobState): boolean {
  return state === "succeeded" || state === "failed" || state === "cancelled";
}

export async function ensureJob(
  fileId: string,
  kind: JobKind,
  params: Record<string, unknown> = {},
  signal?: AbortSignal,
): Promise<EnsureResponse> {
  const response = await request(`/api/files/${fileId}/jobs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind, params }),
    signal,
  });
  return parse<EnsureResponse>(response);
}

export async function getJob(jobId: string, signal?: AbortSignal): Promise<Job> {
  return parse<Job>(await request(`/api/jobs/${jobId}`, { signal }));
}

export async function cancelJob(jobId: string): Promise<Job> {
  return parse<Job>(await request(`/api/jobs/${jobId}/cancel`, { method: "POST" }));
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(signal?.reason ?? new DOMException("Aborted", "AbortError"));
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * Make sure a product exists and wait until it does. Resolves with the outcome; rejects only
 * when aborted or when the service cannot be reached. `onJob` receives every job update
 * (null when no job was needed).
 */
export async function ensureReady(
  fileId: string,
  kind: JobKind,
  params: Record<string, unknown>,
  options: {
    signal?: AbortSignal;
    onJob?: (job: Job | null) => void;
    /** A job the service started for a request that was aborted before its answer arrived. */
    onAbandoned?: (job: Job) => void;
    intervalMs?: number;
  } = {},
): Promise<Outcome> {
  const { signal, onJob, onAbandoned, intervalMs = POLL_INTERVAL_MS } = options;
  const aborted = () => signal?.reason ?? new DOMException("Aborted", "AbortError");
  let restarts = 0;
  for (;;) {
    if (signal?.aborted) throw aborted();
    let first: EnsureResponse;
    try {
      // Not aborted with the caller: once sent, the request may already have started a job, and
      // only its answer says which one, so that a job nobody waits for can be cancelled.
      first = await ensureJob(fileId, kind, params);
    } catch (err) {
      if (signal?.aborted) throw aborted();
      if (err instanceof ApiError && err.status !== 0 && err.status < 500) {
        return { status: "failed", code: err.code ?? "request_failed", message: err.message };
      }
      throw err;
    }
    if (signal?.aborted) {
      if (first.job && !isTerminal(first.job.state)) onAbandoned?.(first.job);
      throw aborted();
    }
    if (first.ready || !first.job) {
      onJob?.(first.job);
      return { status: "ready" };
    }
    let job = first.job;
    onJob?.(job);
    let lost = false;
    while (!isTerminal(job.state)) {
      await sleep(intervalMs, signal);
      try {
        job = await getJob(job.id, signal);
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) {
          lost = true; // dropped from the service's history: ask again
          break;
        }
        throw err;
      }
      onJob?.(job);
    }
    if (lost) {
      if (++restarts > 3) return { status: "failed", code: "job_lost", message: "The service lost track of this job." };
      continue;
    }
    if (job.state === "succeeded") return { status: "ready" };
    if (job.state === "cancelled") return { status: "cancelled" };
    return {
      status: "failed",
      code: job.error?.code ?? "job_failed",
      message: job.error?.message ?? "The job failed.",
    };
  }
}

/** Short progress text: "42 %" or nothing when the fraction is unknown. */
export function progressText(job: Job | null): string {
  if (!job || job.progress === null) return "";
  return `${Math.floor(job.progress * 100)} %`;
}
