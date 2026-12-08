/**
 * Spectrogram display maths (pure functions, no DOM).
 *
 * The service sends level codes, one byte per cell (see docs/result-schema.md):
 *   dBFS = (code - 241) * 0.625 for codes 1..254,
 *   code 0   = below -150.3 dBFS (including digital silence),
 *   code 255 = +8.4 dBFS or more.
 * Row 0 of a tile is the HIGHEST frequency band. Column i of a tile covers samples
 * [first_sample + i * samples_per_column, first_sample + (i + 1) * samples_per_column).
 *
 * rowBins() must stay identical to row_bins() in backend/src/audio_workbench/spectrogram.py;
 * the shared cases in spectrogram.test.ts pin that.
 */

export const CODE_ZERO_DBFS = 241;
export const DB_PER_CODE = 0.625;
export const FLOOR_DBFS = (1 - CODE_ZERO_DBFS) * DB_PER_CODE; // -150
/** Lowest level the top code (255) can stand for: it holds everything from here up. */
export const CEILING_DBFS = (255 - 0.5 - CODE_ZERO_DBFS) * DB_PER_CODE; // +8.4375

export type FrequencyScale = "log" | "linear";

/** Geometry of one tile, from the X-AWB-Tile response header. */
export interface TileMeta {
  n_fft: number;
  hop: number;
  channel: string;
  sample_rate_hz: number;
  decoded_frames: number;
  first_sample: number;
  samples_per_column: number;
  frames_per_column: number;
  columns: number;
  rows: number;
  scale: FrequencyScale;
  fmin_hz: number;
  fmax_hz: number;
  level: number;
}

/** Nominal level of a code in dBFS; null for code 0 (below the floor). */
export function codeToDb(code: number): number | null {
  return code <= 0 ? null : (code - CODE_ZERO_DBFS) * DB_PER_CODE;
}

/** Level text for a readout. Codes are 0.625 dB apart, so one decimal is all that is meaningful. */
export function formatLevel(code: number): string {
  if (code <= 0) return "below −150 dBFS";
  if (code >= 255) return "+8.4 dBFS or more"; // see CEILING_DBFS
  const db = (code - CODE_ZERO_DBFS) * DB_PER_CODE;
  const sign = db > 0 ? "+" : db < 0 ? "−" : "";
  return `${sign}${Math.abs(db).toFixed(1)} dBFS`;
}

/** Band edges in Hz, lowest first: rows + 1 values from fmin to fmax. */
export function rowEdges(rows: number, scale: FrequencyScale, fmin: number, fmax: number): Float64Array {
  const edges = new Float64Array(rows + 1);
  for (let r = 0; r <= rows; r++) {
    edges[r] = scale === "log" ? fmin * Math.pow(fmax / fmin, r / rows) : fmin + ((fmax - fmin) * r) / rows;
  }
  return edges;
}

/**
 * Bins shown by each band as half-open ranges [lo[r], hi[r]); band 0 is the LOWEST.
 * A band shows the maximum of the bins whose centre frequency lies inside it; a band
 * narrower than one bin shows the single nearest bin.
 */
export function rowBins(
  nFft: number,
  sampleRate: number,
  rows: number,
  scale: FrequencyScale,
  fmin: number,
  fmax: number,
): { lo: Int32Array; hi: Int32Array } {
  const df = sampleRate / nFft;
  const nBins = nFft / 2 + 1;
  const edges = rowEdges(rows, scale, fmin, fmax);
  const first = new Int32Array(rows + 1);
  for (let r = 0; r <= rows; r++) {
    first[r] = Math.min(nBins, Math.max(0, Math.ceil((edges[r] as number) / df - 1e-9)));
  }
  if (fmax >= (sampleRate / 2) * (1 - 1e-12)) first[rows] = nBins;
  const lo = new Int32Array(rows);
  const hi = new Int32Array(rows);
  for (let r = 0; r < rows; r++) {
    const a = first[r] as number;
    const b = first[r + 1] as number;
    if (b > a) {
      lo[r] = a;
      hi[r] = b;
    } else {
      const e0 = edges[r] as number;
      const e1 = edges[r + 1] as number;
      const centre = scale === "log" ? Math.sqrt(e0 * e1) : 0.5 * (e0 + e1);
      const nearest = Math.min(nBins - 1, Math.max(0, Math.floor(centre / df + 0.5)));
      lo[r] = nearest;
      hi[r] = nearest + 1;
    }
  }
  return { lo, hi };
}

