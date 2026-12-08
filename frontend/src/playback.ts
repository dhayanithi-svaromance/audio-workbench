/**
 * Rules for playing a selection. Pure, so they hold however often the browser
 * lets the player check the position (animation frames, `timeupdate`, a timer).
 */
import type { Selection } from "./timeline";

/** Shorter selections are played once instead of looped (a loop this short is only a stream of seeks). */
export const MIN_LOOP_SECONDS = 0.05;

/** Starting closer than this to the selection end restarts from the selection start. */
const END_GUARD_SECONDS = 0.01;

export type BoundaryAction =
  /** Keep playing. `secondsToEnd` is how long until the selection end at normal speed, if one lies ahead. */
  | { kind: "continue"; secondsToEnd: number | null }
  /** The playhead reached the selection end with looping on: jump back to `seekTo`. */
  | { kind: "loop"; seekTo: number }
  /** The playhead reached the selection end: pause there. */
  | { kind: "stop"; seekTo: number };

/** Allowance for binary rounding: 0.15 - 0.1 is a hair under 0.05, and is still a 50 ms selection. */
const LENGTH_TOLERANCE_SECONDS = 1e-9;

export function canLoop(selection: Selection | null): boolean {
  return selection !== null && selection.end - selection.start >= MIN_LOOP_SECONDS - LENGTH_TOLERANCE_SECONDS;
}

/**
 * What to do at this moment of playback.
 *
 * `previousTime` is the last position seen (or the target of the last seek) and
 * `time` the position now. The selection end only acts when playback *crosses* it,
 * that is when the playhead was before the end and is now at or past it. So:
 * - a selection drawn behind the playhead does not stop playback;
 * - a seek to a point after the selection is honoured and plays on from there;
 * - a long gap between checks (a throttled background tab) is still caught.
 */
export function selectionBoundary(
  previousTime: number,
  time: number,
  selection: Selection | null,
  loop: boolean,
): BoundaryAction {
  if (!selection) return { kind: "continue", secondsToEnd: null };
  if (previousTime < selection.end && time >= selection.end) {
    return loop && canLoop(selection)
      ? { kind: "loop", seekTo: selection.start }
      : { kind: "stop", seekTo: selection.end };
  }
  return { kind: "continue", secondsToEnd: time < selection.end ? selection.end - time : null };
}

/** Where "Play" starts from: the playhead, or the selection start when the playhead is outside the selection. */
export function playStart(time: number, selection: Selection | null): number {
  if (!selection) return time;
  return time < selection.start || time >= selection.end - END_GUARD_SECONDS ? selection.start : time;
}
