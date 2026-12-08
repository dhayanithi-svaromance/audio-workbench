import { describe, expect, it } from "vitest";
import {
  bucketRange,
  fullView,
  normalizeSelection,
  panView,
  rangeExtrema,
  tickStep,
  timeToX,
  xToTime,
  zoomView,
} from "./timeline";

describe("time <-> pixel mapping", () => {
  const view = { start: 10, end: 20 };
  it("round-trips", () => {
    for (const t of [10, 12.5, 19.999]) {
      expect(xToTime(timeToX(t, view, 800), view, 800)).toBeCloseTo(t, 9);
    }
  });
  it("maps the view edges to the canvas edges", () => {
    expect(timeToX(10, view, 800)).toBe(0);
    expect(timeToX(20, view, 800)).toBe(800);
    expect(xToTime(400, view, 800)).toBe(15);
  });
  it("does not divide by zero on an unsized canvas", () => {
    expect(xToTime(5, view, 0)).toBe(10);
  });
});

describe("selection", () => {
  it("orders and clamps", () => {
    expect(normalizeSelection(8, 2, 5)).toEqual({ start: 2, end: 5 });
    expect(normalizeSelection(-3, 1, 5)).toEqual({ start: 0, end: 1 });
  });
  it("rejects empty selections", () => {
    expect(normalizeSelection(3, 3, 5)).toBeNull();
    expect(normalizeSelection(9, 12, 5)).toBeNull();
  });
});

describe("zoom and pan", () => {
  it("keeps the anchor time at the same screen position", () => {
    const view = { start: 0, end: 100 };
    const z = zoomView(view, 4, 25, 100);
    expect(z.end - z.start).toBeCloseTo(25);
    expect(timeToX(25, z, 1000)).toBeCloseTo(timeToX(25, view, 1000));
  });
  it("never leaves the file or exceeds its length", () => {
    expect(zoomView({ start: 0, end: 100 }, 0.1, 50, 100)).toEqual({ start: 0, end: 100 });
    const p = panView({ start: 80, end: 100 }, 50, 100);
    expect(p).toEqual({ start: 80, end: 100 });
    expect(panView({ start: 10, end: 30 }, -50, 100)).toEqual({ start: 0, end: 20 });
  });
  it("full view covers the file", () => {
    expect(fullView(12.5)).toEqual({ start: 0, end: 12.5 });
  });
});

describe("bucket ranges", () => {
  // 48 kHz, 480 samples per bucket => 10 ms per bucket, 100 buckets = 1 s
  const args = [48000, 480, 100] as const;
  it("selects exactly the buckets overlapping a span", () => {
    expect(bucketRange(0, 0.01, ...args)).toEqual([0, 1]);
    expect(bucketRange(0.01, 0.03, ...args)).toEqual([1, 3]);
    expect(bucketRange(0.015, 0.016, ...args)).toEqual([1, 2]);
  });
  it("clamps to the available buckets", () => {
    expect(bucketRange(0.95, 5, ...args)).toEqual([95, 100]);
    expect(bucketRange(2, 3, ...args)).toEqual([100, 100]);
  });
  it("finds extrema over a range", () => {
    const mins = [-0.1, -0.5, -0.2];
    const maxs = [0.3, 0.1, 0.9];
    expect(rangeExtrema(mins, maxs, 0, 2)).toEqual({ min: -0.5, max: 0.3 });
    expect(rangeExtrema(mins, maxs, 2, 2)).toBeNull();
  });
});

describe("ticks", () => {
  it("uses 1/2/5 steps", () => {
    expect(tickStep(10, 10)).toBe(1);
    expect(tickStep(10, 6)).toBe(2);
    expect(tickStep(60, 10)).toBe(10);
    expect(tickStep(0.3, 10)).toBeCloseTo(0.05);
  });
});
