/**
 * Client for the local Audio Workbench service. All requests go to the same
 * origin (the local service at 127.0.0.1); nothing is sent anywhere else.
 *
 * These types mirror backend/src/audio_workbench/schema.py (schema_version 1.0).
 */

export interface Issue {
  code: string;
  message: string;
  severity: "info" | "warning" | "error";
}

export interface SourceRef {
  file_id: string;
  file_name: string;
  size_bytes: number;
  sha256: string | null;
  duration_seconds: number | null;
  sample_rate_hz: number | null;
  channels: number | null;
}

export interface Analysis<T> {
  type: string;
  engine: string;
  engine_version: string;
  model_version: string | null;
  method: string;
  parameters: Record<string, unknown>;
  preprocessing: string[];
  time_reference: "original_source_seconds";
  confidence: number | null;
  results: T;
  warnings: Issue[];
  errors: Issue[];
  limitations: string[];
  created_at: string;
}

export interface Envelope<T> {
  schema_version: string;
  generator: { name: string; version: string };
  source: SourceRef;
  analysis: Analysis<T>;
}

export interface AudioStreamInfo {
  index: number;
  codec_name: string | null;
  codec_long_name: string | null;
  codec_profile: string | null;
  compression: "lossless" | "lossy" | "unknown";
  sample_rate_hz: number | null;
  channels: number | null;
  channel_layout: string | null;
  decoder_sample_format: string | null;
  stored_bit_depth: number | null;
  stored_sample_type: "integer" | "float" | null;
  bit_depth_note: string | null;
  bitrate_bps: number | null;
  bitrate_source: "stream" | "container" | "unavailable";
  duration_seconds: number | null;
  start_time_seconds: number | null;
  tags: Record<string, string>;
}

export interface TechnicalReport {
  file_name: string;
  size_bytes: number;
  container: {
    format_name: string | null;
    format_long_name: string | null;
    probe_score: number | null;
    duration_seconds: number | null;
    start_time_seconds: number | null;
    overall_bitrate_bps: number | null;
    stream_count: number;
  };
  audio_streams: AudioStreamInfo[];
  other_stream_types: string[];
  artwork: { stream_index: number; codec_name: string | null; width: number | null; height: number | null }[];
  tags: Record<string, string>;
  extension_check: { extension: string; expected_extensions: string[]; status: "match" | "mismatch" | "unknown" };
}

export interface WaveformPeaks {
  sample_rate_hz: number;
  channels: number;
  samples_per_bucket: number;
  bucket_count: number;
  decoded_frames: number;
  decoded_duration_seconds: number;
  container_duration_seconds: number | null;
  peaks: { min: number[]; max: number[] }[];
}

export interface Playback {
  kind: "original" | "decoded_proxy";
  url: string;
  note: string;
}

export interface OpenedFile {
  file_id: string;
  display_name: string;
  technical: Envelope<TechnicalReport>;
  playback: Playback;
}

/** One entry of GET /api/files. */
export interface HeldFile {
  file_id: string;
  display_name: string;
  sha256: string | null;
}

export interface Health {
  status: string;
  version: string;
  schema_version: string;
  tools: Record<string, string>;
  max_upload_bytes: number;
  processing: string;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

async function parse<T>(response: Response): Promise<T> {
  if (response.ok) return (await response.json()) as T;
  let detail = `${response.status} ${response.statusText}`;
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string") detail = body.detail;
  } catch {
    /* non-JSON error body: keep the status text */
  }
  throw new ApiError(detail, response.status);
}

/** The local service could not be reached at all (stopped, restarting, or blocked). */
export class ServiceUnreachableError extends ApiError {
  constructor() {
    super("The local Audio Workbench service is not reachable. Check that it is still running.", 0);
  }
}

const unreachableListeners = new Set<() => void>();

/** Be told whenever a request fails because the service is unreachable. Returns an unsubscribe function. */
export function onServiceUnreachable(listener: () => void): () => void {
  unreachableListeners.add(listener);
  return () => unreachableListeners.delete(listener);
}

