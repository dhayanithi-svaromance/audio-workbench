import { describe, expect, it } from "vitest";
import {
  decimalsForDuration,
  decimalsForSpan,
  formatDuration,
  formatInterval,
  formatBitrate,
  formatBytes,
  formatBytesShort,
  formatChannels,
  formatCount,
  formatSampleRate,
  formatSeconds,
  formatTime,
  MISSING,
} from "./format";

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

describe("unit boundaries and signs", () => {
  it("moves to the next unit when rounding reaches 1024", () => {
    expect(formatBytesShort(1048575)).toBe("1.00 MiB");
    expect(formatBytesShort(1073741823)).toBe("1.00 GiB");
    expect(formatBytesShort(1099511627775)).toBe("1.00 TiB");
    expect(formatBytesShort(1023)).toBe("1,023 bytes");
    expect(formatBytesShort(1024)).toBe("1.00 KiB");
    expect(formatBytesShort(1047552)).toBe("1023.0 KiB");
    expect(formatBytes(1048575)).toBe("1.00 MiB (1,048,575 bytes)");
  });
  it("keeps the largest unit for sizes beyond it", () => {
    expect(formatBytesShort(2 ** 60)).toBe("1048576.0 TiB");
  });
  it("uses the singular for one byte, sample or frame", () => {
    expect(formatBytesShort(1)).toBe("1 byte");
    expect(formatBytes(1)).toBe("1 byte");
    expect(formatBytesShort(0)).toBe("0 bytes");
    expect(formatCount(1, "sample")).toBe("1 sample");
    expect(formatCount(1024, "sample")).toBe("1,024 samples");
  });
  it("never prints a negative zero time", () => {
    expect(formatTime(-0.0001)).toBe("0:00.000");
    expect(formatTime(-0)).toBe("0:00.000");
    expect(formatTime(-0.0006)).toBe("-0:00.001");
    expect(formatTime(-75.5)).toBe("-1:15.500");
  });
  it("carries rounding through minutes and hours at any precision", () => {
    expect(formatTime(59.9995)).toBe("1:00.000");
    expect(formatTime(3599.9996)).toBe("1:00:00.000");
    expect(formatTime(59.5, 0)).toBe("1:00");
    expect(formatTime(3599.5, 0)).toBe("1:00:00");
    expect(formatTime(1e9)).toBe("277777:46:40.000");
    expect(formatTime(Number.POSITIVE_INFINITY)).toBe(MISSING);
  });
  it("formats with more decimals without floating-point artefacts", () => {
    expect(formatTime(7.4975, 4)).toBe("0:07.4975");
    expect(formatTime(1.0005, 4)).toBe("0:01.0005");
    expect(formatTime(0.00046, 6)).toBe("0:00.000460");
    expect(formatTime(3600.000005, 6)).toBe("1:00:00.000005");
  });
});

describe("precision for short spans", () => {
  it("keeps three decimals down to 100 ms, then adds what a short span needs", () => {
    expect(decimalsForSpan(12)).toBe(3);
    expect(decimalsForSpan(0.1)).toBe(3);
    expect(decimalsForSpan(0.05)).toBe(4);
    expect(decimalsForSpan(0.00046)).toBe(6);
    expect(decimalsForSpan(1e-12)).toBe(9);
    expect(decimalsForSpan(0)).toBe(3);
  });
  it("shows a sub-millisecond selection with a non-zero length and distinct edges", () => {
    // The reported case: about 0.46 ms selected at maximum zoom showed as 7.498 / 7.499 / 0:00.000.
    const selection = { start: 7.498123, end: 7.498583 };
    const decimals = decimalsForSpan(selection.end - selection.start);
    expect(formatSeconds(selection.start, decimals)).toBe("7.498123");
    expect(formatSeconds(selection.end, decimals)).toBe("7.498583");
    expect(formatTime(selection.end - selection.start, decimals)).toBe("0:00.000460");
  });
  it("gives a file shorter than 10 ms enough decimals that its length does not read as zero", () => {
    // The reported case: one frame at 44.1 kHz showed "0:00.000", like a file with no samples.
    const oneSample = 1 / 44100;
    expect(decimalsForDuration(oneSample)).toBe(7);
    expect(formatTime(oneSample, decimalsForDuration(oneSample))).toBe("0:00.0000227");
    expect(formatTime(1 / 768000, decimalsForDuration(1 / 768000))).toBe("0:00.00000130");
    expect(formatTime(0.002, decimalsForDuration(0.002))).toBe("0:00.00200");
    // Ordinary files keep milliseconds, and nothing to measure keeps the default.
    expect(decimalsForDuration(0.01)).toBe(3);
    expect(decimalsForDuration(20)).toBe(3);
    expect(decimalsForDuration(0)).toBe(3);
    expect(decimalsForDuration(null)).toBe(3);
    expect(decimalsForDuration(Number.NaN)).toBe(3);
  });
  it("formats a duration, and a position inside a file, with the decimals that file needs", () => {
    expect(formatDuration(20)).toBe("0:20.000");
    expect(formatDuration(1 / 44100)).toBe("0:00.0000227");
    expect(formatDuration(0)).toBe("0:00.000");
    expect(formatDuration(null)).toBe(MISSING);
    // A position in a one-sample file is shown as finely as the file's length.
    expect(formatDuration(0, 1 / 44100)).toBe("0:00.0000000");
    expect(formatDuration(0.00001, 1 / 44100)).toBe("0:00.0000100");
    expect(formatDuration(3.5, 20)).toBe("0:03.500");
  });
  it("prints the time one waveform column covers in a unit that does not round it to zero", () => {
    expect(formatInterval(512 / 44100)).toBe("11.61 ms");
    expect(formatInterval(0.001)).toBe("1.00 ms");
    expect(formatInterval(1 / 44100)).toBe("22.7 µs");
    // The reported case: one sample at 768 kHz showed "(0.00 ms)".
    expect(formatInterval(1 / 768000)).toBe("1.3 µs");
    expect(formatInterval(16 / 44100)).toBe("363 µs");
    expect(formatInterval(1 / 2e9)).toBe("0.5 ns");
    expect(formatInterval(0)).toBe("0 ms");
    expect(formatInterval(null)).toBe(MISSING);
    expect(formatInterval(Number.NaN)).toBe(MISSING);
  });
  it("formats plain seconds without a negative zero", () => {
    expect(formatSeconds(2)).toBe("2.000");
    expect(formatSeconds(-0.0001)).toBe("0.000");
  });
});
