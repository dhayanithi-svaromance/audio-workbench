import { describe, expect, it } from "vitest";
import fixtures from "./spectrogram.fixtures.json";
import {
  buildLut,
  cellAt,
  codeToDb,
  defaultNFft,
  N_FFT_CHOICES,
  formatFrequency,
  formatLevel,
  frequencyTicks,
  frequencyToY,
  magma,
  paintTile,
  rowBins,
  rowEdges,
  tileMatches,
  tileRequest,
  tileSpan,
  yToFrequency,
  type FrequencyScale,
  type TileMeta,
  formatBand,
  AUTO_RECOVERIES,
  RecoveryBudget,
  isDecodeGone,
} from "./spectrogram";

const meta: TileMeta = {
  n_fft: 2048,
  hop: 512,
  channel: "max",
  sample_rate_hz: 48000,
  decoded_frames: 96000,
  first_sample: 8192,
  samples_per_column: 2048,
  frames_per_column: 4,
  columns: 10,
  rows: 4,
  scale: "linear",
  fmin_hz: 0,
  fmax_hz: 24000,
  level: 1,
};

describe("level codes", () => {
  it("decodes codes exactly as the engine encodes them", () => {
    expect(codeToDb(241)).toBe(0);
    expect(codeToDb(1)).toBe(-150);
    expect(codeToDb(255)).toBe(8.75);
    expect(codeToDb(231)).toBe(-6.25);
    expect(codeToDb(0)).toBeNull();
  });

  it("never prints a number for the floor or the ceiling", () => {
    expect(formatLevel(0)).toBe("below −150 dBFS");
    expect(formatLevel(255)).toBe("+8.4 dBFS or more"); // round(16 log10 P) + 241 = 255 from +8.4375 dBFS up
    expect(formatLevel(241)).toBe("0.0 dBFS");
    expect(formatLevel(231)).toBe("−6.3 dBFS");
    expect(formatLevel(244)).toBe("+1.9 dBFS");
  });
});

describe("row to bin mapping", () => {
  it("matches the Python engine on shared cases", () => {
    for (const c of fixtures.rowBins) {
      const [nFft, sr, rows, scale, fmin, fmax] = c.args as [number, number, number, FrequencyScale, number, number];
      const { lo, hi } = rowBins(nFft, sr, rows, scale, fmin, fmax);
      expect(Array.from(lo)).toEqual(c.lo);
      expect(Array.from(hi)).toEqual(c.hi);
    }
  });

  it("gives the same default transform size as the service", () => {
    for (const [sr, n] of Object.entries(fixtures.defaultNFft)) expect(defaultNFft(Number(sr))).toBe(n);
  });

  it("has edges that start at fmin and end at fmax", () => {
    const e = rowEdges(400, "log", 20, 24000);
    expect(e[0]).toBe(20);
    expect(e[400]).toBeCloseTo(24000, 6);
    expect(rowEdges(4, "linear", 0, 24000)).toEqual(new Float64Array([0, 6000, 12000, 18000, 24000]));
  });
});

describe("axis", () => {
  it("maps frequency to y and back on both scales", () => {
    for (const scale of ["log", "linear"] as const) {
      const fmin = scale === "log" ? 20 : 0;
      expect(frequencyToY(24000, 300, scale, fmin, 24000)).toBeCloseTo(0, 9);
      expect(frequencyToY(fmin, 300, scale, fmin, 24000)).toBeCloseTo(300, 9);
      for (const f of [50, 440, 1000, 12345]) {
        expect(yToFrequency(frequencyToY(f, 300, scale, fmin, 24000), 300, scale, fmin, 24000)).toBeCloseTo(f, 6);
      }
    }
  });

  it("chooses readable, non-overlapping ticks", () => {
    const log = frequencyTicks(300, "log", 20, 24000);
    expect(log).toContain(100);
    expect(log).toContain(1000);
    expect(log).toContain(10000);
    const ys = log.map((f) => frequencyToY(f, 300, "log", 20, 24000));
    for (let i = 1; i < ys.length; i++) expect((ys[i - 1] as number) - (ys[i] as number)).toBeGreaterThanOrEqual(22);
    const lin = frequencyTicks(300, "linear", 0, 24000);
    expect(lin.every((f) => f % 2000 === 0)).toBe(true);
    expect(frequencyTicks(10, "log", 20, 24000).length).toBeLessThanOrEqual(1); // no room for more than one label
  });

  it("formats frequencies", () => {
    expect(formatFrequency(440)).toBe("440 Hz");
    expect(formatFrequency(23.4375)).toBe("23.4 Hz");
    expect(formatFrequency(1000)).toBe("1 kHz");
    expect(formatFrequency(1007.8)).toBe("1.01 kHz");
    expect(formatFrequency(12345)).toBe("12.3 kHz");
  });
});

