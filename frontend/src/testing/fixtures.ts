/** Test fixtures: results shaped like the service's answers, written by hand. */
import type { AudioStreamInfo, Envelope, OpenedFile, TechnicalReport, WaveformPeaks } from "../api";

function envelope<T>(fileId: string, name: string, type: string, results: T): Envelope<T> {
  return {
    schema_version: "1.0",
    generator: { name: "audio-workbench", version: "0.1.0" },
    source: { file_id: fileId, file_name: name, size_bytes: 1764044, sha256: "ab".repeat(32), duration_seconds: null, sample_rate_hz: 44100, channels: 1 },
    analysis: {
      type,
      engine: "ffprobe",
      engine_version: "7.1",
      model_version: null,
      method: "Header inspection",
      parameters: {},
      preprocessing: [],
      time_reference: "original_source_seconds",
      confidence: null,
      results,
      warnings: [],
      errors: [],
      limitations: [],
      created_at: "2026-01-01T00:00:00Z",
    },
  };
}

export const audioStream: AudioStreamInfo = {
  index: 0,
  codec_name: "pcm_s16le",
  codec_long_name: "PCM signed 16-bit little-endian",
  codec_profile: null,
  compression: "lossless",
  sample_rate_hz: 44100,
  channels: 1,
  channel_layout: "mono",
  decoder_sample_format: "s16",
  stored_bit_depth: 16,
  stored_sample_type: "integer",
  bit_depth_note: null,
  valid_bits_per_sample: null,
  decoder_override: null,
  bitrate_bps: 705600,
  bitrate_source: "stream",
  nominal_bitrate_bps: null,
  bitrate_note: null,
  duration_seconds: 20,
  duration_source: "stream",
  duration_is_estimate: false,
  start_time_seconds: 0,
  tags: {},
};

/** A file as the service returns it when opened. `containerSeconds` null: the container declares no duration. */
export function openedFile(
  id: string,
  options: { containerSeconds?: number | null; streams?: AudioStreamInfo[] } = {},
): OpenedFile {
  const name = `${id}.wav`;
  const report: TechnicalReport = {
    file_name: name,
    size_bytes: 1764044,
    container: {
      format_name: "wav",
      format_long_name: "WAV / WAVE (Waveform Audio)",
      probe_score: 99,
      duration_seconds: options.containerSeconds === undefined ? 20 : options.containerSeconds,
      duration_is_estimate: false,
      start_time_seconds: null,
      overall_bitrate_bps: 705617,
      stream_count: 1,
    },
    audio_streams: options.streams ?? [audioStream],
    other_stream_types: [],
    artwork: [],
    tags: {},
    extension_check: { extension: ".wav", expected_extensions: [".wav"], status: "match" },
    data_size_check: null,
  };
  return {
    file_id: id,
    display_name: name,
    technical: envelope(id, name, "technical_probe", report),
    playback: { kind: "original", url: `/api/files/${id}/playback`, note: "Playing the original file.", ready: true },
    decoded: false,
  };
}

/** A decode result for `frames` frames of silence in one channel at 44.1 kHz. */
export function waveformEnvelope(id: string, frames: number): Envelope<WaveformPeaks> {
  const buckets = Math.min(frames, 4);
  return envelope(id, `${id}.wav`, "waveform_peaks", {
    sample_rate_hz: 44100,
    channels: 1,
    samples_per_bucket: buckets > 0 ? Math.ceil(frames / buckets) : 1,
    bucket_count: buckets,
    first_frame: 0,
    decoded_frames: frames,
    decoded_duration_seconds: frames / 44100,
    container_duration_seconds: 20,
    reference_duration_seconds: 20,
    reference_duration_source: "stream",
    sample_peak: [0],
    non_finite_samples: [0],
    peaks: [{ min: new Array<number>(buckets).fill(0), max: new Array<number>(buckets).fill(0) }],
  });
}
