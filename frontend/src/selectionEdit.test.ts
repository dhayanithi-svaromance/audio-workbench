import { describe, expect, it } from "vitest";
import { commitSelectionDrafts, editSelectionEdge, NO_DRAFTS, parseSeconds } from "./selectionEdit";

const D = 20; // file length in seconds

describe("typing a selection edge", () => {
  it("applies a multi-digit value as typed (2..8, End <- 15 gives 2..15, not 1..20)", () => {
    expect(editSelectionEdge({ start: 2, end: 8 }, "end", "15", D)).toEqual({
      status: "ok",
      selection: { start: 2, end: 15 },
    });
    expect(editSelectionEdge({ start: 2, end: 8 }, "end", "12", D)).toEqual({
      status: "ok",
      selection: { start: 2, end: 12 },
    });
  });

  it("ignores an empty field instead of reading it as 0", () => {
    expect(editSelectionEdge({ start: 2, end: 8 }, "end", "", D)).toEqual({ status: "unchanged" });
    expect(editSelectionEdge({ start: 2, end: 8 }, "start", "   ", D)).toEqual({ status: "unchanged" });
    expect(editSelectionEdge(null, "start", "", D)).toEqual({ status: "unchanged" });
  });

  it("never swaps the edges: an end before the start is refused with a reason", () => {
    const result = editSelectionEdge({ start: 2, end: 8 }, "end", "1", D);
    expect(result).toEqual({ status: "invalid", message: "End must be after Start (2.000 s)." });
    const other = editSelectionEdge({ start: 2, end: 8 }, "start", "9", D);
    expect(other).toEqual({ status: "invalid", message: "Start must be before End (8.000 s)." });
    expect(editSelectionEdge({ start: 2, end: 8 }, "start", "8", D).status).toBe("invalid");
  });

  it("limits a value past the end of the file and says so", () => {
    expect(editSelectionEdge({ start: 0.25, end: 8 }, "end", "99", D)).toEqual({
      status: "ok",
      selection: { start: 0.25, end: 20 },
      note: "End was limited to the length of the file (20.000 s).",
    });
  });

  it("does not clear the selection when Start is typed beyond the file", () => {
    const result = editSelectionEdge({ start: 0.25, end: 20 }, "start", "25", D);
    expect(result.status).toBe("invalid");
  });

  it("does not drop the sign of a negative value (-3 is not 3)", () => {
    expect(editSelectionEdge({ start: 5, end: 10 }, "start", "-3", D)).toEqual({
      status: "ok",
      selection: { start: 0, end: 10 },
      note: "Start was set to 0, the start of the file.",
    });
    expect(editSelectionEdge({ start: 5, end: 10 }, "end", "-3", D).status).toBe("invalid");
  });

  it("starts a selection from one typed edge and the file's other end", () => {
    expect(editSelectionEdge(null, "end", "15", D)).toEqual({ status: "ok", selection: { start: 0, end: 15 } });
    expect(editSelectionEdge(null, "start", "2", D)).toEqual({ status: "ok", selection: { start: 2, end: 20 } });
    expect(editSelectionEdge(null, "start", "20", D)).toEqual({
      status: "invalid",
      message: "Start must be before the end of the file (20.000 s).",
    });
    expect(editSelectionEdge(null, "end", "0", D)).toEqual({
      status: "invalid",
      message: "End must be after 0, the start of the file.",
    });
  });

  it("keeps the full precision that was typed", () => {
    expect(editSelectionEdge({ start: 7, end: 8 }, "start", "7.4981234", D)).toEqual({
      status: "ok",
      selection: { start: 7.4981234, end: 8 },
    });
    expect(editSelectionEdge(null, "end", "1e1", D)).toEqual({ status: "ok", selection: { start: 0, end: 10 } });
  });

  it("refuses text that is not a number", () => {
    for (const text of ["abc", "1,5", "1.2.3", "--1", "Infinity", "0x10", "1e"]) {
      expect(editSelectionEdge({ start: 2, end: 8 }, "end", text, D)).toEqual({
        status: "invalid",
        message: "Enter a time in seconds, for example 12.5.",
      });
    }
  });

  it("refuses edits on a file with no duration", () => {
    expect(editSelectionEdge(null, "end", "1", 0).status).toBe("invalid");
  });
});

