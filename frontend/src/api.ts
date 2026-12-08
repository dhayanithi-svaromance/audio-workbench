/**
 * Client for the local Audio Workbench service. All requests go to the same
 * origin (the local service at 127.0.0.1); nothing is sent anywhere else.
 *
 * These types mirror backend/src/audio_workbench/schema.py (schema_version 1.1).
 */

import type { TileMeta } from "./spectrogram";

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
  /** Bits that carry audio when fewer than the stored depth (WAVE_FORMAT_EXTENSIBLE). */
  valid_bits_per_sample: number | null;
  /** Decoder the service uses in place of FFmpeg's choice, for headers FFmpeg misreads. */
  decoder_override: string | null;
  bitrate_bps: number | null;
  bitrate_source: "stream" | "container" | "measured" | "unavailable";
  /** Bitrate the header declares when it is only nominal (not the average of this file). */
  nominal_bitrate_bps: number | null;
  bitrate_note: string | null;
  duration_seconds: number | null;
  duration_source: "stream" | "stream_tag" | "header" | null;
  /** True when FFprobe derived the duration from the bitrate instead of reading it. */
  duration_is_estimate: boolean;
  start_time_seconds: number | null;
  tags: Record<string, string>;
}

/** Audio data the header declares against what the file really holds (WAV, RF64, Wave64, AIFF). */
export interface DataSizeCheck {
  container: "wav" | "rf64" | "w64" | "aiff";
  declared_bytes: number | null;
  present_bytes: number;
  missing_bytes: number;
  missing_frames: number | null;
  missing_seconds: number | null;
}

export interface TechnicalReport {
  file_name: string;
  size_bytes: number;
  container: {
    format_name: string | null;
    format_long_name: string | null;
    probe_score: number | null;
    duration_seconds: number | null;
    duration_is_estimate: boolean;
    start_time_seconds: number | null;
    overall_bitrate_bps: number | null;
    stream_count: number;
  };
  audio_streams: AudioStreamInfo[];
  other_stream_types: string[];
  artwork: { stream_index: number; codec_name: string | null; width: number | null; height: number | null }[];
  tags: Record<string, string>;
  extension_check: { extension: string; expected_extensions: string[]; status: "match" | "mismatch" | "unknown" };
  data_size_check: DataSizeCheck | null;
}

export interface WaveformPeaks {
  /** Rate and channel count the decoder produced; the timeline uses this rate. */
  sample_rate_hz: number;
  channels: number;
  /** Frame index where bucket 0 starts. */
  first_frame: number;
  /** Bucket i covers frames [first_frame + i*N, first_frame + (i+1)*N), limited to the decoded length. */
  samples_per_bucket: number;
  bucket_count: number;
  decoded_frames: number;
  decoded_duration_seconds: number;
  container_duration_seconds: number | null;
  reference_duration_seconds: number | null;
  reference_duration_source: "stream" | "container" | null;
  /** Largest absolute sample value per channel over the whole stream (1.0 = full scale). */
  sample_peak: number[];
  /** NaN/Inf samples per channel that were replaced by 0.0. */
  non_finite_samples: number[];
  peaks: { min: number[]; max: number[] }[];
}

/** A computed spectrogram. Pixel data is fetched as tiles of level codes (see spectrogram.ts). */
export interface SpectrogramInfo {
  sample_rate_hz: number;
  channels: number;
  /** "max" (loudest channel per cell) or a zero-based channel index as text. */
  channel: string;
  channels_used: number[];
  n_fft: number;
  hop: number;
  window: string;
  frames: number;
  bins: number;
  decoded_frames: number;
  bin_spacing_hz: number;
  enbw_hz: number;
  window_seconds: number;
  hop_seconds: number;
  frames_per_column_levels: number[];
  code_zero_dbfs: number;
  db_per_code: number;
  floor_dbfs: number;
  ceiling_dbfs: number;
  partial_frames_start: number;
  partial_frames_end: number;
  max_tile_columns: number;
  max_tile_rows: number;
}

/** Query of GET /api/files/{id}/spectrogram/tile. */
export interface TileQuery {
  start_sample: number;
  end_sample: number;
  max_columns: number;
  rows: number;
  scale: "log" | "linear";
  fmin_hz: number;
  fmax_hz: number;
  n_fft: number;
  channel: string;
}

export interface Playback {
  /** "none": this file cannot be played here (`note` says why). */
  kind: "original" | "decoded_proxy" | "none";
  url: string | null;
  /** False while a decoded proxy has not been made yet (see jobs.ts, kind "proxy"). */
  ready: boolean;
  note: string;
}

