import { describe, expect, it } from "vitest";
import type { WaveformPeaks } from "./api";
import { chooseWaveform, detailRequest, framesPerPixel, needsDetail, servesView } from "./waveformDetail";

function peaks(partial: Partial<WaveformPeaks>): WaveformPeaks {
  return {
    sample_rate_hz: 48000,
    channels: 1,
    first_frame: 0,
    samples_per_bucket: 3600,
    bucket_count: 8000,
    decoded_frames: 28_800_000, // 10 minutes
    decoded_duration_seconds: 600,
    container_duration_seconds: 600,
    reference_duration_seconds: 600,
    reference_duration_source: "stream",
    sample_peak: [1],
    non_finite_samples: [0],
    peaks: [{ min: [], max: [] }],
    ...partial,
  };
}

describe("waveform detail", () => {
  const overview = peaks({});

  it("needs no detail while a pixel covers at least one overview bucket", () => {
    expect(framesPerPixel({ start: 0, end: 600 }, 48000, 2000)).toBe(14400);
    expect(needsDetail(overview, { start: 0, end: 600 }, 2000)).toBe(false);
    expect(detailRequest(overview, { start: 0, end: 600 }, 2000)).toBeNull();
    expect(needsDetail(overview, { start: 0, end: 150 }, 2000)).toBe(false); // exactly 3600 frames per pixel
    expect(needsDetail(overview, { start: 0, end: 149 }, 2000)).toBe(true);
  });

  it("never asks for detail when the overview is already one sample per bucket", () => {
    const tiny = peaks({ samples_per_bucket: 1, bucket_count: 100, decoded_frames: 100, decoded_duration_seconds: 100 / 48000 });
    expect(needsDetail(tiny, { start: 0, end: 0.001 }, 2000)).toBe(false);
    expect(needsDetail(overview, { start: 5, end: 5 }, 2000)).toBe(false); // empty view
  });

  it("requests the view plus half a view on each side at about two buckets per pixel", () => {
    const r = detailRequest(overview, { start: 100, end: 110 }, 1000);
    expect(r).toEqual({ start_frame: 95 * 48000, end_frame: 115 * 48000, buckets: 4000 });
  });

  it("clamps the request to the file and to the bucket limit", () => {
    const start = detailRequest(overview, { start: 0, end: 10 }, 1000);
    expect(start).toEqual({ start_frame: 0, end_frame: 15 * 48000, buckets: 3000 });
    const end = detailRequest(overview, { start: 595, end: 600 }, 1000);
    expect(end?.end_frame).toBe(28_800_000);
    expect(detailRequest(overview, { start: 100, end: 110 }, 1000, 500)?.buckets).toBe(500);
    expect(detailRequest(overview, { start: 100, end: 100.000001 }, 4000)?.buckets).toBeGreaterThanOrEqual(16);
  });

  it("serves a view only when it covers it and is fine enough", () => {
    const detail = peaks({ first_frame: 95 * 48000, samples_per_bucket: 240, bucket_count: 4000 }); // 95 s .. 115 s
    expect(servesView(detail, { start: 100, end: 110 }, 1000)).toBe(true); // 480 frames per pixel
    expect(servesView(detail, { start: 96, end: 114.99 }, 1000)).toBe(true);
    expect(servesView(detail, { start: 94.9, end: 104.9 }, 1000)).toBe(false); // starts before the data
    expect(servesView(detail, { start: 110, end: 120 }, 1000)).toBe(false); // runs past the data
    expect(servesView(detail, { start: 100, end: 104 }, 1000)).toBe(false); // 192 frames per pixel: too coarse now
    const samples = peaks({ first_frame: 4_800_000, samples_per_bucket: 1, bucket_count: 4800 });
    expect(servesView(samples, { start: 100, end: 100.01 }, 2000)).toBe(true); // one sample per bucket is as fine as it gets
  });

  it("covers the end of the file even when the last bucket is short", () => {
    const short = peaks({ decoded_frames: 1000, decoded_duration_seconds: 1000 / 48000, first_frame: 512, samples_per_bucket: 1, bucket_count: 488 });
    expect(servesView(short, { start: 600 / 48000, end: 1000 / 48000 }, 800)).toBe(true);
  });

  it("chooses the detail only when it is both needed and usable", () => {
    const detail = peaks({ first_frame: 95 * 48000, samples_per_bucket: 240, bucket_count: 4000 });
    expect(chooseWaveform(overview, detail, { start: 100, end: 110 }, 1000)).toBe(detail);
    expect(chooseWaveform(overview, detail, { start: 0, end: 600 }, 1000)).toBe(overview);
    expect(chooseWaveform(overview, detail, { start: 200, end: 210 }, 1000)).toBe(overview);
    expect(chooseWaveform(overview, null, { start: 100, end: 110 }, 1000)).toBe(overview);
  });
});
