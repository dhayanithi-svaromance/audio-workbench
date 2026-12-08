import { progressText } from "../jobs";
import type { Step } from "../useEnsured";

interface Props {
  /** What is being made, as a sentence fragment: "Decoding the audio". */
  label: string;
  step: Step;
  onCancel?: () => void;
  onRetry?: () => void;
  /** Text for a cancelled step, e.g. "Decoding was cancelled." */
  cancelledText: string;
}

/**
 * One background job: what it is doing, how far it is, and the way to stop or restart it.
 * The bar shows a fraction only when the service knows one; otherwise it is indeterminate,
 * never a made-up percentage. Renders nothing for a step that is idle or finished.
 */
export function JobProgress({ label, step, onCancel, onRetry, cancelledText }: Props) {
  if (step.status === "working") {
    const job = step.job;
    const queued = !job || job.state === "queued";
    const percent = progressText(job);
    const detail = queued ? "Waiting to start" : job.message;
    return (
      <div className="job">
        <div className="job-line">
          <span role="status">{label}…</span>
          <span className="muted small job-detail">
            {detail}
            {percent && !queued ? ` · ${percent}` : ""}
          </span>
          {onCancel && job && (
            <button type="button" className="button-quiet" onClick={onCancel} disabled={job.cancel_requested}>
              {job.cancel_requested ? "Cancelling…" : "Cancel"}
            </button>
          )}
        </div>
        {job && job.progress !== null && !queued ? (
          <progress className="job-bar" max={1} value={job.progress} aria-label={label} />
        ) : (
          <progress className="job-bar" aria-label={label} />
        )}
      </div>
    );
  }
  if (step.status === "failed") {
    return (
      <p className="issue issue-error" role="alert">
        <span className="issue-label">Error</span>
        <span>
          {step.message} <code className="issue-code">{step.code}</code>
        </span>
        {onRetry && (
          <button type="button" className="button-quiet" onClick={onRetry}>
            Try again
          </button>
        )}
      </p>
    );
  }
  if (step.status === "cancelled") {
    return (
      <p className="muted" role="status">
        {cancelledText}{" "}
        {onRetry && (
          <button type="button" className="button-quiet" onClick={onRetry}>
            Start again
          </button>
        )}
      </p>
    );
  }
  return null;
}