export interface OpenedFile {
  file_id: string;
  display_name: string;
  technical: Envelope<TechnicalReport>;
  playback: Playback;
  /** True when the service already holds the decoded audio of this file. */
  decoded: boolean;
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

/** Shape of a job as the service attaches it to an error (full type in jobs.ts). */
export interface ErrorJob {
  id: string;
  state: string;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    /** Stable machine-readable reason from the service, e.g. "decode_pending". */
    readonly code: string | null = null,
    /** The job that is producing, or failed to produce, what was asked for. */
    readonly job: ErrorJob | null = null,
  ) {
    super(message);
  }
}

/** Read a JSON answer, or throw an ApiError carrying the service's message and code. */
export async function parse<T>(response: Response): Promise<T> {
  if (response.ok) return (await response.json()) as T;
  let detail = `${response.status} ${response.statusText}`.trim();
  let code: string | null = null;
  let job: ErrorJob | null = null;
  try {
    const body = (await response.json()) as { detail?: unknown; code?: unknown; job?: unknown };
    if (typeof body.detail === "string") detail = body.detail;
    else if (Array.isArray(body.detail) && body.detail.length > 0) detail = "The request was not valid.";
    if (typeof body.code === "string") code = body.code;
    if (body.job && typeof body.job === "object") job = body.job as ErrorJob;
  } catch {
    /* non-JSON error body: keep the status text */
  }
  throw new ApiError(detail, response.status, code, job);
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
export async function request(input: string, init?: RequestInit): Promise<Response> {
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

/**
 * Exact min/max buckets of the decoded audio: at most `buckets` of them over frames
 * [start_frame, end_frame), or over the whole stream. Needs the decode to have finished
 * (see jobs.ts); otherwise the service answers 409 with a code.
 */
export async function getWaveform(
  fileId: string,
  query: { buckets: number; start_frame?: number; end_frame?: number },
  signal?: AbortSignal,
): Promise<Envelope<WaveformPeaks>> {
  const params = new URLSearchParams({ buckets: String(query.buckets) });
  if (query.start_frame !== undefined) params.set("start_frame", String(query.start_frame));
  if (query.end_frame !== undefined) params.set("end_frame", String(query.end_frame));
  return parse<Envelope<WaveformPeaks>>(await request(`/api/files/${fileId}/waveform?${params.toString()}`, { signal }));
}

/** Description of a spectrogram that has been computed (see jobs.ts, kind "spectrogram"). */
export async function getSpectrogramInfo(
  fileId: string,
  query: { n_fft: number; channel: string },
  signal?: AbortSignal,
): Promise<Envelope<SpectrogramInfo>> {
  const params = new URLSearchParams({ n_fft: String(query.n_fft), channel: query.channel });
  return parse<Envelope<SpectrogramInfo>>(await request(`/api/files/${fileId}/spectrogram?${params.toString()}`, { signal }));
}

/**
 * One tile of spectrogram level codes: `rows * columns` bytes, row 0 = highest band, with
 * the exact geometry the service used. The geometry can differ from the request (the
 * service aligns tiles to a fixed grid), so always draw from `meta`, never from the query.
 */
export async function getSpectrogramTile(
  fileId: string,
  query: TileQuery,
  signal?: AbortSignal,
): Promise<{ meta: TileMeta; data: Uint8Array }> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) params.set(key, String(value));
  const response = await request(`/api/files/${fileId}/spectrogram/tile?${params.toString()}`, { signal });
  if (!response.ok) return parse<never>(response);
  const header = response.headers.get("X-AWB-Tile");
  if (!header) throw new ApiError("The service sent a spectrogram tile without its description.", response.status, "bad_tile");
  let meta: TileMeta;
  try {
    meta = JSON.parse(header) as TileMeta;
  } catch {
    throw new ApiError("The service sent a spectrogram tile with an unreadable description.", response.status, "bad_tile");
  }
  const data = new Uint8Array(await response.arrayBuffer());
  if (data.length !== meta.rows * meta.columns) {
    throw new ApiError("The spectrogram tile is incomplete.", response.status, "bad_tile");
  }
  return { meta, data };
}

/** Ask the service to delete its copy. A file it no longer holds counts as closed. */
export async function closeFile(fileId: string): Promise<void> {
  const response = await request(`/api/files/${fileId}`, { method: "DELETE" });
  if (!response.ok && response.status !== 404) await parse<unknown>(response);
}
