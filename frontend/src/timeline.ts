/**
 * Shared timeline maths. Every time-based view (waveform now; spectrogram, pitch,
 * notes and annotations later) uses these functions so that a pixel, a time and a
 * sample index always mean the same thing in every view.
 *
 * Timebase: seconds on the decoded source timeline; time = frame / sampleRate.
 */

export interface View {
  /** First visible second. */
  start: number;
  /** Last visible second (exclusive). */
  end: number;
}

export interface Selection {
  start: number;
  end: number;
}

export const MIN_VIEW_SECONDS = 0.005;

export function clamp(value: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, value));
}

export function timeToX(time: number, view: View, width: number): number {
  return ((time - view.start) / (view.end - view.start)) * width;
}

export function xToTime(x: number, view: View, width: number): number {
  if (width <= 0) return view.start;
  return view.start + (x / width) * (view.end - view.start);
}

/** Order a selection and clamp it to the file; returns null if it is empty. */
export function normalizeSelection(a: number, b: number, duration: number): Selection | null {
  const start = clamp(Math.min(a, b), 0, duration);
  const end = clamp(Math.max(a, b), 0, duration);
  return end > start ? { start, end } : null;
}

/** Zoom by `factor` (>1 zooms in) keeping the time under `anchor` fixed on screen. */
export function zoomView(view: View, factor: number, anchor: number, duration: number): View {
  const span = view.end - view.start;
  const minSpan = Math.min(MIN_VIEW_SECONDS, duration);
  const newSpan = clamp(span / factor, minSpan, duration);
  const ratio = span > 0 ? (anchor - view.start) / span : 0.5;
  return panTo(anchor - ratio * newSpan, newSpan, duration);
}

/** Move the view by `deltaSeconds`, staying inside the file. */
export function panView(view: View, deltaSeconds: number, duration: number): View {
  return panTo(view.start + deltaSeconds, view.end - view.start, duration);
}

function panTo(start: number, span: number, duration: number): View {
  const s = clamp(start, 0, Math.max(0, duration - span));
  return { start: s, end: s + span };
}

export function fullView(duration: number): View {
  return { start: 0, end: Math.max(duration, MIN_VIEW_SECONDS) };
}

/**
 * Half-open range of peak buckets [first, last) that overlap the time span [t0, t1).
 * Bucket i covers frames [i * samplesPerBucket, (i + 1) * samplesPerBucket).
 */
export function bucketRange(
  t0: number,
  t1: number,
  sampleRate: number,
  samplesPerBucket: number,
  bucketCount: number,
): [number, number] {
  const secondsPerBucket = samplesPerBucket / sampleRate;
  const first = clamp(Math.floor(t0 / secondsPerBucket + 1e-9), 0, bucketCount);
  const last = clamp(Math.ceil(t1 / secondsPerBucket - 1e-9), first, bucketCount);
  return [first, last];
}

/** Min and max over buckets [first, last); null when the range is empty. */
export function rangeExtrema(
  mins: ArrayLike<number>,
  maxs: ArrayLike<number>,
  first: number,
  last: number,
): { min: number; max: number } | null {
  if (last <= first) return null;
  let lo = Infinity;
  let hi = -Infinity;
  for (let i = first; i < last; i++) {
    const a = mins[i] as number;
    const b = maxs[i] as number;
    if (a < lo) lo = a;
    if (b > hi) hi = b;
  }
  return { min: lo, max: hi };
}

/** A "nice" tick spacing (1/2/5 x 10^n seconds) giving at most `maxTicks` ticks. */
export function tickStep(spanSeconds: number, maxTicks: number): number {
  const raw = spanSeconds / Math.max(1, maxTicks);
  const pow = Math.pow(10, Math.floor(Math.log10(raw)));
  for (const m of [1, 2, 5, 10]) {
    if (m * pow >= raw) return m * pow;
  }
  return 10 * pow;
}
