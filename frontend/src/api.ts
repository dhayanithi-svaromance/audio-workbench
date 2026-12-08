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

export async function getHealth(signal?: AbortSignal): Promise<Health> {
  return parse<Health>(await fetch("/api/health", { signal }));
}

/** Send a user-selected file to the local service, which copies it into its session workspace. */
export async function openFile(file: File, signal?: AbortSignal): Promise<OpenedFile> {
  const response = await fetch(`/api/files?name=${encodeURIComponent(file.name)}`, {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: file,
    signal,
  });
  return parse<OpenedFile>(response);
}

export async function getWaveform(fileId: string, buckets: number, signal?: AbortSignal): Promise<Envelope<WaveformPeaks>> {
  return parse<Envelope<WaveformPeaks>>(await fetch(`/api/files/${fileId}/waveform?buckets=${buckets}`, { signal }));
}

export async function closeFile(fileId: string): Promise<void> {
  await fetch(`/api/files/${fileId}`, { method: "DELETE" });
}