const HEALTH_PATH = "/api/health";
/** How long the follow-up health check may take after a request failed. */
const PROBE_TIMEOUT_MS = 3_000;

/** A request failed although the service answers: said in words that do not blame the service. */
export const FILE_NOT_SENT_MESSAGE =
  "The file could not be sent to the local service, which is running. The browser may have been unable to read it: " +
  "check that it is a file and not a folder, and that it was not moved or changed after you chose it.";
export const REQUEST_NOT_COMPLETED_MESSAGE = "The local service is running, but this request did not complete. Try again.";

const notHeldListeners = new Set<() => void>();

/**
 * Be told whenever the service answers 404 for a file: it no longer holds a file
 * this page lists (closed from another tab, or the service was restarted). Returns
 * an unsubscribe function.
 */
export function onFileNotHeld(listener: () => void): () => void {
  notHeldListeners.add(listener);
  return () => notHeldListeners.delete(listener);
}

/** Whether the service answers a health check right now. */
async function serviceAnswers(): Promise<boolean> {
  const controller = new AbortController();
  const giveUp = setTimeout(() => controller.abort(), PROBE_TIMEOUT_MS);
  try {
    return (await fetch(HEALTH_PATH, { signal: controller.signal })).ok;
  } catch {
    return false;
  } finally {
    clearTimeout(giveUp);
  }
}

/**
 * fetch() that reports a failure in plain words instead of "Failed to fetch".
 *
 * A rejected fetch does not by itself mean the service is gone: the browser also
 * rejects when it cannot read the file being sent (a folder, or a file moved or
 * changed after it was chosen). So the service is asked whether it is there before
 * anything is said about it; only if that fails too is it reported as unreachable.
 */
async function request(input: string, init?: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(input, init);
  } catch (err) {
    // An aborted request is the caller's own doing.
    if (init?.signal?.aborted || (err instanceof DOMException && err.name === "AbortError")) throw err;
    if (input !== HEALTH_PATH && (await serviceAnswers())) {
      throw new ApiError(init?.body != null ? FILE_NOT_SENT_MESSAGE : REQUEST_NOT_COMPLETED_MESSAGE, 0);
    }
    unreachableListeners.forEach((listener) => listener());
    throw new ServiceUnreachableError();
  }
  if (response.status === 404 && input.startsWith("/api/files/")) notHeldListeners.forEach((listener) => listener());
  return response;
}

export async function getHealth(signal?: AbortSignal): Promise<Health> {
  return parse<Health>(await request("/api/health", { signal }));
}

/** Send a user-selected file to the local service, which copies it into its session workspace. */
export async function openFile(file: File, signal?: AbortSignal): Promise<OpenedFile> {
  const response = await request(`/api/files?name=${encodeURIComponent(file.name)}`, {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: file,
    signal,
  });
  return parse<OpenedFile>(response);
}

/** Files the service already holds in this session (for example after the page was reloaded). */
export async function listFiles(signal?: AbortSignal): Promise<HeldFile[]> {
  return parse<HeldFile[]>(await request("/api/files", { signal }));
}

export async function getFile(fileId: string, signal?: AbortSignal): Promise<OpenedFile> {
  return parse<OpenedFile>(await request(`/api/files/${fileId}`, { signal }));
}

export async function getWaveform(fileId: string, buckets: number, signal?: AbortSignal): Promise<Envelope<WaveformPeaks>> {
  return parse<Envelope<WaveformPeaks>>(await request(`/api/files/${fileId}/waveform?buckets=${buckets}`, { signal }));
}

/** Ask the service to delete its copy. A file it no longer holds counts as closed. */
export async function closeFile(fileId: string): Promise<void> {
  const response = await request(`/api/files/${fileId}`, { method: "DELETE" });
  if (!response.ok && response.status !== 404) await parse<unknown>(response);
}
