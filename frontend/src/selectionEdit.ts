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

/** What is typed in each field and not yet applied; null when the field shows the selection itself. */
export type SelectionDrafts = Record<SelectionEdge, string | null>;

export const NO_DRAFTS: SelectionDrafts = { start: null, end: null };

/** A message about one field: why its value was refused, or how it was limited. */
export interface DraftMessage {
  kind: "error" | "note";
  edge: SelectionEdge;
  text: string;
}

export interface DraftCommit {
  /** The selection afterwards: the very same object when nothing was applied. */
  selection: Selection | null;
  /** What is still typed and not applied. A refused value stays in its field. */
  drafts: SelectionDrafts;
  message: DraftMessage | null;
}

/**
 * Commit what is typed in the `edge` field (Enter, or leaving the field).
 *
 * A refused value stays in its field as typed. When the other field still holds a
 * value that was refused earlier, it is tried again against the new selection: a
 * Start of 9 refused against an End of 8 is applied once End becomes 12, so typing
 * Start and then End gives the region that was typed. If it still cannot be applied
 * it stays in its field with its error, so the page never shows a region the user
 * did not type without saying so.
 */
export function commitSelectionDrafts(
  selection: Selection | null,
  drafts: SelectionDrafts,
  edge: SelectionEdge,
  duration: number,
): DraftCommit {
  if (drafts[edge] === null) return { selection, drafts, message: null };
  const other: SelectionEdge = edge === "start" ? "end" : "start";
  const remaining: SelectionDrafts = { ...drafts };
  let current = selection;
  let note: DraftMessage | null = null;

  /** Apply one field's draft to `current`; returns the reason when it is refused. */
  const apply = (which: SelectionEdge): string | null => {
    const result = editSelectionEdge(current, which, remaining[which] ?? "", duration);
    if (result.status === "invalid") return result.message;
    remaining[which] = null;
    if (result.status === "ok") {
      current = result.selection;
      if (result.note && note === null) note = { kind: "note", edge: which, text: result.note };
    }
    return null;
  };

  const refused = apply(edge);
  if (refused !== null) return { selection, drafts, message: { kind: "error", edge, text: refused } };
  if (remaining[other] !== null) {
    const stillRefused = apply(other);
    if (stillRefused !== null) {
      return { selection: current, drafts: remaining, message: { kind: "error", edge: other, text: stillRefused } };
    }
  }
  return { selection: current, drafts: remaining, message: note };
}

/** What the Start/End fields hold beyond the selection itself. */
export interface SelectionEditing {
  drafts: SelectionDrafts;
  message: DraftMessage | null;
}

export const NOT_EDITING: SelectionEditing = { drafts: NO_DRAFTS, message: null };

/** A keystroke: the text stays in its field. The selection is not involved until the field is committed. */
export function typeDraft(editing: SelectionEditing, edge: SelectionEdge, text: string): SelectionEditing {
  return { ...editing, drafts: { ...editing.drafts, [edge]: text } };
}

/** Escape: the field shows the selection again; a message about the other field stays. */
export function revertDraft(editing: SelectionEditing, edge: SelectionEdge): SelectionEditing {
  return {
    drafts: { ...editing.drafts, [edge]: null },
    message: editing.message && editing.message.edge !== edge ? editing.message : null,
  };
}