describe("tiles", () => {
  it("requests whole samples inside the file", () => {
    expect(tileRequest(0.5, 1.5, 48000, 96000, 800.7, 4096)).toEqual({ start_sample: 24000, end_sample: 72000, max_columns: 800 });
    expect(tileRequest(-1, 99, 48000, 96000, 9000, 4096)).toEqual({ start_sample: 0, end_sample: 96000, max_columns: 4096 });
    expect(tileRequest(3, 4, 48000, 96000, 800, 4096)).toBeNull();
    expect(tileRequest(0, 1, 48000, 96000, 0, 4096)).toBeNull();
  });

  it("reports the time span of its columns", () => {
    expect(tileSpan(meta)).toEqual({ start: 8192 / 48000, end: (8192 + 10 * 2048) / 48000 });
  });

  it("describes the cell under the pointer", () => {
    const data = new Uint8Array(40).map((_, i) => i);
    const t = (8192 + 3 * 2048 + 5) / 48000;
    const cell = cellAt(meta, data, t, 13000);
    expect(cell).not.toBeNull();
    expect(cell?.column).toBe(3);
    expect(cell?.row).toBe(1); // band 2 of 4 (12-18 kHz), counted from the top
    expect(cell?.code).toBe(13);
    expect(cell?.bandLowHz).toBe(12000);
    expect(cell?.bandHighHz).toBe(18000);
    expect(cell?.startSeconds).toBeCloseTo((8192 + 3 * 2048) / 48000, 12);
    expect(cell?.endSeconds).toBeCloseTo((8192 + 4 * 2048) / 48000, 12);
    expect(cell?.frames).toBe(4);
    expect(cell?.bins).toBe(256);
    expect(cellAt(meta, data, 0, 13000)).toBeNull(); // before the tile
    expect(cellAt(meta, data, 5, 13000)).toBeNull(); // after the tile
    expect(cellAt(meta, data, t, 30000)).toBeNull(); // above the axis
    expect(cellAt(meta, data, t, 24000)?.row).toBe(0);
  });

  it("clips the last column to the end of the file", () => {
    const m = { ...meta, first_sample: 92160, columns: 2 };
    const cell = cellAt(m, new Uint8Array(8), 95999 / 48000, 100);
    expect(cell?.column).toBe(1);
    expect(cell?.endSeconds).toBe(2);
    expect(cell?.frames).toBe(4);
  });

  it("only accepts tiles computed with the current settings", () => {
    const want = { n_fft: 2048, channel: "max", scale: "linear" as const, fmin_hz: 0, fmax_hz: 24000, rows: 4 };
    expect(tileMatches(meta, want)).toBe(true);
    expect(tileMatches(meta, { ...want, n_fft: 4096 })).toBe(false);
    expect(tileMatches(meta, { ...want, channel: "0" })).toBe(false);
    expect(tileMatches(meta, { ...want, scale: "log" })).toBe(false);
    expect(tileMatches(meta, { ...want, rows: 5 })).toBe(false);
    expect(tileMatches(meta, { ...want, fmax_hz: 12000 })).toBe(false);
  });
});

describe("colour", () => {
  it("runs from dark to bright and clamps outside the range", () => {
    expect(magma(0)).toEqual([0, 0, 4]);
    expect(magma(1)).toEqual([252, 253, 191]);
    expect(magma(-5)).toEqual(magma(0));
    expect(magma(9)).toEqual(magma(1));
    const luma = (c: [number, number, number]) => 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
    let last = -1;
    for (let i = 0; i <= 50; i++) {
      const l = luma(magma(i / 50));
      expect(l).toBeGreaterThanOrEqual(last);
      last = l;
    }
  });

  it("maps a display range onto the table without touching the data", () => {
    const lut = buildLut(-100, 0);
    const colour = (code: number) => Array.from(lut.slice(code * 4, code * 4 + 3));
    expect(colour(0)).toEqual([0, 0, 4]); // below the floor: darkest
    expect(colour(1)).toEqual([0, 0, 4]); // -150 dBFS is below the range
    expect(colour(241)).toEqual([252, 253, 191]); // 0 dBFS: top of the range
    expect(colour(255)).toEqual([252, 253, 191]);
    expect(colour(161)).toEqual(magma(0.5)); // -50 dBFS
    expect(lut[3]).toBe(255);
  });

  it("paints codes through the table", () => {
    const lut = buildLut(-100, 0);
    const out = new Uint8ClampedArray(8);
    paintTile(new Uint8Array([0, 241]), lut, out);
    expect(Array.from(out)).toEqual([0, 0, 4, 255, 252, 253, 191, 255]);
  });
});

