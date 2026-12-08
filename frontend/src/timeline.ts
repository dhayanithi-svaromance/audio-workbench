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

/** Closest zoom for ordinary files. Files shorter than this can only be shown whole. */
export const MIN_VIEW_SECONDS = 0.005;

/** Below this visible span the view no longer follows the playhead during playback. */
export const MIN_FOLLOW_SPAN_SECONDS = 0.25;

export function clamp(value: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, value));
}

/** True when the view covers no time at all (a file with no decoded samples). */
export function isEmptyView(view: View): boolean {
  return !(view.end - view.start > 0);
}

export function timeToX(time: number, view: View, width: number): number {
  const span = view.end - view.start;
  if (!(span > 0)) return 0;
  return ((time - view.start) / span) * width;
}

export function xToTime(x: number, view: View, width: number): number {
  if (width <= 0) return view.start;
  return view.start + (x / width) * (view.end - view.start);
}

/**
 * Horizontal position of a pointer inside an element's content box, in CSS pixels.
 * `rectLeft` is the left edge of the border box (getBoundingClientRect().left) and
 * `borderLeft` the left border width (element.clientLeft), so a bordered element
 * maps the same way as the pixels drawn inside it.
 */
export function contentX(clientX: number, rectLeft: number, borderLeft: number): number {
  return clientX - rectLeft - borderLeft;
}

/**
 * Time under a pointer. `x` is relative to the content box and `width` must be the
 * same width the view was drawn at; the result is clamped to the file.
 */
export function pointerTime(x: number, view: View, width: number, duration: number): number {
  return clamp(xToTime(x, view, width), 0, Math.max(0, duration));
}

/** Order a selection and clamp it to the file; returns null if it is empty. */
export function normalizeSelection(a: number, b: number, duration: number): Selection | null {
  const start = clamp(Math.min(a, b), 0, duration);
  const end = clamp(Math.max(a, b), 0, duration);
  return end > start ? { start, end } : null;
}

/** Smallest span the view may show for a file of this length. */
export function minViewSpan(duration: number): number {
  return Math.min(MIN_VIEW_SECONDS, duration);
}

/**
 * Zoom by `factor` (>1 zooms in) keeping the time under `anchor` fixed on screen.
 * An anchor outside the view is treated as the nearest view edge, so the result
 * always overlaps what was visible. A file with no duration has nothing to zoom.
 */
export function zoomView(view: View, factor: number, anchor: number, duration: number): View {
  const span = view.end - view.start;
  if (!(duration > 0) || !(span > 0) || !(factor > 0) || !Number.isFinite(factor)) return view;
  const newSpan = clamp(span / factor, minViewSpan(duration), duration);
  const ratio = Number.isFinite(anchor) ? clamp((anchor - view.start) / span, 0, 1) : 0.5;
  const anchorTime = view.start + ratio * span;
  return panTo(anchorTime - ratio * newSpan, newSpan, duration);
}

/**
 * Where zoom buttons and keys should anchor: the playhead while it is visible,
 * otherwise the centre of the view (so zooming never jumps to an unrelated region).
 */
export function zoomAnchor(view: View, playhead: number): number {
  return isTimeVisible(view, playhead) ? playhead : (view.start + view.end) / 2;
}

/** Move the view by `deltaSeconds`, staying inside the file. */
export function panView(view: View, deltaSeconds: number, duration: number): View {
  if (!(duration > 0) || isEmptyView(view)) return view;
  return panTo(view.start + deltaSeconds, view.end - view.start, duration);
}

function panTo(start: number, span: number, duration: number): View {
  const s = clamp(start, 0, Math.max(0, duration - span));
  return { start: s, end: s + span };
}

/** The view showing the whole file. A file with no samples has an empty view. */
export function fullView(duration: number): View {
  return { start: 0, end: duration > 0 ? duration : 0 };
}

export function isTimeVisible(view: View, time: number): boolean {
  return time >= view.start && time <= view.end;
}

