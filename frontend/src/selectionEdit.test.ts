import { describe, expect, it } from "vitest";
import { editSelectionEdge, parseSeconds } from "./selectionEdit";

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
