/** Display formatting. Missing values are shown as an em dash, never as a guessed number. */

export const MISSING = "—";

/** "1 sample", "1,024 samples": a count with a correctly pluralised unit. */
export function formatCount(count: number, singular: string, plural = `${singular}s`): string {
  return `${count.toLocaleString("en-US")} ${count === 1 ? singular : plural}`;
}

/** Binary-unit size, e.g. "516.9 KiB". */
export function formatBytesShort(bytes: number | null | undefined): string {
  if (bytes == null) return MISSING;
  if (bytes < 1024) return formatCount(bytes, "byte");
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let value = bytes;
  let text = "";
  for (let i = 0; i < units.length; i++) {
    value /= 1024;
    text = value.toFixed(value < 10 ? 2 : 1);
    // Choose the unit from the rounded figure, so 1,048,575 bytes is "1.00 MiB", not "1024.0 KiB".
    if (Number(text) < 1024 || i === units.length - 1) return `${text} ${units[i]}`;
  }
  return `${text} ${units[units.length - 1]}`;
}

/** Binary-unit size followed by the exact byte count. */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return MISSING;
  if (bytes < 1024) return formatBytesShort(bytes);
  return `${formatBytesShort(bytes)} (${bytes.toLocaleString("en-US")} bytes)`;
}

/**
 * h:mm:ss.mmm (hours omitted when zero). `decimals` sets the fractional digits of
 * the seconds; the value is rounded once, to a whole number of those units, so the
 * carry into minutes and hours and the sign are always consistent.
 */
export function formatTime(seconds: number | null | undefined, decimals = 3): string {
  if (seconds == null || !Number.isFinite(seconds)) return MISSING;
  const places = Math.min(9, Math.max(0, Math.floor(decimals)));
  const scale = 10 ** places;
  const units = Math.round(Math.abs(seconds) * scale);
  const sign = seconds < 0 && units > 0 ? "-" : "";
  const whole = Math.floor(units / scale);
  const h = Math.floor(whole / 3600);
  const m = Math.floor((whole % 3600) / 60);
  const s = whole % 60;
  const fraction = places > 0 ? `.${String(units - whole * scale).padStart(places, "0")}` : "";
  const sec = `${String(s).padStart(2, "0")}${fraction}`;
  return h > 0 ? `${sign}${h}:${String(m).padStart(2, "0")}:${sec}` : `${sign}${m}:${sec}`;
}

/**
 * Decimal places (3 to 9) needed to show a span of `seconds` with three
 * significant digits, so a sub-millisecond length is not displayed as zero.
 */
export function decimalsForSpan(seconds: number): number {
  if (!(seconds > 0) || !Number.isFinite(seconds)) return 3;
  return Math.min(9, Math.max(3, 2 - Math.floor(Math.log10(seconds))));
}

/** Seconds as a plain decimal number with exactly `decimals` places, e.g. "7.498123". */
export function formatSeconds(seconds: number, decimals = 3): string {
  const text = seconds.toFixed(Math.min(9, Math.max(0, decimals)));
  return Number(text) === 0 ? text.replace("-", "") : text;
}

export function formatSampleRate(hz: number | null | undefined): string {
  if (hz == null) return MISSING;
  return `${hz.toLocaleString("en-US")} Hz`;
}

export function formatBitrate(bps: number | null | undefined): string {
  if (bps == null) return MISSING;
  return `${(bps / 1000).toFixed(bps < 100_000 ? 1 : 0)} kb/s`;
}

export function formatChannels(count: number | null | undefined, layout: string | null | undefined): string {
  if (count == null) return MISSING;
  const name = layout ?? "layout not declared";
  return `${count} (${name})`;
}
