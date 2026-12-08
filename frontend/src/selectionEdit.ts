/**
 * Editing a selection edge by typing. Pure, so the rules can be tested without a
 * browser: a typed value is only applied when the user commits it (Enter or leaving
 * the field), it is never moved into the other field, and anything that cannot be
 * applied is reported in words instead of being silently "corrected".
 */
import { formatSeconds } from "./format";
import { clamp, type Selection } from "./timeline";

export type SelectionEdge = "start" | "end";

export type SelectionEdit =
  /** Nothing was typed: keep the selection as it is. */
  | { status: "unchanged" }
  /** The edit was applied. `note` says so when the typed value had to be limited to the file. */
  | { status: "ok"; selection: Selection; note?: string }
  /** The edit was refused; the selection is unchanged and `message` says why. */
  | { status: "invalid"; message: string };

const NUMBER = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;

/** Parse typed seconds; null when the text is not a plain number. */
export function parseSeconds(text: string): number | null {
  const trimmed = text.trim();
  if (!NUMBER.test(trimmed)) return null;
  const value = Number(trimmed);
  return Number.isFinite(value) ? value : null;
}

/**
 * Apply a typed value to one edge of the selection.
 *
 * With no selection yet, the other edge is the start or end of the file. A value
 * outside the file is limited to it (with a note). A start at or after the end, or
 * an end at or before the start, is refused: edges are never swapped.
 */
export function editSelectionEdge(
  selection: Selection | null,
  edge: SelectionEdge,
  text: string,
  duration: number,
): SelectionEdit {
  if (text.trim() === "") return { status: "unchanged" };
  const typed = parseSeconds(text);
  if (typed === null) return { status: "invalid", message: "Enter a time in seconds, for example 12.5." };
  if (!(duration > 0)) return { status: "invalid", message: "This file has no audio to select." };

  const base = selection ?? { start: 0, end: duration };
  const value = clamp(typed, 0, duration);
  const fileEnd = `${formatSeconds(duration)} s`;
  let note: string | undefined;
  if (typed < 0) note = `${edge === "start" ? "Start" : "End"} was set to 0, the start of the file.`;
  if (typed > duration) note = `${edge === "start" ? "Start" : "End"} was limited to the length of the file (${fileEnd}).`;

  if (edge === "start") {
    if (value >= base.end) {
      const limit = selection ? `End (${formatSeconds(base.end)} s)` : `the end of the file (${fileEnd})`;
      return { status: "invalid", message: `Start must be before ${limit}.` };
    }
    return { status: "ok", selection: { start: value, end: base.end }, ...(note ? { note } : {}) };
  }
  if (value <= base.start) {
    const limit = selection ? `Start (${formatSeconds(base.start)} s)` : "0, the start of the file";
    return { status: "invalid", message: `End must be after ${limit}.` };
  }
  return { status: "ok", selection: { start: base.start, end: value }, ...(note ? { note } : {}) };
}
