/**
 * What the file header may say about duration. A container's duration is a
 * declared (sometimes estimated) figure; only the decoded length is measured.
 */

/** Progress of the full decode: not applicable, running, finished, or failed. */
export type DecodeState = "none" | "pending" | "done" | "failed";

export interface DurationSummary {
  /** Says which duration is shown and where it comes from. */
  label: string;
  /** null when there is nothing honest to show. */
  seconds: number | null;
}

/**
 * The audio address to load for a file's view, or null to load nothing. Audio is
 * only requested for a file with decoded samples (a file with none has nothing to
 * play, and its proxy would be an empty decode), and only while its view is shown.
 */
export function playableUrl(active: boolean, hasSamples: boolean, url: string): string | null {
  return active && hasSamples ? url : null;
}

export function durationSummary(
  decode: DecodeState,
  decodedSeconds: number | null,
  containerSeconds: number | null,
): DurationSummary {
  if (decode === "done" && decodedSeconds !== null) return { label: "Duration (decoded)", seconds: decodedSeconds };
  // No audio stream: a container figure would describe something that is not audio.
  if (decode === "none") return { label: "Duration", seconds: null };
  if (containerSeconds === null) {
    return { label: decode === "pending" ? "Duration (measuring…)" : "Duration", seconds: null };
  }
  return { label: "Duration (container, unverified)", seconds: containerSeconds };
}
