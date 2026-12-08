import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { openedFile } from "../testing/fixtures";
import { FileView } from "./FileView";

/**
 * The view as first drawn, before the decode has answered. (Effects do not run
 * here, so nothing is requested; what the view shows afterwards is decided by
 * durationSummary and playableUrl, which have their own tests.)
 */
const html = (file = openedFile("a"), active = true) => renderToStaticMarkup(createElement(FileView, { file, tab: "overview", active }));
const cell = (markup: string, label: string) => new RegExp(`<dt>${label.replace(/[()…]/g, "\\$&")}</dt><dd>([^<]*)</dd>`).exec(markup)?.[1];

describe("the file header while the decode is pending", () => {
  it("never shows the container's duration as plain fact", () => {
    // The reported case: the header read "Duration 0:20.000" from the container while the decode was running.
    const markup = html();
    expect(markup).not.toContain("<dt>Duration</dt>");
    expect(cell(markup, "Duration (container, unverified)")).toBe("0:20.000");
    expect(markup).toContain("Decoding audio for the waveform…");
  });

  it("shows no figure at all when the container declares no duration", () => {
    const markup = html(openedFile("a", { containerSeconds: null }));
    expect(cell(markup, "Duration (measuring…)")).toBe("—");
    expect(markup).not.toContain("<dt>Duration</dt>");
  });

  it("shows no duration for a file without an audio stream, whatever its container says", () => {
    const markup = html(openedFile("a", { streams: [] }));
    expect(cell(markup, "Duration")).toBe("—");
    expect(cell(markup, "Codec")).toBe("—");
    expect(markup).not.toContain("0:20.000");
  });

  it("labels the bitrate as declared", () => {
    const markup = html();
    expect(cell(markup, "Bitrate (declared)")).toBe("706 kb/s");
    expect(markup).not.toContain("<dt>Bitrate</dt>");
  });

  it("draws no waveform, transport or time axis before there are decoded samples", () => {
    const markup = html();
    expect(markup).not.toContain("<canvas");
    expect(markup).not.toContain('class="transport"');
    expect(markup).not.toContain('class="selection-row"');
  });

  it("stays in the page but hidden while another file is shown", () => {
    expect(html(openedFile("a"), false)).toMatch(/^<article class="file-view" aria-label="a\.wav" hidden="">/);
    expect(html(openedFile("a"), true)).toMatch(/^<article class="file-view" aria-label="a\.wav">/);
  });
});
