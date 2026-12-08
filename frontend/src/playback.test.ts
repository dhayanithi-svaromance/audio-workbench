import { describe, expect, it } from "vitest";
import { canLoop, MIN_LOOP_SECONDS, playStart, selectionBoundary } from "./playback";

const sel = { start: 1, end: 2 };

describe("selection end", () => {
  it("does nothing without a selection", () => {
    expect(selectionBoundary(0, 5, null, true)).toEqual({ kind: "continue", secondsToEnd: null });
  });

  it("reports how long until the end so a timer can be set (no animation frame needed)", () => {
    const action = selectionBoundary(1.2, 1.25, sel, false);
    expect(action.kind).toBe("continue");
    expect(action.kind === "continue" && action.secondsToEnd).toBeCloseTo(0.75);
  });

  it("stops at the end when playback crosses it", () => {
    expect(selectionBoundary(1.99, 2.004, sel, false)).toEqual({ kind: "stop", seekTo: 2 });
    expect(selectionBoundary(1.99, 2, sel, false)).toEqual({ kind: "stop", seekTo: 2 });
  });

  it("loops back to the start when looping", () => {
    expect(selectionBoundary(1.99, 2.004, sel, true)).toEqual({ kind: "loop", seekTo: 1 });
  });

  it("still catches the end after a long gap between checks (throttled background tab)", () => {
    // Last seen at 1.2 s; the next check comes 3 s later, far past the end.
    expect(selectionBoundary(1.2, 4.2, sel, false)).toEqual({ kind: "stop", seekTo: 2 });
    expect(selectionBoundary(1.2, 4.2, sel, true)).toEqual({ kind: "loop", seekTo: 1 });
  });

  it("treats the end of the file as the end of a selection that reaches it", () => {
    expect(selectionBoundary(9.9, Infinity, { start: 8, end: 10 }, true)).toEqual({ kind: "loop", seekTo: 8 });
    expect(selectionBoundary(9.9, Infinity, null, true)).toEqual({ kind: "continue", secondsToEnd: null });
  });

  it("does not stop playback for a selection drawn behind the playhead", () => {
    // Playing at 7.2 s, a selection 2..4 s appears: the playhead never crosses its end.
    expect(selectionBoundary(7.19, 7.21, { start: 2, end: 4 }, false)).toEqual({ kind: "continue", secondsToEnd: null });
    // Not even with the first few pixels of a drag (2..2.17 s).
    expect(selectionBoundary(7.19, 7.21, { start: 2, end: 2.17 }, false).kind).toBe("continue");
  });

  it("honours a seek to after the selection (the seek target is the new 'before')", () => {
    // Selection 2..4, playing at 2.39; the user clicks at 8 s: previous becomes 8.
    expect(selectionBoundary(8, 8.016, { start: 2, end: 4 }, false)).toEqual({ kind: "continue", secondsToEnd: null });
  });

  it("confines again when playback enters the selection from before it", () => {
    const action = selectionBoundary(0.5, 0.52, sel, false);
    expect(action.kind === "continue" && action.secondsToEnd).toBeCloseTo(1.48);
    expect(selectionBoundary(1.999, 2.001, sel, false).kind).toBe("stop");
  });

  it("plays a selection too short to loop once instead of seeking continuously", () => {
    const tiny = { start: 7.498, end: 7.4989 };
    expect(canLoop(tiny)).toBe(false);
    expect(selectionBoundary(7.4985, 7.5, tiny, true)).toEqual({ kind: "stop", seekTo: 7.4989 });
    expect(canLoop({ start: 0, end: MIN_LOOP_SECONDS })).toBe(true);
    expect(canLoop(null)).toBe(false);
  });

  it("loops a selection of exactly the minimum length, whatever binary rounding does to the subtraction", () => {
    // 0.15 - 0.1 and 1.15 - 1.1 are both a hair under 0.05 in floating point.
    expect(0.15 - 0.1).toBeLessThan(MIN_LOOP_SECONDS);
    expect(canLoop({ start: 0.1, end: 0.15 })).toBe(true);
    expect(canLoop({ start: 1.1, end: 1.15 })).toBe(true);
    expect(canLoop({ start: 0.5, end: 0.55 })).toBe(true);
    expect(selectionBoundary(0.14, 0.151, { start: 0.1, end: 0.15 }, true)).toEqual({ kind: "loop", seekTo: 0.1 });
    // Clearly shorter is still refused.
    expect(canLoop({ start: 0.1, end: 0.1499 })).toBe(false);
    expect(canLoop({ start: 1.1, end: 1.149 })).toBe(false);
  });
});

describe("where Play starts", () => {
  it("continues from the playhead when there is no selection or it is inside one", () => {
    expect(playStart(3.3, null)).toBe(3.3);
    expect(playStart(1.5, sel)).toBe(1.5);
    expect(playStart(1, sel)).toBe(1);
  });
  it("starts from the selection start when the playhead is outside it or at its end", () => {
    expect(playStart(0.2, sel)).toBe(1);
    expect(playStart(2, sel)).toBe(1);
    expect(playStart(1.995, sel)).toBe(1);
    expect(playStart(7, sel)).toBe(1);
  });
});
