import { describe, expect, it } from "vitest";
import { formatTime } from "./format";
import {
  bucketRange,
  contentX,
  followPlayhead,
  fullView,
  isEmptyView,
  MIN_VIEW_SECONDS,
  normalizeSelection,
  panView,
  pinchView,
  pointerTime,
  rangeExtrema,
  revealTime,
  tickStep,
  timeTicks,
  timeToX,
  wheelPanSeconds,
  wheelZoomFactor,
  xToTime,
  zoomAnchor,
  zoomView,
  type View,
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
  it("does not divide by zero on an empty view", () => {
    expect(timeToX(3, { start: 2, end: 2 }, 800)).toBe(0);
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

describe("tick labels", () => {
  const labels = (view: View, maxTicks: number) => {
    const ticks = timeTicks(view, maxTicks);
    return { ticks, labels: ticks.times.map((t) => formatTime(t, ticks.decimals)) };
  };

  it("labels half-millisecond ticks exactly instead of rounding two ticks to the same millisecond", () => {
    // The reported case: maximum zoom (5 ms) on a canvas wide enough for 11 ticks.
    const { ticks, labels: text } = labels({ start: 1, end: 1.005 }, 11);
    expect(ticks.step).toBe(0.0005);
    expect(ticks.decimals).toBe(4);
    expect(text).toEqual([
      "0:01.0000",
      "0:01.0005",
      "0:01.0010",
      "0:01.0015",
      "0:01.0020",
      "0:01.0025",
      "0:01.0030",
      "0:01.0035",
      "0:01.0040",
      "0:01.0045",
      "0:01.0050",
    ]);
  });

  it("gives every tick a distinct label that reads back as the tick time, at every zoom level", () => {
    const starts = [0, 0.3, 7.4975, 59.99, 449.998, 3599.9997, 86399.5];
    // From a day down to a single sample period at 192 kHz.
    const spans = [86400, 3700, 600, 61, 10, 1, 0.25, 0.02, MIN_VIEW_SECONDS, 0.002, 0.0001, 1 / 44100, 1 / 192000];
    for (const start of starts) {
      for (const span of spans) {
        for (const maxTicks of [2, 3, 7, 11, 12, 26]) {
          const view = { start, end: start + span };
          const { ticks, labels: text } = labels(view, maxTicks);
          expect(ticks.times.length).toBeGreaterThan(0);
          expect(ticks.times.length).toBeLessThanOrEqual(maxTicks + 2);
          expect(new Set(text).size).toBe(text.length);
          ticks.times.forEach((t, i) => {
            expect(t).toBeGreaterThanOrEqual(view.start - ticks.step * 1e-6);
            expect(t).toBeLessThanOrEqual(view.end + ticks.step * 1e-6);
            // The label is the tick time itself: parsing it back gives the same number.
            const [whole, seconds] = [text[i]!.split(":").slice(0, -1), text[i]!.split(":").at(-1)!];
            const parsed = whole.reduce((acc, part) => acc * 60 + Number(part), 0) * 60 + Number(seconds);
            expect(Math.abs(parsed - t)).toBeLessThan(ticks.step * 1e-6);
          });
        }
      }
    }
  });

  it("never spaces ticks finer than a label can say (a header declaring a rate above 1 GHz)", () => {
    // The reported case: 8 frames at a declared 2,000,000,000 Hz, a view of 4 ns.
    // The step used to need 10 decimals while labels print at most 9, so pairs repeated.
    expect(labels({ start: 0, end: 4e-9 }, 2).labels).toEqual(["0:00.000000000", "0:00.000000002", "0:00.000000004"]);
    for (const maxTicks of [6, 10, 26]) {
      const { ticks, labels: text } = labels({ start: 0, end: 4e-9 }, maxTicks);
      expect(ticks.step).toBe(1e-9);
      expect(ticks.decimals).toBe(9);
      expect(text).toEqual(["0:00.000000000", "0:00.000000001", "0:00.000000002", "0:00.000000003", "0:00.000000004"]);
    }
    for (const span of [5e-10, 1e-9, 2.5e-9, 1e-8, 3e-8]) {
      for (const start of [0, 1e-9, 12.3456789]) {
        const { ticks, labels: text } = labels({ start, end: start + span }, 12);
        expect(ticks.decimals).toBeLessThanOrEqual(9);
        expect(new Set(text).size).toBe(text.length);
        expect(ticks.times.length).toBeLessThanOrEqual(14);
      }
    }
    expect(tickStep(4e-9, 10)).toBe(1e-9);
    expect(tickStep(1e-12, 10)).toBe(1e-9);
  });

  it("places ticks on whole multiples of the step without accumulating error", () => {
    const { times, step } = timeTicks({ start: 0, end: 3700 }, 11);
    expect(step).toBe(500);
    expect(times).toEqual([0, 500, 1000, 1500, 2000, 2500, 3000, 3500]);
    expect(timeTicks({ start: 0.1, end: 0.9 }, 8).times).toEqual([0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]);
  });

  it("has no ticks for an empty or invalid span", () => {
    expect(timeTicks({ start: 0, end: 0 }, 8)).toEqual({ step: 0, decimals: 0, times: [] });
    expect(timeTicks({ start: 3, end: 2 }, 8).times).toEqual([]);
    expect(tickStep(0, 8)).toBe(0);
  });
});

describe("zoom anchoring", () => {
  it("anchors on the playhead only while it is visible", () => {
    expect(zoomAnchor({ start: 7.5, end: 12.5 }, 10)).toBe(10);
    expect(zoomAnchor({ start: 7.5, end: 12.5 }, 0)).toBe(10);
    expect(zoomAnchor({ start: 0, end: 10 }, 100)).toBe(5);
  });

  it("zooming with the playhead off-screen stays inside the old view (the reported jump)", () => {
    // Playhead at 0 after Home, view 7.507..12.493: the old code returned 3.754..6.246.
    const view = { start: 7.507, end: 12.493 };
    const z = zoomView(view, 2, zoomAnchor(view, 0), 20);
    expect(z.start).toBeCloseTo(8.7535);
    expect(z.end).toBeCloseTo(11.2465);
  });

  it("treats an anchor outside the view as the nearest edge, never as a distant point", () => {
    expect(zoomView({ start: 10, end: 20 }, 2, 0, 100)).toEqual({ start: 10, end: 15 });
    expect(zoomView({ start: 0, end: 10 }, 2, 100, 100)).toEqual({ start: 5, end: 10 });
    const out = zoomView({ start: 40, end: 50 }, 0.5, 95, 100);
    expect(out.start).toBeLessThanOrEqual(40);
    expect(out.end).toBeGreaterThanOrEqual(50);
  });

  it("stops at the closest zoom and at the whole file", () => {
    const z = zoomView({ start: 0, end: 10 }, 1e9, 5, 10);
    expect(z.end - z.start).toBeCloseTo(MIN_VIEW_SECONDS);
    expect(zoomView(z, 1e-12, 5, 10)).toEqual({ start: 0, end: 10 });
  });
});

describe("degenerate timelines", () => {
  it("a file with no samples has an empty view, not a made-up 5 ms one", () => {
    expect(fullView(0)).toEqual({ start: 0, end: 0 });
    expect(isEmptyView(fullView(0))).toBe(true);
    expect(isEmptyView(fullView(0.002))).toBe(false);
  });

  it("a file shorter than the closest zoom is shown whole", () => {
    expect(fullView(0.002)).toEqual({ start: 0, end: 0.002 });
    expect(zoomView(fullView(0.002), 2, 0, 0.002)).toEqual({ start: 0, end: 0.002 });
    expect(zoomView(fullView(0.002), 0.5, 0, 0.002)).toEqual({ start: 0, end: 0.002 });
  });

  it("never produces NaN or a collapsed view for a zero-length file", () => {
    const view = fullView(0);
    expect(zoomView(view, 2, 0, 0)).toBe(view);
    expect(panView(view, 1, 0)).toBe(view);
    expect(timeToX(0, view, 800)).toBe(0);
    expect(revealTime(view, 3, 0)).toBe(view);
    expect(pointerTime(400, view, 800, 0)).toBe(0);
  });
});

describe("pointer mapping", () => {
  it("measures from the content box, so a border does not shift the time", () => {
    // Bordered canvas: border box starts at 308.5, 1 px border, 1014 px drawn width, 10 s file.
    const view = { start: 0, end: 10 };
    const x = contentX(308.5 + 1 + 760.5, 308.5, 1);
    expect(x).toBe(760.5);
    // The centre of drawn column 760 is 7.5 s; the old border-box maths gave 7.49 s.
    expect(pointerTime(x, view, 1014, 10)).toBeCloseTo(7.5, 9);
    expect(pointerTime(contentX(308.5 + 1, 308.5, 1), view, 1014, 10)).toBe(0);
    expect(pointerTime(contentX(308.5 + 1 + 1014, 308.5, 1), view, 1014, 10)).toBe(10);
  });

  it("inverts the drawing transform for any view and clamps to the file", () => {
    const view = { start: 4, end: 6 };
    for (const t of [4, 4.25, 5.123456, 6]) {
      expect(pointerTime(timeToX(t, view, 937), view, 937, 20)).toBeCloseTo(t, 9);
    }
    expect(pointerTime(-5000, view, 937, 20)).toBe(0);
    expect(pointerTime(50000, view, 937, 20)).toBe(20);
  });
});

describe("following the playhead", () => {
  const view = { start: 10, end: 20 };
  it("leaves the view alone while the playhead is visible", () => {
    expect(revealTime(view, 15, 100)).toBe(view);
    expect(followPlayhead(view, 14.9, 15, 100)).toBe(view);
  });
  it("pages forward when playback runs off the right edge", () => {
    expect(followPlayhead(view, 19.99, 20.01, 100)).toEqual({ start: 19.01, end: 29.01 });
  });
  it("brings a keyboard seek back into view, coming in from the side it left by", () => {
    expect(revealTime(view, 2, 100)).toEqual({ start: 0, end: 10 });
    expect(revealTime({ start: 50, end: 60 }, 45, 100)).toEqual({ start: 36, end: 46 });
    expect(revealTime({ start: 50, end: 60 }, 65, 100)).toEqual({ start: 64, end: 74 });
    expect(revealTime(view, 0, 100)).toEqual({ start: 0, end: 10 });
    expect(revealTime(view, 100, 100)).toEqual({ start: 90, end: 100 });
  });
  it("shows what will be played after a loop restart, so the view does not turn twice", () => {
    // The reported case: loop 5..10 s in a 2 s view. The restart used to show 3.2..5.2 s
    // (1.8 s that is not played) and then page again a moment later.
    const next = followPlayhead({ start: 10, end: 12 }, 11.9, 5, 20);
    expect(next.start).toBeCloseTo(4.8, 9);
    expect(next.end).toBeCloseTo(6.8, 9);
    // Playback from the restart stays in that view for most of its width.
    expect(followPlayhead(next, 5, 6.7, 20)).toBe(next);
    // At the very start of the file the view cannot go further left.
    expect(followPlayhead(view, 19.99, 0.2, 100)).toEqual({ start: 0, end: 10 });
    // Same placement as when playback runs off the right edge.
    expect(followPlayhead(view, 19.99, 2, 100)).toEqual({ start: 1, end: 11 });
  });
  it("does not pull the view back after the user scrolled away from the playhead", () => {
    expect(followPlayhead(view, 50, 50.02, 100)).toBe(view);
  });
  it("does not follow at very close zooms", () => {
    const close = { start: 10, end: 10.1 };
    expect(followPlayhead(close, 10.09, 10.11, 100)).toBe(close);
  });
});

describe("wheel and touch gestures", () => {
  it("one wheel notch zooms by 1.25, small pinch steps zoom proportionally", () => {
    expect(wheelZoomFactor(-120)).toBeCloseTo(1.25);
    expect(wheelZoomFactor(120)).toBeCloseTo(0.8);
    expect(wheelZoomFactor(-3, 1)).toBeCloseTo(1.25);
    expect(wheelZoomFactor(-1)).toBeCloseTo(Math.exp(0.01));
    expect(wheelZoomFactor(0)).toBe(1);
    expect(wheelZoomFactor(Number.NaN)).toBe(1);
  });

  it("a burst of wheel events applied to the latest view adds up (none are lost)", () => {
    let view: View = { start: 0, end: 3685.444 };
    for (let i = 0; i < 20; i++) view = zoomView(view, wheelZoomFactor(-120), 1800, 3685.444);
    expect(view.end - view.start).toBeCloseTo(3685.444 / 1.25 ** 20, 6);
  });

  it("pans by the wheel distance as a share of the width", () => {
    expect(wheelPanSeconds(100, 0, 1000, { start: 0, end: 20 })).toBeCloseTo(2);
    expect(wheelPanSeconds(3, 1, 1000, { start: 0, end: 20 })).toBeCloseTo(2);
  });

  it("two fingers moving together pan the view", () => {
    const start = { start: 40, end: 60 };
    const moved = pinchView(start, [400, 600], [300, 500], 1000, 100);
    expect(moved.start).toBeCloseTo(42);
    expect(moved.end).toBeCloseTo(62);
  });

  it("two fingers moving apart zoom in around the point between them", () => {
    const start = { start: 40, end: 60 };
    const zoomed = pinchView(start, [400, 600], [300, 700], 1000, 100);
    expect(zoomed.end - zoomed.start).toBeCloseTo(10);
    // 50 s was under the midpoint (x = 500) and still is.
    expect(timeToX(50, zoomed, 1000)).toBeCloseTo(500);
    // The times under each finger stay under them.
    expect(timeToX(48, zoomed, 1000)).toBeCloseTo(300);
    expect(timeToX(52, zoomed, 1000)).toBeCloseTo(700);
  });

  it("a pinch never leaves the file or passes the zoom limits", () => {
    const start = { start: 0, end: 100 };
    expect(pinchView(start, [100, 900], [450, 550], 1000, 100)).toEqual({ start: 0, end: 100 });
    const tight = pinchView({ start: 0, end: 0.01 }, [450, 550], [0, 1000], 1000, 100);
    expect(tight.end - tight.start).toBeCloseTo(MIN_VIEW_SECONDS);
  });
});
