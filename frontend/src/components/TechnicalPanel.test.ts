import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { DecodeState } from "../summary";
import { byType, elements, textOf } from "../testing/elements";
import { openedFile, waveformEnvelope } from "../testing/fixtures";
import { TechnicalPanel } from "./TechnicalPanel";

const file = openedFile("a");
const panel = (decodeState: DecodeState, frames: number | null = null) =>
  TechnicalPanel({ file, waveform: frames === null ? null : waveformEnvelope("a", frames), decodeState });
const exportButton = (decodeState: DecodeState, frames: number | null = null) => {
  const button = byType(elements(panel(decodeState, frames)), "button").find((b) => textOf(b).startsWith("Export technical report"));
  if (!button) throw new Error("no export button");
  return button;
};

describe("exporting the technical report", () => {
  it("is not offered while the decode check is still running, so the file is never half a report", () => {
    // The reported case: an export taken during the decode silently lacked the decode result.
    expect(exportButton("pending").props.disabled).toBe(true);
    expect(textOf(panel("pending"))).toContain("The export is available when the decode check has finished");
  });

  it("is offered once the decode has finished, failed, or does not apply, and says what the file will hold", () => {
    expect(exportButton("done", 882000).props.disabled).toBe(false);
    expect(textOf(panel("done", 882000))).toContain("The export holds two results: the header inspection and the full decode check.");
    expect(exportButton("failed").props.disabled).toBe(false);
    expect(textOf(panel("failed"))).toContain("so the export holds the header inspection only");
    expect(exportButton("none").props.disabled).toBe(false);
    expect(textOf(panel("none"))).toContain("there is no audio stream to decode");
  });

  it("treats a missing decode state as what the decode result implies", () => {
    expect(byType(elements(TechnicalPanel({ file, waveform: null })), "button")[0]?.props.disabled).toBe(true);
    expect(byType(elements(TechnicalPanel({ file, waveform: waveformEnvelope("a", 10) })), "button")[0]?.props.disabled).toBe(false);
  });
});

describe("durations in the technical panel", () => {
  const html = (decodeState: DecodeState, frames: number | null = null) =>
    renderToStaticMarkup(createElement(TechnicalPanel, { file, waveform: frames === null ? null : waveformEnvelope("a", frames), decodeState }));

  it("labels each duration by where it comes from and never shows a decoded one before the decode", () => {
    const pending = html("pending");
    expect(pending).toContain('<th scope="row">Duration (container)</th><td>0:20.000 (20.000000 s)</td>');
    expect(pending).toContain('<th scope="row">Duration (decoded)</th><td>Decoding…</td>');
    expect(html("failed")).toContain('<th scope="row">Duration (decoded)</th><td>—</td>');
    expect(html("done", 882000)).toContain('<th scope="row">Duration (decoded)</th><td>0:20.000 (20.000000 s) — 882,000 frames</td>');
  });

  it("does not show the length of a one-sample file as zero", () => {
    expect(html("done", 1)).toContain('<th scope="row">Duration (decoded)</th><td>0:00.0000227 (0.0000227 s) — 1 frame</td>');
  });

  it("says the bitrate is the declared one", () => {
    expect(html("done", 882000)).toContain('<th scope="row">Bitrate (declared)</th>');
  });
});
