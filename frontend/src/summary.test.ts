import { describe, expect, it } from "vitest";
import { durationSummary, playableUrl } from "./summary";

describe("header duration", () => {
  it("labels the container figure as unverified while the decode is pending", () => {
    // The reported case: an MP3 without a Xing header whose container says 926.28 s.
    expect(durationSummary("pending", null, 926.28)).toEqual({
      label: "Duration (container, unverified)",
      seconds: 926.28,
    });
  });
  it("shows the decoded length, labelled as such, once it exists", () => {
    expect(durationSummary("done", 300.042, 926.28)).toEqual({ label: "Duration (decoded)", seconds: 300.042 });
    expect(durationSummary("done", 0, 0)).toEqual({ label: "Duration (decoded)", seconds: 0 });
  });
  it("keeps the container figure labelled when the decode failed", () => {
    expect(durationSummary("failed", null, 12.5)).toEqual({ label: "Duration (container, unverified)", seconds: 12.5 });
  });
  it("shows no duration for a file without an audio stream", () => {
    expect(durationSummary("none", null, 0.2)).toEqual({ label: "Duration", seconds: null });
  });
  it("shows nothing rather than a guess when the container declares no duration", () => {
    expect(durationSummary("pending", null, null)).toEqual({ label: "Duration (measuring…)", seconds: null });
    expect(durationSummary("failed", null, null)).toEqual({ label: "Duration", seconds: null });
  });
});

describe("when audio is requested", () => {
  const url = "/api/files/a/playback";
  it("only for a file with decoded samples whose view is shown", () => {
    expect(playableUrl(true, true, url)).toBe(url);
  });
  it("never for a file without decoded samples: there is nothing to play and no proxy to build", () => {
    // The reported case: a zero-sample file still requested its playback proxy.
    expect(playableUrl(true, false, url)).toBeNull();
  });
  it("not while the view is hidden behind another file", () => {
    expect(playableUrl(false, true, url)).toBeNull();
    expect(playableUrl(false, false, url)).toBeNull();
  });
});
