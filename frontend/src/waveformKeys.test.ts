import { describe, expect, it } from "vitest";
import { waveformKeyAction } from "./waveformKeys";

const view = { start: 10, end: 20 };
const D = 60;
const act = (key: string, modifiers: object = {}, playhead = 15) => waveformKeyAction({ key, ...modifiers }, view, D, playhead);

describe("keys on the waveform", () => {
  it("leaves every combination with Ctrl, ⌘ or Alt to the browser", () => {
    // The reported case: Ctrl + Plus zoomed the waveform and blocked the browser's page zoom.
    for (const key of ["+", "=", "-", "ArrowLeft", "ArrowRight", "Home", "End", " ", "Enter", "Escape", "PageUp"]) {
      expect(act(key, { ctrlKey: true })).toBeNull();
      expect(act(key, { metaKey: true })).toBeNull();
      expect(act(key, { altKey: true })).toBeNull();
      expect(act(key, { ctrlKey: true, shiftKey: true })).toBeNull();
      expect(act(key)).not.toBeNull();
    }
  });

  it("steps the playhead with the arrow keys, further with Shift", () => {
    expect(act("ArrowRight")).toEqual({ kind: "seek", time: 15.2 });
    expect(act("ArrowLeft")).toEqual({ kind: "seek", time: 14.8 });
    expect(act("ArrowRight", { shiftKey: true })).toEqual({ kind: "seek", time: 16 });
    expect(act("ArrowLeft", { shiftKey: true })).toEqual({ kind: "seek", time: 14 });
  });

  it("supports the standard slider keys: Up and Down, Page Up and Page Down, Home and End", () => {
    expect(act("ArrowUp")).toEqual(act("ArrowRight"));
    expect(act("ArrowDown")).toEqual(act("ArrowLeft"));
    expect(act("PageUp")).toEqual({ kind: "seek", time: 17 });
    expect(act("PageDown")).toEqual({ kind: "seek", time: 13 });
    expect(act("Home")).toEqual({ kind: "seek", time: 0 });
    expect(act("End")).toEqual({ kind: "seek", time: 60 });
  });

  it("never seeks outside the file", () => {
    expect(act("ArrowLeft", {}, 0.05)).toEqual({ kind: "seek", time: 0 });
    expect(act("PageUp", {}, 59.5)).toEqual({ kind: "seek", time: 60 });
    expect(waveformKeyAction({ key: "End" }, { start: 0, end: 0 }, 0, 0)).toEqual({ kind: "seek", time: 0 });
  });

  it("plays or pauses, zooms and clears the selection", () => {
    expect(act(" ")).toEqual({ kind: "toggle" });
    expect(act("Enter")).toEqual({ kind: "toggle" });
    expect(act("+")).toEqual({ kind: "zoom", factor: 1.5 });
    expect(act("=")).toEqual({ kind: "zoom", factor: 1.5 });
    expect(act("-")).toEqual({ kind: "zoom", factor: 1 / 1.5 });
    expect(act("Escape")).toEqual({ kind: "clearSelection" });
  });

  it("ignores every other key, so typing and Tab still work", () => {
    for (const key of ["Tab", "a", "1", "F5", "Shift", "Backspace"]) expect(act(key)).toBeNull();
  });
});
