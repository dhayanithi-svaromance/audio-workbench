/**
 * Which waveform data to draw at a given zoom (pure functions, no DOM).
 *
 * The overview covers the whole file in a few thousand min/max buckets. Zoomed in, one
 * overview bucket would span several pixels, so the view asks the service for the same
 * exact min/max data over a short range ("detail"), down to one sample per bucket.
 */

import type { WaveformPeaks } from "./api";
import type { View } from "./timeline";

export interface DetailRequest {
  start_frame: number;
  end_frame: number;
  buckets: number;
}

/** Most buckets the service returns for one request. */
export const MAX_DETAIL_BUCKETS = 20000;

/** Decoded frames under one device pixel. */
export function framesPerPixel(view: View, sampleRate: number, widthPx: number): number {
  return ((view.end - view.start) * sampleRate) / Math.max(1, widthPx);
}

/** True when the overview is too coarse for this view (one bucket would be wider than a pixel). */
export function needsDetail(overview: WaveformPeaks, view: View, widthPx: number): boolean {
  if (overview.samples_per_bucket <= 1 || !(view.end > view.start)) return false;
  return framesPerPixel(view, overview.sample_rate_hz, widthPx) < overview.samples_per_bucket;
}

/**
 * True when `data` can be drawn for this view: it covers every visible frame and is no
 * coarser than one bucket per pixel (or is already one sample per bucket).
 */
export function servesView(data: WaveformPeaks, view: View, widthPx: number): boolean {
  const sr = data.sample_rate_hz;
  const first = data.first_frame ?? 0;
  const last = Math.min(data.decoded_frames, first + data.bucket_count * data.samples_per_bucket);
  const viewFirst = Math.max(0, Math.floor(view.start * sr + 1e-6));
  const viewLast = Math.min(data.decoded_frames, Math.ceil(view.end * sr - 1e-6));
  if (first > viewFirst || last < viewLast) return false;
  return data.samples_per_bucket === 1 || data.samples_per_bucket <= framesPerPixel(view, sr, widthPx);
}

/**
 * The range to fetch for this view: the view plus half its width on each side (so small
 * pans need no new request) at about two buckets per pixel (so the first zoom steps do
 * not either). Null when the overview is fine enough.
 */
export function detailRequest(
  overview: WaveformPeaks,
  view: View,
  widthPx: number,
  maxBuckets = MAX_DETAIL_BUCKETS,
): DetailRequest | null {
  if (!needsDetail(overview, view, widthPx)) return null;
  const sr = overview.sample_rate_hz;
  const span = view.end - view.start;
  const start = Math.max(0, Math.floor((view.start - span / 2) * sr));
  const end = Math.min(overview.decoded_frames, Math.ceil((view.end + span / 2) * sr));
  if (end <= start) return null;
  const pixels = (widthPx * (end - start)) / (span * sr);
  return { start_frame: start, end_frame: end, buckets: Math.round(Math.min(maxBuckets, Math.max(16, pixels * 2))) };
}

/** The data to draw: the detail when it serves this view, otherwise the overview. */
export function chooseWaveform(overview: WaveformPeaks, detail: WaveformPeaks | null, view: View, widthPx: number): WaveformPeaks {
  return detail && needsDetail(overview, view, widthPx) && servesView(detail, view, widthPx) ? detail : overview;
}
