# Result schema and timebase

Schema version: **1.0**. Defined in `backend/src/audio_workbench/schema.py`.

Every analysis engine returns the same envelope, so that a result can always answer: what was measured, on which file, by what, how, and how far it can be trusted.

## Envelope

```json
{
  "schema_version": "1.0",
  "generator": { "name": "audio-workbench", "version": "0.1.0" },
  "source": {
    "file_id": "e709a1c74c31ebb5",
    "file_name": "take-03.wav",
    "size_bytes": 49572,
    "sha256": "e709a1c7…",
    "duration_seconds": 2.037551,
    "sample_rate_hz": 44100,
    "channels": 2
  },
  "analysis": {
    "type": "technical_probe",
    "engine": "ffprobe",
    "engine_version": "6.1.1-3ubuntu5",
    "model_version": null,
    "method": "FFprobe content detection (-show_format -show_streams, JSON output); extension compared, never trusted.",
    "parameters": { "sha256": true },
    "preprocessing": [],
    "time_reference": "original_source_seconds",
    "confidence": null,
    "results": { },
    "warnings": [],
    "errors": [],
    "limitations": [],
    "created_at": "2026-12-08T18:30:00Z"
  }
}
```

## Rules

1. **Units are in field names**: `_hz`, `_seconds`, `_bytes`, `_bps` (bits per second), `_dbfs`.
2. **No absolute paths.** `source.file_name` is a base name, or a path relative to a scan root.
3. **`file_id`** is the first 16 hex characters of the SHA-256 when a hash was computed, so it is stable across machines and renames.
4. **`confidence` is `null`** unless the engine itself produces a confidence. It is never filled in by this project.
5. **Warnings and errors are separate.** A warning means the result is usable but needs care. An error means the result is missing or incomplete.
6. **`limitations`** lists what the method cannot tell you. It is part of the result, not documentation.
7. **`preprocessing`** lists everything done to the audio before analysis (decoding, resampling, downmixing, filtering, padding). An empty list means nothing was done.
8. **Engine and version are mandatory.** Model-based engines also set `model_version`.
9. **Unknown is `null`.** A field that cannot be determined is `null`, with a note or warning where the reason matters.

## Timebase

`time_reference: "original_source_seconds"` means: seconds from the first sample of the first audio stream **as decoded by FFmpeg at the stream's native sample rate**.

- Canonical positions are frame indices. `seconds = frame / sample_rate_hz`.
- `seconds_to_frame` floors, so `seconds_to_frame(frames_to_seconds(n)) == n` for every frame.
- For MP3 and AAC, FFmpeg removes encoder delay when the file signals it. The decoded timeline can therefore start slightly after the container's `start_time`, and its length can differ from the container duration by tens of milliseconds.
- Engines must not shift timestamps through padding or chunking. See [ADR 0003](adr/0003-timebase.md).

## Result types in this release

### `technical_probe` → `TechnicalReport`

Container (`format_name`, `probe_score`, duration, start time, overall bitrate), audio streams, other stream types, embedded artwork, tags, and the extension check.

Bit depth is deliberately split into two fields:

| Field | Meaning |
|---|---|
| `stored_bit_depth`, `stored_sample_type` | What a PCM or lossless codec actually stores. `null` for lossy codecs, where the idea does not apply. |
| `decoder_sample_format` | What FFmpeg's decoder outputs (for example `fltp`). This is not the precision of the original recording. |

`compression` is `lossless`, `lossy` or `unknown`. Codecs that can be either (such as DTS) are `unknown`.

`bitrate_source` says whether the bitrate came from the stream, from the container, or is unavailable. Constant versus variable bitrate is not reported by FFprobe and is not inferred.

Warning codes: `extension_mismatch`, `extension_check_unavailable`, `low_probe_score`, `duration_unavailable`, `multiple_audio_streams`, `non_audio_streams`. Error code: `no_audio_stream`.

### `waveform_peaks` → `WaveformPeaks`

Per-channel `min` and `max` arrays. Bucket `i` covers frames `[i × samples_per_bucket, (i + 1) × samples_per_bucket)`; the last bucket may be shorter. Also reports `decoded_frames`, `decoded_duration_seconds` and `container_duration_seconds`.

Peak values are rounded to four decimal places for display and are not a level meter.

Warning codes: `decoder_messages`, `duration_mismatch`. Error codes: `decode_failed`, `no_audio_decoded`.

## Scan report

`audio-workbench scan` writes a `ScanReport`: tool versions, parameters, a summary (counts, total duration, container / sample-rate / channel distributions, files without a title, exact-duplicate groups) and one flat record per file. The CSV export contains the same per-file records and can be read back without loss.

## Versioning

- Adding optional fields or new warning codes is a minor change (1.1).
- Renaming or removing a field, or changing a unit or meaning, is a major change (2.0).
- Consumers should check `schema_version` before reading a file.