/** Vertical position (0 = top) of a frequency on an axis of the given height. */
export function frequencyToY(freq: number, height: number, scale: FrequencyScale, fmin: number, fmax: number): number {
  const pos = scale === "log" ? Math.log(freq / fmin) / Math.log(fmax / fmin) : (freq - fmin) / (fmax - fmin);
  return height * (1 - pos);
}

export function yToFrequency(y: number, height: number, scale: FrequencyScale, fmin: number, fmax: number): number {
  const pos = 1 - y / height;
  return scale === "log" ? fmin * Math.pow(fmax / fmin, pos) : fmin + (fmax - fmin) * pos;
}

export interface CellInfo {
  column: number;
  /** Image row, 0 = top. */
  row: number;
  code: number;
  startSeconds: number;
  endSeconds: number;
  bandLowHz: number;
  bandHighHz: number;
  /**
   * Frequency span of the bins this cell really shows: bin b stands for (b ± 1/2) x bin spacing.
   * Where a row of the picture is narrower than a bin, this is wider than the row's own band.
   */
  binsLowHz: number;
  binsHighHz: number;
  /** Bins and frames whose maximum this cell shows. */
  bins: number;
  frames: number;
}

/** What the cell under (time, frequency) shows; null outside the tile. */
export function cellAt(meta: TileMeta, data: Uint8Array, time: number, freq: number): CellInfo | null {
  const sr = meta.sample_rate_hz;
  const column = Math.floor((time * sr - meta.first_sample) / meta.samples_per_column + 1e-9);
  if (column < 0 || column >= meta.columns) return null;
  if (!(freq >= meta.fmin_hz) || freq > meta.fmax_hz) return null;
  const pos =
    meta.scale === "log"
      ? Math.log(freq / meta.fmin_hz) / Math.log(meta.fmax_hz / meta.fmin_hz)
      : (freq - meta.fmin_hz) / (meta.fmax_hz - meta.fmin_hz);
  const band = Math.min(meta.rows - 1, Math.max(0, Math.floor(pos * meta.rows)));
  const row = meta.rows - 1 - band;
  const edges = rowEdges(meta.rows, meta.scale, meta.fmin_hz, meta.fmax_hz);
  const { lo, hi } = rowBins(meta.n_fft, sr, meta.rows, meta.scale, meta.fmin_hz, meta.fmax_hz);
  const startSample = meta.first_sample + column * meta.samples_per_column;
  const endSample = Math.min(meta.decoded_frames, startSample + meta.samples_per_column);
  const firstFrame = startSample / meta.hop;
  const lastFrame = Math.min(Math.ceil(meta.decoded_frames / meta.hop), firstFrame + meta.frames_per_column);
  return {
    column,
    row,
    code: data[row * meta.columns + column] ?? 0,
    startSeconds: startSample / sr,
    endSeconds: endSample / sr,
    bandLowHz: edges[band] as number,
    bandHighHz: edges[band + 1] as number,
    binsLowHz: Math.max(0, ((lo[band] as number) - 0.5) * (sr / meta.n_fft)),
    binsHighHz: Math.min(sr / 2, ((hi[band] as number) - 0.5) * (sr / meta.n_fft)),
    bins: (hi[band] as number) - (lo[band] as number),
    frames: Math.max(1, lastFrame - firstFrame),
  };
}

