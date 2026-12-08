/** Display formatting. Missing values are shown as an em dash, never as a guessed number. */

export const MISSING = "—";

/** Binary-unit size, e.g. "516.9 KiB". */
export function formatBytesShort(bytes: number | null | undefined): string {
  if (bytes == null) return MISSING;
  if (bytes < 1024) return `${bytes.toLocaleString("en-US")} bytes`;
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let value = bytes;
  let unit = "";
  for (const u of units) {
    value /= 1024;
    unit = u;
    if (value < 1024) break;
  }
  return `${value.toFixed(value < 10 ? 2 : 1)} ${unit}`;
}

/** Binary-unit size followed by the exact byte count. */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return MISSING;
  if (bytes < 1024) return formatBytesShort(bytes);
  return `${formatBytesShort(bytes)} (${bytes.toLocaleString("en-US")} bytes)`;
}

/** h:mm:ss.mmm (hours omitted when zero). */
export function formatTime(seconds: number | null | undefined, decimals = 3): string {
  if (seconds == null || !Number.isFinite(seconds)) return MISSING;
  const sign = seconds < 0 ? "-" : "";
  const scale = 10 ** decimals;
  const total = Math.round(Math.abs(seconds) * scale) / scale;
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total - h * 3600 - m * 60;
  const sec = s.toFixed(decimals).padStart(decimals > 0 ? decimals + 3 : 2, "0");
  return h > 0 ? `${sign}${h}:${String(m).padStart(2, "0")}:${sec}` : `${sign}${m}:${sec}`;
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