describe("parseSeconds", () => {
  it("reads plain decimal numbers only", () => {
    expect(parseSeconds(" 12.5 ")).toBe(12.5);
    expect(parseSeconds(".5")).toBe(0.5);
    expect(parseSeconds("5.")).toBe(5);
    expect(parseSeconds("-3")).toBe(-3);
    expect(parseSeconds("")).toBeNull();
    expect(parseSeconds("1e999")).toBeNull();
  });
});

describe("committing typed fields", () => {
  it("applies a Start that was refused once the End that made it wrong has been typed (2..8, Start 9, End 12 gives 9..12)", () => {
    const original = { start: 2, end: 8 };
    // Start = 9 is refused against End = 8 and stays in its field as typed.
    const first = commitSelectionDrafts(original, { start: "9", end: null }, "start", D);
    expect(first.selection).toBe(original);
    expect(first.drafts).toEqual({ start: "9", end: null });
    expect(first.message).toEqual({ kind: "error", edge: "start", text: "Start must be before End (8.000 s)." });
    // End = 12 is then committed: both typed values now fit, so both are applied.
    const second = commitSelectionDrafts(first.selection, { ...first.drafts, end: "12" }, "end", D);
    expect(second.selection).toEqual({ start: 9, end: 12 });
    expect(second.drafts).toEqual(NO_DRAFTS);
    expect(second.message).toBeNull();
  });

  it("does the same in the other order (2..8, End 1 refused, Start 0.5 gives 0.5..1)", () => {
    const first = commitSelectionDrafts({ start: 2, end: 8 }, { start: null, end: "1" }, "end", D);
    expect(first.message?.edge).toBe("end");
    const second = commitSelectionDrafts(first.selection, { start: "0.5", end: "1" }, "start", D);
    expect(second.selection).toEqual({ start: 0.5, end: 1 });
    expect(second.drafts).toEqual(NO_DRAFTS);
  });

  it("keeps a refused value and its error when it still does not fit, instead of dropping it silently", () => {
    const result = commitSelectionDrafts({ start: 2, end: 8 }, { start: "9", end: "8.5" }, "end", D);
    expect(result.selection).toEqual({ start: 2, end: 8.5 });
    expect(result.drafts).toEqual({ start: "9", end: null });
    expect(result.message).toEqual({ kind: "error", edge: "start", text: "Start must be before End (8.500 s)." });
  });

  it("leaves the other field's refused value alone when this one is refused too", () => {
    const original = { start: 2, end: 8 };
    const drafts = { start: "9", end: "1" };
    const result = commitSelectionDrafts(original, drafts, "end", D);
    expect(result.selection).toBe(original);
    expect(result.drafts).toEqual(drafts);
    expect(result.message).toEqual({ kind: "error", edge: "end", text: "End must be after Start (2.000 s)." });
  });

  it("applies a single field as before, with a note when the value was limited to the file", () => {
    expect(commitSelectionDrafts({ start: 2, end: 8 }, { start: null, end: "15" }, "end", D)).toEqual({
      selection: { start: 2, end: 15 },
      drafts: NO_DRAFTS,
      message: null,
    });
    const limited = commitSelectionDrafts({ start: 2, end: 8 }, { start: null, end: "99" }, "end", D);
    expect(limited.selection).toEqual({ start: 2, end: 20 });
    expect(limited.message).toEqual({ kind: "note", edge: "end", text: "End was limited to the length of the file (20.000 s)." });
    // With no selection yet, the other edge is the start or end of the file.
    expect(commitSelectionDrafts(null, { start: "9", end: null }, "start", D).selection).toEqual({ start: 9, end: 20 });
  });

  it("changes nothing when the field holds no typed value, and clears an emptied field", () => {
    const original = { start: 2, end: 8 };
    const untouched = commitSelectionDrafts(original, NO_DRAFTS, "start", D);
    expect(untouched.selection).toBe(original);
    expect(untouched.drafts).toBe(NO_DRAFTS);
    const emptied = commitSelectionDrafts(original, { start: "  ", end: null }, "start", D);
    expect(emptied.selection).toBe(original);
    expect(emptied.drafts).toEqual(NO_DRAFTS);
    expect(emptied.message).toBeNull();
  });

  it("reports text that is not a number without touching the selection", () => {
    const original = { start: 2, end: 8 };
    const result = commitSelectionDrafts(original, { start: "abc", end: null }, "start", D);
    expect(result.selection).toBe(original);
    expect(result.drafts).toEqual({ start: "abc", end: null });
    expect(result.message?.kind).toBe("error");
  });
});
