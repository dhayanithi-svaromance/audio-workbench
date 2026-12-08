import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import { cancelJob, ensureReady, isTerminal, type Job, type JobKind } from "./jobs";

/** Progress of one derived product (decoded audio, playback proxy, spectrogram). */
export type Step =
  | { status: "idle" }
  | { status: "working"; job: Job | null }
  | { status: "ready" }
  | { status: "failed"; code: string; message: string }
  | { status: "cancelled" };

export interface Ensured {
  step: Step;
  /** True once the product for exactly the current parameters exists. */
  ready: boolean;
  /** Start again after a failure or a cancel. */
  retry: () => void;
  /** Ask the service to stop the running job. The step becomes "cancelled" when it has stopped. */
  cancel: () => void;
}

/**
 * Keep a derived product of a file in existence: asks the service to make it (the request
 * is idempotent), follows the job, and reports each state. Nothing is requested while
 * `enabled` is false. Leaving the page or changing the parameters stops the polling here;
 * the service cancels a file's jobs itself when the file is closed.
 */
export function useEnsured(fileId: string, kind: JobKind, params: Record<string, unknown>, enabled: boolean): Ensured {
  const key = JSON.stringify(params);
  // Wanted work is shown as under way from the first paint, before the request has gone out.
  const [state, setState] = useState<{ step: Step; key: string }>(() => ({
    step: enabled ? { status: "working", job: null } : { status: "idle" },
    key,
  }));
  const [attempt, setAttempt] = useState(0);
  const jobRef = useRef<Job | null>(null);
  const keyRef = useRef(key);
  keyRef.current = key;

  useEffect(() => {
    if (!enabled) {
      setState({ step: { status: "idle" }, key });
      return;
    }
    const controller = new AbortController();
    jobRef.current = null;
    setState({ step: { status: "working", job: null }, key });
    ensureReady(fileId, kind, JSON.parse(key) as Record<string, unknown>, {
      signal: controller.signal,
      // Parameters changed before the service answered: the job it started is not wanted any more.
      onAbandoned: (job) => {
        if (keyRef.current !== key) void cancelJob(job.id).catch(() => undefined);
      },
      onJob: (job) => {
        jobRef.current = job;
        if (job && !isTerminal(job.state) && !controller.signal.aborted) setState({ step: { status: "working", job }, key });
      },
    })
      .then((outcome) => {
        if (!controller.signal.aborted) setState({ step: outcome, key });
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        const code = err instanceof ApiError ? (err.code ?? (err.status === 0 ? "service_unreachable" : "request_failed")) : "request_failed";
        const message = err instanceof Error ? err.message : "The request failed.";
        setState({ step: { status: "failed", code, message }, key });
      });
    return () => controller.abort();
  }, [fileId, kind, key, enabled, attempt]);

  const retry = useCallback(() => setAttempt((a) => a + 1), []);
  const cancel = useCallback(() => {
    const job = jobRef.current;
    // A job that has already finished cannot be cancelled; the poll reports whatever happened.
    if (job && !isTerminal(job.state)) void cancelJob(job.id).catch(() => undefined);
  }, []);

  const current = state.key === key ? state.step : ({ status: enabled ? "working" : "idle", job: null } as Step);
  return { step: current, ready: current.status === "ready", retry, cancel };
}