describe("what a cell really shows", () => {
  const meta = {
    n_fft: 2048, hop: 512, channel: "0", sample_rate_hz: 48000, decoded_frames: 480000, first_sample: 0,
    samples_per_column: 512, frames_per_column: 1, columns: 100, rows: 576, scale: "log" as const,
    fmin_hz: 20, fmax_hz: 24000, level: 0,
  };
  const data = new Uint8Array(meta.rows * meta.columns).fill(200);

  it("reports the span of the contributing bins, not a band narrower than a bin", () => {
    const cell = cellAt(meta, data, 0.5, 600);
    expect(cell).not.toBeNull();
    if (!cell) return;
    expect(cell.bins).toBe(1); // the row is about 7 Hz wide, a bin is 23.4 Hz
    expect(cell.bandHighHz - cell.bandLowHz).toBeLessThan(10);
    expect(cell.binsHighHz - cell.binsLowHz).toBeCloseTo(48000 / 2048, 6);
    expect(cell.binsLowHz).toBeLessThanOrEqual(600 + 12);
    expect(cell.binsHighHz).toBeGreaterThanOrEqual(600 - 12);
  });

  it("limits the span to 0 Hz and Nyquist", () => {
    const linear = { ...meta, scale: "linear" as const, fmin_hz: 0 };
    expect(cellAt(linear, data, 0.5, 1)?.binsLowHz).toBe(0);
    expect(cellAt(linear, data, 0.5, 23999)?.binsHighHz).toBe(24000);
  });

  it("writes a range with one unit and enough decimals to tell the ends apart", () => {
    expect(formatBand(597.65625, 621.09375)).toBe("598 – 621 Hz");
    expect(formatBand(0, 11.71875)).toBe("0 – 12 Hz");
    expect(formatBand(99.2, 100.4)).toBe("99.2 – 100.4 Hz");
    expect(formatBand(996.09375, 1019.53125)).toBe("0.996 – 1.020 kHz");
    expect(formatBand(23964.84375, 24000)).toBe("23.965 – 24.000 kHz");
    expect(formatBand(2000, 12000)).toBe("2.0 – 12.0 kHz");
  });
});

describe("window size choices", () => {
  it("always offer the size chosen by default, so the control shows what was computed", () => {
    for (const sr of [4000, 8000, 11025, 16000, 22050, 32000, 44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000]) {
      expect(N_FFT_CHOICES).toContain(defaultNFft(sr));
    }
  });
});

describe("recovering a product the service lost", () => {
  it("recognises a lost decode", () => {
    expect(isDecodeGone({ code: "decode_not_started" })).toBe(true);
    expect(isDecodeGone({ code: "decode_pending" })).toBe(true);
    expect(isDecodeGone({ code: "decode_failed" })).toBe(false);
    expect(isDecodeGone({ code: null })).toBe(false);
  });

  it("re-requests once, then lets the error show, until the product loads again", () => {
    const budget = new RecoveryBudget();
    expect(AUTO_RECOVERIES).toBe(1);
    expect(budget.take("decode")).toBe(true);
    expect(budget.take("decode")).toBe(false); // lost again at once: no loop
    expect(budget.take("spectrogram 1024")).toBe(true); // each product has its own budget
    budget.loaded("decode");
    expect(budget.take("decode")).toBe(true);
  });
});

describe("a user's Try again", () => {
  it("gives every product its budget back", () => {
    const budget = new RecoveryBudget();
    expect(budget.take("decode")).toBe(true);
    expect(budget.take("spectrogram 2048")).toBe(true);
    budget.reset();
    expect(budget.take("decode")).toBe(true);
    expect(budget.take("spectrogram 2048")).toBe(true);
  });

  it("treats a job refused for want of the decode as a lost decode", () => {
    expect(isDecodeGone({ code: "decode_required" })).toBe(true);
  });
});