/**
 * Scroll the view just far enough to show `time`, leaving `margin` (a fraction of
 * the span) between it and the edge it came in from. Returns the same object when
 * the time is already visible.
 */
export function revealTime(view: View, time: number, duration: number, margin = 0.1): View {
  if (!(duration > 0) || isEmptyView(view) || !Number.isFinite(time) || isTimeVisible(view, time)) return view;
  const span = view.end - view.start;
  const start = time > view.end ? time - margin * span : time - (1 - margin) * span;
  return panTo(start, span, duration);
}

/**
 * Keep the playhead on screen during playback: when it leaves a view it was
 * visible in, the view pages along, in either direction with the playhead `margin`
 * (a fraction of the span) in from the left edge. If the user has scrolled away from the
 * playhead (it was not visible before) the view is left alone, and very close
 * zooms do not follow at all (the page would turn many times a second).
 */
export function followPlayhead(view: View, previousTime: number, time: number, duration: number, margin = 0.1): View {
  const span = view.end - view.start;
  if (span < MIN_FOLLOW_SPAN_SECONDS) return view;
  if (!isTimeVisible(view, previousTime)) return view;
  // Playback always runs forwards. A playhead that jumped back (a loop restart) is
  // therefore placed near the left edge, like one that ran off the right edge, so the
  // view shows what is about to be played and does not have to turn again at once.
  if (duration > 0 && Number.isFinite(time) && time < view.start) return panTo(time - margin * span, span, duration);
  return revealTime(view, time, duration, margin);
}

const WHEEL_LINE_PX = 100 / 3;
const WHEEL_PAGE_PX = 800;
const MAX_WHEEL_ZOOM_STEP = Math.log(1.25);

function wheelPixels(delta: number, deltaMode: number): number {
  if (deltaMode === 1) return delta * WHEEL_LINE_PX;
  if (deltaMode === 2) return delta * WHEEL_PAGE_PX;
  return delta;
}

/**
 * Zoom factor for one wheel event: proportional to the wheel distance (so trackpad
 * pinches are smooth) and at most 1.25x per event (one notch of an ordinary wheel).
 */
export function wheelZoomFactor(deltaY: number, deltaMode = 0): number {
  if (!Number.isFinite(deltaY)) return 1;
  return Math.exp(clamp(-wheelPixels(deltaY, deltaMode) * 0.01, -MAX_WHEEL_ZOOM_STEP, MAX_WHEEL_ZOOM_STEP));
}

/** Seconds to pan for one wheel event: the wheel distance as a share of the view width. */
export function wheelPanSeconds(delta: number, deltaMode: number, width: number, view: View): number {
  if (!Number.isFinite(delta)) return 0;
  return (wheelPixels(delta, deltaMode) / Math.max(1, width)) * (view.end - view.start);
}

/**
 * View after a two-finger gesture. `startXs` are the two finger positions when the
 * gesture began (on `startView`) and `xs` where they are now; the times that were
 * under the fingers stay under them, which pans and zooms together.
 */
export function pinchView(
  startView: View,
  startXs: readonly [number, number],
  xs: readonly [number, number],
  width: number,
  duration: number,
): View {
  const span = startView.end - startView.start;
  if (!(duration > 0) || !(span > 0) || width <= 0) return startView;
  const t0 = xToTime(startXs[0], startView, width);
  const t1 = xToTime(startXs[1], startView, width);
  const startGap = Math.abs(startXs[1] - startXs[0]);
  const gap = Math.abs(xs[1] - xs[0]);
  // Fingers closer than this cannot define a scale reliably: pan only.
  const scale = startGap >= 8 && gap >= 8 ? startGap / gap : 1;
  const newSpan = clamp(span * scale, minViewSpan(duration), duration);
  const midTime = (t0 + t1) / 2;
  const midX = (xs[0] + xs[1]) / 2;
  return panTo(midTime - (midX / width) * newSpan, newSpan, duration);
}

