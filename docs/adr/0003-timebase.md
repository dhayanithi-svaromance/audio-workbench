# ADR 0003: Timebase is the decoded sample position

Status: accepted (2026-12-08)

## Context

Results from different engines must line up on one timeline. Container timestamps are not a safe basis: lossy codecs add encoder delay and padding, and some containers only estimate duration. In a test file, FFprobe reported an MP3 as 2.0376 s starting at 0.0251 s, while FFmpeg decoded exactly 2.0000 s (88,200 frames at 44.1 kHz).

## Decision

- The canonical position of any event is a **frame index** in the first audio stream as decoded by FFmpeg at its native sample rate.
- Seconds are always derived: `seconds = frame / sample_rate_hz`. Time zero is the first decoded sample.
- Results state `time_reference: "original_source_seconds"` and mean this timeline.
- Analysis never resamples implicitly. An engine that needs another rate must record it under `preprocessing` and map its output back to source frames.
- Playback in the UI uses the original bytes only for PCM WAV and FLAC, which have no encoder delay. Every other format plays from a FLAC proxy decoded by FFmpeg, so the audible position and the analysis position are the same samples.
- Padding of any kind (analysis context, chunk overlap, FFT zero-padding, model input padding) must be removed or accounted for before timestamps are reported.

## Consequences

- Waveform bucket `i` covers frames `[i × N, (i + 1) × N)` exactly, with `N` reported in the result.
- The decoded duration and the container duration are both shown; a difference beyond 0.1 s or 0.5 % raises a `duration_mismatch` warning. Smaller differences are normal for MP3 and AAC and are not flagged.
- Whether FFmpeg removes encoder delay depends on the file signalling it. The limitation is stated in every decode result.
- The proxy costs disk space and a one-time transcode per lossy file.