/** Sample range and column budget to request for a view drawn `widthPx` device pixels wide. */
export function tileRequest(
  viewStart: number,
  viewEnd: number,
  sampleRate: number,
  decodedFrames: number,
  widthPx: number,
  maxColumns: number,
): { start_sample: number; end_sample: number; max_columns: number } | null {
  const start = Math.max(0, Math.min(decodedFrames, Math.floor(viewStart * sampleRate)));
  const end = Math.max(0, Math.min(decodedFrames, Math.ceil(viewEnd * sampleRate)));
  if (end <= start || widthPx < 1) return null;
  return { start_sample: start, end_sample: end, max_columns: Math.max(1, Math.min(maxColumns, Math.floor(widthPx))) };
}

/** Time span covered by the tile's columns, in seconds. The last column may extend past the file end. */
export function tileSpan(meta: TileMeta): { start: number; end: number } {
  return {
    start: meta.first_sample / meta.sample_rate_hz,
    end: (meta.first_sample + meta.columns * meta.samples_per_column) / meta.sample_rate_hz,
  };
}

/** True when a tile was computed with exactly these display settings. */
export function tileMatches(
  meta: TileMeta,
  want: { n_fft: number; channel: string; scale: FrequencyScale; fmin_hz: number; fmax_hz: number; rows: number },
): boolean {
  return (
    meta.n_fft === want.n_fft &&
    meta.channel === want.channel &&
    meta.scale === want.scale &&
    meta.rows === want.rows &&
    Math.abs(meta.fmin_hz - want.fmin_hz) < 1e-6 &&
    Math.abs(meta.fmax_hz - want.fmax_hz) < 1e-6
  );
}

// --------------------------------------------------------------------------- colour

/** "Magma" (matplotlib, CC0) sampled at 10 points; dark = quiet, bright = loud. */
const MAGMA: readonly (readonly [number, number, number])[] = [
  [0, 0, 4],
  [24, 15, 61],
  [68, 15, 118],
  [114, 31, 129],
  [158, 47, 127],
  [205, 64, 113],
  [241, 96, 93],
  [253, 150, 104],
  [254, 202, 141],
  [252, 253, 191],
];

/** Colour for a position 0..1 on the map, as [r, g, b]. */
export function magma(t: number): [number, number, number] {
  const x = Math.min(1, Math.max(0, t)) * (MAGMA.length - 1);
  const i = Math.min(MAGMA.length - 2, Math.floor(x));
  const f = x - i;
  const a = MAGMA[i] as readonly [number, number, number];
  const b = MAGMA[i + 1] as readonly [number, number, number];
  return [Math.round(a[0] + (b[0] - a[0]) * f), Math.round(a[1] + (b[1] - a[1]) * f), Math.round(a[2] + (b[2] - a[2]) * f)];
}

/**
 * 256-entry colour table (RGBA bytes) for a display range in dBFS. Levels at or below
 * `dbMin` (and code 0) take the darkest colour, levels at or above `dbMax` the brightest.
 * Changing the range never needs new data from the service.
 */
export function buildLut(dbMin: number, dbMax: number): Uint8ClampedArray {
  const lut = new Uint8ClampedArray(256 * 4);
  const span = Math.max(1e-9, dbMax - dbMin);
  for (let code = 0; code < 256; code++) {
    const db = code === 0 ? -Infinity : (code - CODE_ZERO_DBFS) * DB_PER_CODE;
    const [r, g, b] = magma((db - dbMin) / span);
    lut[code * 4] = r;
    lut[code * 4 + 1] = g;
    lut[code * 4 + 2] = b;
    lut[code * 4 + 3] = 255;
  }
  return lut;
}

/** RGBA pixels (rows x columns) for a tile's level codes. */
export function paintTile(data: Uint8Array, lut: Uint8ClampedArray, out: Uint8ClampedArray): void {
  const n = Math.min(data.length, out.length >> 2);
  for (let i = 0, o = 0; i < n; i++, o += 4) {
    const c = (data[i] as number) * 4;
    out[o] = lut[c] as number;
    out[o + 1] = lut[c + 1] as number;
    out[o + 2] = lut[c + 2] as number;
    out[o + 3] = 255;
  }
}

// ----------------------------------------------------------------------------- axis

const LOG_TICKS = [10, 20, 30, 50, 100, 200, 300, 500, 1000, 2000, 3000, 5000, 10000, 20000, 30000, 50000, 100000];