/**
 * Half-open range of peak buckets [first, last) that overlap the time span [t0, t1).
 * Bucket i covers frames [firstFrame + i * samplesPerBucket, firstFrame + (i + 1) * samplesPerBucket).
 */
export function bucketRange(
  t0: number,
  t1: number,
  sampleRate: number,
  samplesPerBucket: number,
  bucketCount: number,
  firstFrame = 0,
): [number, number] {
  const first = clamp(Math.floor((t0 * sampleRate - firstFrame) / samplesPerBucket + 1e-9), 0, bucketCount);
  const last = clamp(Math.ceil((t1 * sampleRate - firstFrame) / samplesPerBucket - 1e-9), first, bucketCount);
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

interface NiceStep {
  /** 1, 2 or 5. */
  mantissa: number;
  /** Power of ten: the step is mantissa x 10^exponent seconds. */
  exponent: number;
}

/** Finest tick spacing: 10^-9 s, the finest time formatTime can print. */
const MIN_TICK_EXPONENT = -9;

function niceStep(spanSeconds: number, maxTicks: number): NiceStep | null {
  const raw = spanSeconds / Math.max(1, maxTicks);
  if (!(raw > 0) || !Number.isFinite(raw)) return null;
  // Never finer than a label can say: a finer grid would print the same text on
  // neighbouring ticks. (Only a file whose header declares a rate near 1 GHz gets here.)
  if (raw <= Math.pow(10, MIN_TICK_EXPONENT)) return { mantissa: 1, exponent: MIN_TICK_EXPONENT };
  let exponent = Math.floor(Math.log10(raw));
  // Guard against log10 landing one decade off for values very close to a power of ten.
  if (Math.pow(10, exponent) > raw) exponent -= 1;
  for (const mantissa of [1, 2, 5]) {
    if (stepSeconds({ mantissa, exponent }) >= raw * (1 - 1e-12)) return { mantissa, exponent };
  }
  return { mantissa: 1, exponent: exponent + 1 };
}

function stepSeconds({ mantissa, exponent }: NiceStep, multiple = 1): number {
  // Dividing by an exact power of ten is correctly rounded; multiplying by 10^-n is not.
  return exponent < 0 ? (multiple * mantissa) / Math.pow(10, -exponent) : multiple * mantissa * Math.pow(10, exponent);
}

/** A "nice" tick spacing (1/2/5 x 10^n seconds) giving at most `maxTicks` ticks. */
export function tickStep(spanSeconds: number, maxTicks: number): number {
  const step = niceStep(spanSeconds, maxTicks);
  return step ? stepSeconds(step) : 0;
}

export interface TimeTicks {
  /** Seconds between ticks; 0 when there is nothing to label. */
  step: number;
  /**
   * Decimal places needed to write every tick exactly. It comes from the step
   * itself, so two ticks never share a label, at any zoom level.
   */
  decimals: number;
  /** Tick times in seconds, each an exact whole multiple of the step. */
  times: number[];
}

/** Grid lines for the visible span: at most about `maxTicks` of them, on round times. */
export function timeTicks(view: View, maxTicks: number): TimeTicks {
  const step = niceStep(view.end - view.start, maxTicks);
  if (!step) return { step: 0, decimals: 0, times: [] };
  const seconds = stepSeconds(step);
  // "+ 0" turns the -0 that Math.ceil gives for tiny negatives into a plain 0.
  const first = Math.ceil(view.start / seconds - 1e-9) + 0;
  const last = Math.floor(view.end / seconds + 1e-9);
  const times: number[] = [];
  // A whole multiple per tick (no running sum), so rounding errors cannot build up.
  for (let k = first; k <= last && times.length <= maxTicks + 2; k++) times.push(stepSeconds(step, k));
  return { step: seconds, decimals: Math.max(0, -step.exponent), times };
}
