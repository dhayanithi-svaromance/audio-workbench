import { describe, expect, it } from "vitest";
import { formatBitrate, formatBytes, formatChannels, formatSampleRate, formatTime, MISSING } from "./format";

describe("formatBytes", () => {
  it("always includes the exact byte count", () => {
    expect(formatBytes(512)).toBe("512 bytes");
    expect(formatBytes(1536)).toBe("1.50 KiB (1,536 bytes)");
    expect(formatBytes(529302)).toBe("516.9 KiB (529,302 bytes)");
    expect(formatBytes(3 * 1024 ** 3)).toBe("3.00 GiB (3,221,225,472 bytes)");
  });
  it("shows missing values as a dash", () => {
    expect(formatBytes(null)).toBe(MISSING);
  });
});

describe("formatTime", () => {
  it("formats minutes, seconds and milliseconds", () => {
    expect(formatTime(0)).toBe("0:00.000");
    expect(formatTime(2.037551)).toBe("0:02.038");
    expect(formatTime(75.5)).toBe("1:15.500");
    expect(formatTime(3725.25)).toBe("1:02:05.250");
  });
  it("carries rounding into the next unit", () => {
    expect(formatTime(59.9996)).toBe("1:00.000");
  });
  it("handles missing and non-finite values", () => {
    expect(formatTime(null)).toBe(MISSING);
    expect(formatTime(Number.NaN)).toBe(MISSING);
  });
});

describe("other formatters", () => {
  it("formats sample rate, bitrate and channels with units", () => {
    expect(formatSampleRate(44100)).toBe("44,100 Hz");
    expect(formatBitrate(192000)).toBe("192 kb/s");
    expect(formatBitrate(64500)).toBe("64.5 kb/s");
    expect(formatChannels(2, "stereo")).toBe("2 (stereo)");
    expect(formatChannels(6, null)).toBe("6 (layout not declared)");
    expect(formatSampleRate(null)).toBe(MISSING);
  });
});
