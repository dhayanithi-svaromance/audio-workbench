# Result schema and timebase

Schema version: **1.1**. Defined in `backend/src/audio_workbench/schema.py`. The local service reports the version it speaks in `GET /api/health` (`schema_version`).

Every analysis engine returns the same envelope, so that a result can always answer: what was measured, on which file, by what, how, and how far it can be trusted.

Changes from 1.0 add fields and codes; no field was renamed or removed. Three things changed in value or shape and can affect a consumer written for 1.0: a sample rate or channel count that FFprobe could not determine is now `null` instead of 0; `stored_bit_depth` is stated only for lossless codecs, so G.711 and other companded PCM (now `lossy`) and codecs of unknown compression have none, and DSD reads 1; and `audio-workbench probe --json` now prints the envelope itself as the top-level object (see [Command line](#command-line)).

## Envelope

```json
{
  "schema_version": "1.1",
  "generator": { "name": "audio-workbench", "version": "0.1.0" },
  "source": {
    "file_id": "6d46de8bc0706f45",
    "file_name": "recording.wav",
    "size_bytes": 352878,
    "sha256": "6d46de8b…",
    "duration_seconds": 2.0,
    "sample_rate_hz": 44100,
    "channels": 2
  },
  "analysis": {
    "type": "technical_probe",
    "engine": "ffprobe",
    "engine_version": "6.1.1-3ubuntu5",
    "model_version": null,
    "method": "FFprobe content detection (-show_format -show_streams, JSON output); extension compared, never trusted. …",
    "parameters": { "sha256": true, "measure_bitrate": true },
    "preprocessing": [],
    "time_reference": "original_source_seconds",
    "confidence": null,
    "results": { },
    "warnings": [],
    "errors": [],
    "limitations": [],
    "created_at": "2026-12-08T20:48:59.319324Z"
  }
}
```

## Rules

1. **Units are in field names**: `_hz`, `_seconds`, `_bytes`, `_bps` (bits per second), `_dbfs`.
2. **No absolute paths.** `source.file_name` is a base name, or a path relative to a scan root. Bytes of a file name that are not valid UTF-8 are shown as `\xNN`.
3. **`source.file_id`** is the first 16 hex characters of the SHA-256 when a hash was computed, so it is stable across machines and renames. Without a hash (`--no-hash`) it is derived from the file name, size and modification time. It is not the `file_id` of the local service's routes, which is a random identifier for one opened copy (see [Local service](#local-service)).
4. **`confidence` is `null`** unless the engine itself produces a confidence. It is never filled in by this project.
5. **Warnings and errors are separate.** An issue is `{code, message, severity}` with severity `info`, `warning` or `error`. `errors` holds the `error` issues: the result is missing or incomplete. `warnings` holds the rest: the result is usable but needs care (`warning`), or something is worth knowing (`info`).
6. **`limitations`** lists what the method cannot tell you. It is part of the result, not documentation.
7. **`preprocessing`** lists everything done to the audio before analysis (decoding, resampling, downmixing, filtering, padding). An empty list means nothing was done.
8. **Engine and version are mandatory.** Model-based engines also set `model_version`.
9. **Unknown is `null`.** A field that cannot be determined is `null`, with a note or warning where the reason matters. A sample rate or channel count that FFprobe could not determine is `null`, never 0.
10. **An estimate is flagged.** A duration that FFprobe derived from the bitrate, and that Audio Workbench could not confirm, carries `duration_is_estimate: true`. It is not flagged where it is exact: uncompressed PCM in WAVE or Wave64, counted from the header, and constant-rate audio (PCM, DSD) whose packets cover the same time. Such a duration is never compared with the decoded length as if it were a declared one, and neither is the duration of an MPEG-TS, MPEG-PS or Ogg file: these formats have no length field, so FFprobe takes the duration from timestamps.

## Timebase

`time_reference: "original_source_seconds"` means: seconds from the first sample of the first audio stream **as decoded by FFmpeg at the sample rate the decoder produced**.

- Canonical positions are frame indices. `seconds = frame / sample_rate_hz`.
- `seconds_to_frame` returns the frame that contains an instant, so `seconds_to_frame(frames_to_seconds(n)) == n` for every frame index below 2^52. A position of 2^53 frames or more raises `ValueError`. It is not a bare floor of `seconds × sample_rate_hz`, which loses a frame to floating-point rounding on long files.
- The decoder is given no rate or channel options. If it produces a rate or channel count other than the header's, the decoded values define the timeline and `decoded_format_differs` is raised.
- For MP3 and AAC, FFmpeg removes encoder delay when the file signals it. The decoded timeline can therefore start slightly after the container's `start_time`, and its length can differ from the container duration by tens of milliseconds.
- Engines must not shift timestamps through padding or chunking. See [ADR 0003](adr/0003-timebase.md).

## Result types

### `technical_probe` → `TechnicalReport`

Fields: `file_name`, `size_bytes`, `container`, `audio_streams`, `other_stream_types`, `artwork`, `tags`, `extension_check`, `data_size_check`.

**`container`**: `format_name`, `format_long_name`, `probe_score`, `duration_seconds`, `start_time_seconds`, `overall_bitrate_bps`, `stream_count`, and (1.1) `duration_is_estimate`.

**`audio_streams[]`** (fields added in 1.1 are marked):

| Field | Meaning |
|---|---|
| `index`, `codec_name`, `codec_long_name`, `codec_profile` | As FFprobe reports them, unless `decoder_override` is set. |
| `compression` | `lossless`, `lossy` or `unknown`. Companded PCM (G.711 A-law and mu-law, Acorn VIDC) is `lossy` despite its `pcm_` name. Codecs that can be either (such as DTS) are `unknown`. |
| `sample_rate_hz`, `channels`, `channel_layout` | `null` when not determined or not declared. |
| `stored_bit_depth`, `stored_sample_type` | What a lossless codec stores per sample. Stated only when the codec is known to be lossless; `null` for lossy and unknown codecs. DSD is 1 with no sample type. |
| `bit_depth_note` | Why the depth is `null`, or what else applies (companding, DSD, valid bits). |
| `decoder_sample_format` | What FFmpeg's decoder outputs (for example `fltp`). This is not the precision of the original recording. |
| `valid_bits_per_sample` (1.1) | WAVE_FORMAT_EXTENSIBLE only: bits of each stored sample the header declares as meaningful, for example 20 in a 24-bit container. |
| `decoder_override` (1.1) | Set when FFprobe chose a decoder that contradicts the WAVE header. The stream is reported, and decoded, with this decoder; `decoder_corrected` is raised. |
| `bitrate_bps`, `bitrate_source` | See below. |
| `nominal_bitrate_bps` (1.1) | The bitrate the stream header declares, as FFprobe reports it. A declared figure (for Vorbis the encoder's target), not a measurement. |
| `bitrate_note` (1.1) | How `bitrate_bps` was obtained, in words. |
| `duration_seconds`, `start_time_seconds` | The stream's own values. |
| `duration_source` (1.1) | `stream` (the stream's duration field), `stream_tag` (a Matroska/WebM `DURATION` tag) or `header` (the frames present, counted by Audio Workbench from a WAVE or Wave64 header; used for uncompressed PCM when a decoder override applies or FFprobe would have estimated the duration). |
| `duration_is_estimate` (1.1) | `true` when FFprobe derived the duration from the bitrate and it could not be confirmed (see rule 10). |
| `tags` | Tags stored on the stream. Ogg keeps its tags here, not on the container. |

**`bitrate_source`**:

| Value | Meaning |
|---|---|
| `stream` | Declared by the stream header and consistent with the file: exact for PCM and DSD, otherwise within 2 % of the whole-file bitrate or within 5 % of the measured one. Also used, with a `bitrate_note`, when the declared value could not be checked. |
| `container` | The whole-file bitrate, used only when the stream declares none and is the file's only stream. Includes container and tag overhead. |
| `measured` (1.1) | Total size of this stream's packets divided by the time those packets cover (demux only, nothing is decoded). Used when the declared value does not match the file. |
| `unavailable` | Nothing declared and nothing measurable. |

Bitrate is not measured when the duration is an estimate, when a decoder override applies, or when audio data is missing. Constant versus variable bitrate is not reported by FFprobe and is not inferred.

**`data_size_check`** (1.1): present for RIFF/WAVE, RF64/BW64, Wave64 and AIFF/AIFF-C files whose header could be read, otherwise `null`. Fields: `container` (`wav`, `rf64`, `w64`, `aiff`), `declared_bytes` (`null` when the header leaves the size open), `present_bytes`, `missing_bytes`, and, when bytes are missing from uncompressed PCM, `missing_frames` and `missing_seconds`.

**`extension_check`**: `extension`, `expected_extensions`, `status` (`match`, `mismatch`, `unknown`). **`artwork[]`**: `stream_index`, `codec_name`, `width`, `height`.

Issue codes (1.1 additions marked):

| Code | Severity | Raised when |
|---|---|---|
| `no_audio_stream` | error | The file has no audio stream. |
| `truncated_data` (1.1) | error | The header declares more audio data than the file holds. Exact missing bytes; frames and seconds for uncompressed PCM. |
| `extension_mismatch` | warning | The extension is not one expected for the detected container. |
| `low_probe_score` | warning | FFprobe's detection score is 25 or lower. |
| `undeclared_data` (1.1) | warning | In a WAV file (not RF64), bytes inside the RIFF chunk follow the declared audio data without forming valid chunks. Players, and this tool, read only the declared data; the header's data size may be wrong. Valid chunks (such as `LIST` or `id3`), one pad byte, and bytes after the end of the RIFF chunk are not flagged. |
| `headerless_format_assumed` (1.1) | warning | The container is a headerless raw format (for example `s16le`, `alaw`, `sln`). FFmpeg chose it from the extension and assumed the rate, channel count and sample format. |
| `duration_unavailable` | warning | The container reports no duration. |
| `duration_estimated` (1.1) | warning | FFprobe derived the duration from the bitrate and it could not be confirmed. |
| `declared_duration_mismatch` (1.1) | warning | The audio packets present cover a different time from the stream's declared duration. Checked while the bitrate is measured. The file may be truncated, or its header or timestamps may be wrong; a deep decode check measures the decoded length. |
| `ogg_no_end_of_stream` (1.1) | warning | The last Ogg page is incomplete or lacks the end-of-stream flag. |
| `decoder_corrected` (1.1) | warning | See `decoder_override`. |
| `stream_parameters_unavailable` (1.1) | error for the first audio stream, warning for others | FFprobe could not determine the sample rate or channel count. |
| `multiple_audio_streams` | info | More than one audio stream; the first is decoded. |
| `non_audio_streams` | info | Video, subtitle or data streams are present. |
| `extension_check_unavailable` | info | No extension rule for this container. |
| `data_size_undeclared` (1.1) | info | A WAVE or AIFF header leaves the data size open (streamed file), so truncation cannot be detected from it. |
| `file_name_not_utf8` (1.1) | info | The file name is not valid UTF-8. |
| `probe_messages` (1.1) | info | FFprobe printed warnings while reading the header. |

Truncation is detected from the header only for the four containers above. Ogg gets `ogg_no_end_of_stream` only. MP3, raw AAC and other raw streams declare no length, so a cut between frames cannot be detected by any check. For FLAC, MP4, Matroska, CAF and similar, missing audio shows in the decode result as `duration_mismatch`.

### `waveform_peaks` → `WaveformPeaks`

Produced by one full decode of the first audio stream. It serves as the integrity check as well as the waveform.

| Field | Meaning |
|---|---|
| `sample_rate_hz`, `channels` | What the decoder produced, in the decoder's channel order. |
| `first_frame` (1.1) | Frame index where bucket 0 starts. |
| `samples_per_bucket`, `bucket_count` | Bucket `i` covers frames `[first_frame + i × samples_per_bucket, first_frame + (i + 1) × samples_per_bucket)`, limited to the decoded length. |
| `peaks[]` | Per channel, `min` and `max` arrays: the true minimum and maximum sample of each bucket, rounded to five decimal places for transport. |
| `decoded_frames`, `decoded_duration_seconds` | Measured by the decode. |
| `container_duration_seconds` | The container's figure, for comparison. |
| `reference_duration_seconds`, `reference_duration_source` (1.1) | The duration the decoded length was compared with: the stream's own (`stream`), or the container's (`container`) when the audio stream is the file's only stream. For Matroska and WebM, whose `DURATION` tag and container duration give the time at which the audio ends, a start time above 0 is subtracted. `null` when the file gives none. |
| `sample_peak[]` (1.1) | Largest absolute sample value per channel over the whole stream; 1.0 is full scale. A sample peak, not an inter-sample (true) peak. |
| `non_finite_samples[]` (1.1) | Samples per channel that are NaN or infinite after decoding to 32-bit float. A 64-bit float source value beyond ±3.4e38 is finite in the file but counted here, and the issue message says so. They are replaced by 0.0 in everything derived from the decode. |

`analysis.parameters` records `requested_buckets`, `samples_per_bucket`, `first_frame`, `stream_index` and `computed_from`: `base_peaks` (a reduction of the stored 256-frame peaks), `samples` (computed from the cached samples) or `none` (empty range).

Issue codes (all new in 1.1 except `decoder_messages`, `duration_mismatch`, `decode_failed`, `no_audio_decoded`):

| Code | Severity | Raised when |
|---|---|---|
| `decode_failed` | error | FFmpeg exited with an error; the decoded audio may be incomplete. |
| `decode_incomplete_frame` | error | The decoded stream ended inside a sample frame. |
| `no_audio_decoded` | error | No samples could be decoded. |
| `decoder_messages` | warning | The decoder printed error-level messages (count and the first five). |
| `duration_mismatch` | warning | The decoded length differs from the declared duration by more than the tolerance. |
| `decoded_format_differs` | warning | The decoder produced another rate or channel count than the header declares. |
| `stream_parameters_changed` | warning | The stream changes rate or layout part-way; FFmpeg converted the later part. |
| `non_finite_samples` | warning | NaN or infinite samples were found after decoding to 32-bit float (count and position of the first). |
| `partial_pcm_packets` | warning | Several blocks of PCM data were shorter than one sample frame; the data is probably damaged or misaligned. |
| `partial_final_frame` | info | The data ends with bytes that do not form a whole sample frame; that incomplete frame is dropped. For Wave64 the message adds that the format pads its data chunk to 8 bytes. |
| `over_full_scale` | info | The sample peak exceeds 1.0. |
| `duration_estimate_differs` | info | As `duration_mismatch`, but the file does not declare the figure (FFprobe estimated it from the bitrate and it could not be confirmed, or the file is MPEG-TS, MPEG-PS or Ogg), so the decoded length is the reliable one. |

Duration tolerance: 5 ms or two samples, whichever is longer, for lossless codecs; 0.1 s or 4096 samples, whichever is longer, for all others.

### `spectrogram` → `SpectrogramInfo` (1.1)

Describes a computed spectrogram. The levels themselves are fetched as tiles (see [Spectrogram tiles](#spectrogram-tiles)). Design and reasons: [ADR 0009](adr/0009-spectrogram.md).

Conventions:

- **Window and hop.** Periodic Hann window of `n_fft` samples (`window: "hann_periodic"`); `hop = n_fft / 4`. `n_fft` is one of 256, 512, 1024, 2048, 4096, 8192, 16384. The default is `2^round(log2(sample_rate_hz × 2048 / 48000))`, kept within that list: 2048 at 44.1 and 48 kHz.
- **Frames.** Frame `k` is centred on the middle of hop `k` and stands for samples `[k × hop, (k + 1) × hop)`. There are `frames = ceil(decoded_frames / hop)` frames. Past either end of the file the window is filled with zeros; `partial_frames_start` and `partial_frames_end` count the affected frames, which read low.
- **Bins.** `bins = n_fft / 2 + 1`; bin `b` is centred on `b × bin_spacing_hz`.
- **Level.** `P = c × |X|² × 16 / n_fft²`, with `c = 1/4` for the DC and Nyquist bins and 1 otherwise. A sine with peak amplitude 1.0 centred on a bin reads 0 dBFS; between bins it reads up to 1.42 dB lower. Levels are per bin, not per hertz; `enbw_hz` is the window's noise bandwidth.
- **Level codes.** Each cell is one byte, `code = round(16 × log10(P)) + 241`, limited to 0…255:

  | Code | Level |
  |---|---|
  | 1…254 | `dBFS = (code − code_zero_dbfs) × db_per_code`, that is `(code − 241) × 0.625` |
  | 241 | 0 dBFS |
  | 1 | −150 dBFS (`floor_dbfs`) |
  | 0 | below −150.3 dBFS, digital silence included |
  | 255 | +8.4 dBFS or more (`ceiling_dbfs` is the nominal +8.75) |

- **Channels.** `channel` is `"max"` or a zero-based channel index as text. With `"max"`, each cell is the loudest channel (maximum of power, taken before quantising); channels are never summed. `channels_used` lists the indices. For a mono stream `"max"` is reported as `"0"`.
- **Pyramid.** Level 0 holds every frame. Each further level holds the maximum of four columns of the level below, until a level has at most 256 columns. `frames_per_column_levels` lists the stored levels (1, 4, 16, …). Because the quantiser is monotonic, every level is exact.

Other fields: `sample_rate_hz`, `channels`, `decoded_frames`, `window_seconds`, `hop_seconds`, `max_tile_columns` (4096), `max_tile_rows` (2048). Issue code: `non_finite_samples` (warning).

## Local service

The service (`audio-workbench serve`) listens on `127.0.0.1`. All routes are under `/api`. A machine-readable description is at `/api/openapi.json`; it declares the [error body](#errors) for every error status.

In these routes `{id}` is the `file_id` returned by `POST /api/files`: a random identifier for one opened copy, valid until the file is closed or the service stops.

| Route | Answer |
|---|---|
| `GET /api/health` | `status`, `version`, `schema_version`, `tools` (FFmpeg and FFprobe versions), `max_upload_bytes`, `processing: "local"` |
| `POST /api/files?name=<file name>` | Body: the file's bytes as `application/octet-stream`. `201` with a file object. |
| `GET /api/files` | The files held: `file_id`, `display_name`, `sha256` each. |
| `GET /api/files/{id}` | The file object. |
| `DELETE /api/files/{id}` | `204`. Cancels the file's jobs and deletes its copy and everything derived from it. |
| `POST /api/files/{id}/jobs` | Make sure a product exists; see [Jobs](#jobs). |
| `GET /api/jobs`, `GET /api/jobs/{job_id}`, `POST /api/jobs/{job_id}/cancel` | See [Jobs](#jobs). |
| `GET /api/files/{id}/waveform` | A `waveform_peaks` envelope. Needs the decode. |
| `GET /api/files/{id}/spectrogram?n_fft=&channel=` | A `spectrogram` envelope for that window size and channel (defaults as for the job). Needs that spectrogram. |
| `GET /api/files/{id}/spectrogram/tile` | Level codes; see [Spectrogram tiles](#spectrogram-tiles). |
| `GET /api/files/{id}/original` | The stored copy's bytes. Byte ranges are supported. `HEAD` is answered too. |
| `GET /api/files/{id}/proxy` | The playback proxy (FLAC). Byte ranges are supported. `HEAD` is answered too. `404 proxy_not_needed` for a file played from its original bytes; `422 proxy_unsupported` (or `no_audio_stream`) for a file that cannot be played. |

A method a route under `/api` does not take, whatever the method, is answered `405 method_not_allowed`, with an `Allow` header naming the methods it takes; a path under `/api` that no route serves is answered `404 not_found`.

**Requests from web pages.** A request with any method other than `GET`, `HEAD` and `OPTIONS` that carries an `Origin` header other than `http://` followed by its own `Host` header is refused with `403 cross_origin`. Requests without `Origin`, such as those from `curl`, are not affected. Request bodies are limited to 64 KiB (`413 request_too_large`), except the upload to `POST /api/files`, which has its own limit. Every response, an unexpected internal error's `500` included, carries `Content-Security-Policy: frame-ancestors 'none'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Cross-Origin-Resource-Policy: same-origin` and `Referrer-Policy: no-referrer`. Responses outside `/api` (the web UI's files) carry `Cache-Control: no-cache`, except files found under `/assets/`, whose names carry a hash of their content: `Cache-Control: public, max-age=31536000, immutable`. A missing asset is answered `404` with `no-cache`.

**File object**: `file_id`, `display_name`, `technical` (a `technical_probe` envelope), `playback`, `decoded` (`true` once the decode exists).

**`playback`**: `{kind, url, ready, note}`.

| `kind` | Meaning |
|---|---|
| `original` | The browser plays the stored bytes (`url` ends in `/original`). Used for WAV holding 8-bit, 16-bit or 24-bit integer PCM and for FLAC up to 24 bits, when no decoder override applies. `ready` is `true`. |
| `decoded_proxy` | The browser plays a 24-bit FLAC file encoded from the decoded audio (`url` ends in `/proxy`), so playback uses the analysis timeline. `ready` is `false` until the `proxy` job has succeeded. Samples above full scale are clipped in the proxy and float sources are reduced to 24 bits; it is a listening copy. |
| `none` | The file cannot be played: it has no audio stream, or more than 8 channels. `url` is `null` and `note` gives the reason. Analysis is unaffected. |

### Jobs

Decoding, encoding the proxy and computing a spectrogram run as background jobs. Each job makes one *product* of the opened file: the decode cache, the playback proxy, or the spectrogram for one window size and channel. Design and reasons: [ADR 0007](adr/0007-background-jobs.md).

`POST /api/files/{id}/jobs` takes `{"kind": "decode" | "proxy" | "spectrogram", "params": {}}`. For `spectrogram`, `params` may hold `n_fft` and `channel`; the other kinds take none. It answers:

- `200 {"ready": true, "job": …}` when the product exists (`job` is the job that made it, or `null`);
- `202 {"ready": false, "job": {…}}` with the queued or running job. Repeating the request returns the same job. Repeating it after a failure or a cancel starts a new one; that is the retry.

`proxy` and `spectrogram` need the decode first. Without it they answer `409 decode_not_started` or `decode_pending`, or `422` with the error of the decode job if that failed. `proxy` for a file played from its original bytes answers `200 {"ready": true, "job": null}`; for a file that cannot be played it answers `422 proxy_unsupported` (or `no_audio_stream`) with the reason.

A job object:

| Field | Meaning |
|---|---|
| `id`, `kind`, `file_id`, `params` | `params` as normalised by the service. |
| `state` | `queued`, `running`, `succeeded`, `failed` or `cancelled`. The last three are final. |
| `progress` | A fraction from 0 to 1, or `null` while no real fraction is known. It never decreases and is 1.0 only in `succeeded`. |
| `message` | The last progress text. It is updated at intervals, so it can lag behind the final state. |
| `error` | `null`, or `{code, message}` in `failed`. |
| `cancel_requested` | `true` once a cancel has been requested for this job. |
| `created_at`, `started_at`, `finished_at` | Unix time in seconds; `null` until reached. |
| `revision` | The service-wide change counter at this job's last change. |

`GET /api/jobs` returns `{"revision": n, "jobs": […], "removed": […], "resync": false}`. With `since=<revision>` it returns only jobs changed after that revision, and `removed` lists the ids of jobs that left the list after it (see below); with `file_id=` only that file's jobs. The service remembers the last 1024 removals: when `since` is older than that, `resync` is `true`, and the client should ask again without `since` and replace its list. Without `since`, `removed` is empty and `resync` is `false`. `POST /api/jobs/{job_id}/cancel` returns the job: a queued job is cancelled at once, a running one stops at its next check, a finished one is unchanged.

Jobs live in memory. The last 200 finished jobs are kept. Closing a file cancels its jobs and removes them from the list: queued and finished jobs at once, a running job when it stops. Until then a running job is listed as `running` with `cancel_requested: true`. A removed job no longer appears in `jobs`; a client polling with `since=` finds its id in `removed`. `GET /api/jobs/{job_id}` answers `404 job_not_found` for it. A finished job that ages out of the 200 kept is removed the same way. Nothing survives a restart of the service.

### Waveform requests

`GET /api/files/{id}/waveform?buckets=&start_frame=&end_frame=`: at most `buckets` buckets (16 to 20000, default 4000) over frames `[start_frame, end_frame)`, by default the whole stream.

The service chooses `samples_per_bucket` and aligns `first_frame` to a multiple of it, so a bucket covers the same frames however the view is panned. The answer can therefore start before `start_frame`. Bucket sizes of 256 frames or more are multiples of 256 and are reductions of the stored peaks; finer ones are computed from the cached samples, down to one sample per bucket. Every bucket is an exact minimum and maximum at any zoom.

### Spectrogram tiles

`GET /api/files/{id}/spectrogram/tile` returns the level codes for a view.

| Parameter | Values |
|---|---|
| `start_sample`, `end_sample` | Required. The sample range to cover; `end_sample` must be greater. |
| `max_columns` | Required, 1 to 4096. |
| `rows` | Required, 1 to 2048. |
| `scale` | `log` (default) or `linear`. |
| `fmin_hz`, `fmax_hz` | Default: 20 Hz (or a thousandth of the Nyquist frequency if that is lower) on the log scale, 0 on the linear one, up to the Nyquist frequency. `fmin_hz` must be at least 0.001 Hz on the log scale. |
| `n_fft`, `channel` | Which computed spectrogram to read; defaults as for the job. |

The body is `rows × columns` bytes of `application/octet-stream`, one level code per byte, row by row. **Row 0 is the highest frequency band.** The geometry is in the `X-AWB-Tile` response header, a JSON object:

| Key | Meaning |
|---|---|
| `first_sample`, `samples_per_column`, `columns` | Column `i` covers samples `[first_sample + i × samples_per_column, first_sample + (i + 1) × samples_per_column)`. |
| `frames_per_column`, `level` | Frames merged into one column, and the pyramid level they were read from. |
| `rows`, `scale`, `fmin_hz`, `fmax_hz` | The frequency axis as used. Band `r`, counted from the lowest, spans `fmin × (fmax / fmin)^(r / rows)` to the same with `r + 1` on the log scale, and equal steps on the linear one. |
| `n_fft`, `hop`, `channel`, `sample_rate_hz`, `decoded_frames` | The spectrogram the tile belongs to. |

Draw from the header, not from the request: columns are aligned to a fixed grid, so the tile can start before `start_sample` and can hold up to two columns more than `max_columns`.

A cell is the maximum of the codes of the frames and bins it covers. A band shows the bins whose centre frequency lies in it, or the single nearest bin when it is narrower than a bin. Nothing is averaged or interpolated.

The service keeps the two most recently used spectrograms per file. An older one must be requested again with a job. A tile request for a spectrogram whose stored files can no longer be read answers `409 spectrogram_not_started`, and the service forgets that spectrogram, so the next job request computes it again. The web UI requests a spectrogram again by itself, once, when a tile or the spectrogram description answers `spectrogram_not_started` or `spectrogram_pending`; if it is lost again before a tile loads, the error is shown instead. The decoded audio is handled the same way. Every request and job that needs it first checks that its cache files are still there with their full size. If they are not, the service forgets the cache: requests answer `409 decode_not_started`, a proxy or spectrogram job fails with `decode_not_started`, and the next decode request decodes again. The web UI then requests the decode again by itself, once, whichever of these told it (the waveform, a zoomed waveform, a spectrogram tile or description, or a failed job). Pressing Try again always starts a real attempt.

### Errors

Every error from an `/api` route has the same JSON body:

```json
{ "detail": "The decode of this file is still being prepared.", "code": "decode_pending", "job": { } }
```

`detail` is a sentence for the user, `code` is stable, and `job` is the job that is producing or failed to produce what was asked for, or `null`. There is one exception: a request whose `Host` header is not a loopback name is answered `400` with a plain-text body, once it has passed the cross-origin and body-size checks above (which can refuse it first, with their own codes). An unexpected internal error is answered `500 internal_error` with the usual body; its details go to the service log, never to the client.

| Status | Codes |
|---|---|
| 400 | `empty_file`, `upload_aborted` |
| 403 | `cross_origin` (a state-changing request from another web page) |
| 404 | `file_not_open`, `job_not_found`, `proxy_not_needed` (the file is played from its original bytes), `not_found` |
| 405 | `method_not_allowed` (with an `Allow` header) |
| 409 | `decode_not_started`, `decode_pending`, `proxy_not_started`, `proxy_pending`, `spectrogram_not_started`, `spectrogram_pending` |
| 413 | `file_too_large` (over the upload limit), `request_too_large` (any other request body over 64 KiB) |
| 415 | `unsupported_media_type` (the upload is not `application/octet-stream`) |
| 422 | `invalid_parameter`, `not_media`, `no_audio_stream`, `proxy_unsupported`, and the error code of a failed job |
| 500 | `internal_error` (an unexpected failure; see the service log) |
| 503 | `media_tool_unavailable` |
| 507 | `workspace_full` (the upload does not fit in the free disk space) |

An HTTP error raised by the framework itself with any other status carries the code `http_error`.

Requests for results never wait. `…_not_started` means nobody asked for the product, or it was cancelled, is no longer kept, or can no longer be read (its `detail` then says it is no longer available, and the product must be requested again with a job; the service has forgotten it, so that job really makes it again); `…_pending` means a job is queued or running. If the latest job failed, the request answers `422` with that job's error.

Codes a failed job can carry in `error.code`:

| Code | Meaning |
|---|---|
| `pcm_too_large` | The decoded audio would exceed, or exceeded, the limit for one file (`AWB_MAX_PCM_MB`). Predicted from the header before decoding starts, and checked again while writing. |
| `workspace_full` | Not enough free disk space for the product (`AWB_MIN_FREE_MB` must stay free). Checked before the work starts and while writing. |
| `spectrogram_too_large` | The spectrogram would exceed the same size limit. |
| `too_many_channels` | The stream has more than 64 channels. |
| `no_audio_stream`, `no_audio_decoded` | Nothing to decode, or nothing came out. |
| `decode_timeout` | The decode did not finish within an hour. |
| `decoder_killed` | FFmpeg was ended by a signal from outside the job (for example the out-of-memory killer) before it finished. Not a fault of the file; ask again to retry. A cancel that stops FFmpeg ends the job as `cancelled` instead. |
| `decoder_output_invalid` | FFmpeg's output was not the expected sample stream. |
| `decode_required` | A proxy or spectrogram job ran without a decode. |
| `decode_not_started` | A proxy or spectrogram job found the decoded audio gone or damaged; the service has forgotten it, so the next decode request decodes again. |
| `proxy_unsupported`, `proxy_failed` | More than 8 channels, or FFmpeg could not encode the proxy. |
| `cache_unreadable` | A cache file is shorter than expected. |
| `media_tool_unavailable` | FFmpeg could not be started. |
| `file_closed` | The file was closed before the job ran. |
| `internal_error` | Unexpected failure; details are in the service log only, so that no local path leaks. |

### Exported technical report

"Export technical report (JSON)" in the web UI saves `<file name>.technical.json`: a JSON **array of result envelopes**, each exactly as the service returned it. The first is the `technical_probe` envelope. The second, present when the decode produced a result, is the whole-file `waveform_peaks` envelope (at most 8000 buckets) including its peak arrays. Nothing is added to or removed from an envelope. A decode that failed at the HTTP level has no envelope and is therefore not in the file; the spectrogram description is not exported.

## Scan report

`audio-workbench scan` writes a `ScanReport`:

| Field | Meaning |
|---|---|
| `schema_version`, `generator`, `created_at` | As in the envelope. |
| `engine`, `engine_version`, `tools` | `ffprobe`, or `ffprobe; ffmpeg+numpy (deep check)` with `--deep`. `tools` (1.1) maps every tool that produced values to its version. |
| `method`, `limitations` (1.1) | How the scan works and what it cannot tell. |
| `parameters` | `recursive`, `sha256`, `deep`, `all_files`, `jobs`. |
| `cancelled` (1.1) | `true` when the scan was interrupted; the report then holds only the files finished. |
| `summary` | See below. |
| `files` | One record per file tried, in folder order, plus one per sub-folder that could not be read. |

**What is tried.** By default only files with a known media extension; the rest are counted in `summary.skipped_by_extension_count`. `--all-files` tries everything. Names starting with a dot are skipped and counted in `summary.skipped_hidden_count`. Symbolic links to folders are not followed. A broken link or a special file that is tried gets an error record.

**`summary`**: `file_count` (records, including unreadable-folder rows), `ok_count`, `error_count`, `total_duration_seconds` (includes estimated durations), `containers`, `sample_rates_hz`, `channel_counts` (numeric keys in numeric order, `unknown` last), `missing_title_count`, `duplicate_groups` (identical SHA-256 only), and (1.1) `skipped_by_extension_count`, `skipped_hidden_count`, `unreadable_folder_count`.

**A record** (these are also the CSV columns, in this order): `relative_path`, `status`, `error`, `size_bytes`, `sha256`, `container`, `codec`, `compression`, `sample_rate_hz`, `channels`, `channel_layout`, `stored_bit_depth`, `decoder_sample_format`, `bitrate_bps`, `duration_seconds`, `decoded_duration_seconds`, `extension_check`, `artwork`, `title`, `artist`, `album`, `warnings`, and (1.1) `kind`, `bitrate_source`, `valid_bits_per_sample`, `duration_is_estimate`.

- `status` is `error` whenever the file could not be read or any error-level finding exists (no audio stream, truncated data, sample rate or channel count of the first audio stream unknown, undecodable audio, a deep check that could not run). Otherwise it is `ok`. Without `--deep`, `ok` means the header could be read and showed no error; damage inside the audio data is found only by the deep check.
- `error` is the reason in words, at most 2000 characters.
- `warnings` holds the issue codes of the probe and, with `--deep`, of the decode. The scan adds one code of its own, `deep_check_failed`.
- `kind` is `file`, or `folder` for a sub-folder that could not be read (its `relative_path` ends in `/`).
- `duration_seconds` is the container duration; `decoded_duration_seconds` is filled only with `--deep`.

**CSV.** UTF-8, one header row, `\n` line ends. Every text cell is quoted; numbers and the booleans `True` and `False` are not. An unknown (`null`) value is an empty quoted cell. In the `warnings` cell the codes are joined with `;`. A text cell that a spreadsheet would run as a formula (it starts with `=`, `+`, `-`, `@`, TAB or CR, after any apostrophes) gets one leading apostrophe. `export.read_csv(path)` removes it again and returns the records without loss. Cells can contain CR and LF, so read the file with `newline=""` if you parse it yourself. Readers must ignore columns they do not know.

## Command line

`audio-workbench probe FILE --json` prints the `technical_probe` envelope as the top-level object. With `--deep` it adds one of two keys:

- `decode_check`: the `analysis` part of the `waveform_peaks` result (engine, versions, method, preprocessing, warnings, errors, limitations and results) without the `peaks` arrays;
- `decode_check_skipped`: the reason in words when the check could not run; `decode_check` is then `null`.

In 1.0 the same command printed `{"technical": {…}}`. Scripts that read that key must be changed.

JSON that `probe --json`, and `scan` without report files, print to standard output has DEL, C1 control characters and bidirectional-override characters written as `\uNNNN` escapes, so a file name cannot reorder or control what a terminal shows. It decodes to the same text. Report files written with `--json` keep these characters as they are.

Exit status:

| Command | 0 | 1 | 2 | 130 |
|---|---|---|---|---|
| `probe` | Read, no error-level finding | Could not be read, an error-level finding (no audio stream, truncated data, sample rate or channel count of the first audio stream unknown, undecodable audio with `--deep`, or a `--deep` check that could not run), or standard output could not be written | Usage error | Interrupted |
| `scan` | Finished and every requested report written; per-file errors are in the report | Could not run, or a report could not be written, to a file or to standard output | Usage error, including a folder that does not exist and a report path that exists or cannot be used | Interrupted; the files finished so far are still written |

`serve` exits with 2 for a usage error, including a port, upload limit or disk limit that makes no sense (`--max-upload-mb 0`, `AWB_MAX_UPLOAD_MB=abc`, `AWB_MAX_PCM_MB=0`), and with 130 after Ctrl-C. After `SIGTERM` it ends by that signal (a shell reports 143); after `SIGHUP` (the terminal was closed) it exits with 0. In all three cases it first cancels running jobs and deletes its workspace.

## Versioning

- Adding optional fields or new issue codes is a minor change (1.0 → 1.1).
- Renaming or removing a field, or changing a unit or meaning, is a major change (2.0).
- Consumers should check `schema_version` before reading a file, and ignore fields and codes they do not know.