/** Frequencies to label on the axis, at least `minGapPx` apart, lowest first. */
export function frequencyTicks(height: number, scale: FrequencyScale, fmin: number, fmax: number, minGapPx = 22): number[] {
  const candidates: number[] = [];
  if (scale === "log") {
    for (const f of LOG_TICKS) if (f >= fmin && f <= fmax) candidates.push(f);
  } else {
    const raw = (fmax - fmin) / Math.max(1, Math.floor(height / minGapPx));
    const pow = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 5, 10].map((m) => m * pow).find((s) => s >= raw) ?? 10 * pow;
    for (let f = Math.ceil(fmin / step) * step; f <= fmax + 1e-9; f += step) candidates.push(Math.round(f * 1e6) / 1e6);
  }
  const out: number[] = [];
  let lastY = Infinity;
  for (const f of candidates) {
    const y = frequencyToY(f, height, scale, fmin, fmax);
    if (y < 6 || y > height - 2) continue;
    if (lastY - y >= minGapPx) {
      out.push(f);
      lastY = y;
    }
  }
  return out;
}

export function formatFrequency(hz: number): string {
  if (hz >= 1000) {
    const k = hz / 1000;
    return `${Number.isInteger(k) ? k.toFixed(0) : k < 10 ? k.toFixed(2) : k.toFixed(1)} kHz`;
  }
  return `${hz < 100 && !Number.isInteger(hz) ? hz.toFixed(1) : Math.round(hz)} Hz`;
}

/** A frequency range with one unit and enough decimals to tell its two ends apart: "598 – 621 Hz". */
export function formatBand(lowHz: number, highHz: number): string {
  const width = Math.max(1e-9, highHz - lowHz);
  if (highHz < 1000) {
    const decimals = width >= 2 ? 0 : 1;
    return `${lowHz.toFixed(decimals)} – ${highHz.toFixed(decimals)} Hz`;
  }
  const decimals = Math.min(3, Math.max(1, Math.ceil(-Math.log10(width / 1000)) + 1));
  return `${(lowHz / 1000).toFixed(decimals)} – ${(highHz / 1000).toFixed(decimals)} kHz`;
}

/** Default transform sizes offered in the UI and the default for a sample rate (about 43 ms). */
/** Transform sizes offered in the UI: the same set the service accepts (spectrogram.py, ALLOWED_N_FFT). */
export const N_FFT_CHOICES = [256, 512, 1024, 2048, 4096, 8192, 16384] as const;

export function defaultNFft(sampleRate: number): number {
  const exact = Math.max(1, sampleRate * (2048 / 48000));
  const n = Math.pow(2, Math.round(Math.log2(exact)));
  return Math.min(16384, Math.max(256, n));
}

/** The service does not hold this spectrogram (any more), so it has to be requested again. */
/** The service no longer holds the decoded audio (lost or damaged files): request the decode again. */
export function isDecodeGone(err: { code: string | null }): boolean {
  return err.code === "decode_not_started" || err.code === "decode_pending" || err.code === "decode_required";
}

/**
 * How many times in a row a lost product is requested again by itself. If it is lost again
 * at once (for example a disk that keeps failing), the error is shown instead of looping.
 */
export const AUTO_RECOVERIES = 1;

/** Counts automatic re-requests per product; a successful load gives the product its budget back. */
export class RecoveryBudget {
  private readonly used = new Map<string, number>();
  constructor(private readonly limit = AUTO_RECOVERIES) {}

  /** True (and counted) when `product` may be requested again by itself now. */
  take(product: string): boolean {
    const used = this.used.get(product) ?? 0;
    if (used >= this.limit) return false;
    this.used.set(product, used + 1);
    return true;
  }

  /** The product loaded, or the user asked to try again: it may be recovered again. */
  loaded(product: string): void {
    this.used.delete(product);
  }

  /** The user asked to try again: every product gets its budget back. */
  reset(): void {
    this.used.clear();
  }
}

export function isGone(err: { code: string | null }): boolean {
  return err.code === "spectrogram_not_started" || err.code === "spectrogram_pending";
}
