# ADR 0003: Timebase is the decoded sample position

Status: accepted (2026-12-08)

## Context

Results from different engines must line up on one timeline. Container timestamps are not a safe basis: lossy codecs add encoder delay and padding, and some containers only estimate duration. In a test file, FFprobe reported an MP3 as 2.0376 s starting at 0.0251 s, while FFmpeg decoded exactly 2.0000 s (88,200 frames at 44.1 kHz).

## Decision

- The canonical position of any event is a **frame index** in the first audio stream as decoded by FFmpeg at its native sample rate.
- Seconds are always derived: `seconds = frame / sample_rate_hz`. Time zero is the first decoded sample.
- Results state `time_reference: "original_source_seconds"` and mean this timeline.
- Analysis never resamples implicitly. An engine that needs another rate must record it under `preprocessing` and map its output back to source frames.
- Playback in the UI uses the original bytes only for PCM WAV and FLAC, which have no encoder delay. Every other format plays from a FLAC proxy decoded by FFmpeg, so the audible position and the analysis position are the same samples. (Amended 2026-12-09: the original bytes are played only for WAV holding 8-, 16- or 24-bit integer PCM and for FLAC up to 24 bits; the proxy is 24-bit FLAC encoded from the decode cache of [ADR 0008](0008-decode-once-cache.md); files with more than 8 channels are not played.)
- Padding of any kind (analysis context, chunk overlap, FFT zero-padding, model input padding) must be removed or accounted for before timestamps are reported.

## Consequences

- Waveform bucket `i` covers frames `[first_frame + i × N, first_frame + (i + 1) × N)` exactly, with `first_frame` and `N` reported in the result. (Amended 2026-12-09: `first_frame` was added when the waveform became zoomable.)
- The decoded duration and the declared duration are both shown. The declared duration is the stream's own, or the container's when the audio stream is the file's only stream. A difference beyond the tolerance raises a `duration_mismatch` warning: 5 ms or two samples, whichever is longer, for lossless codecs; 0.1 s or 4096 samples, whichever is longer, for all others, because lossy codecs pad by whole coding frames, which last longer at low sample rates. When FFprobe estimated the declared duration from the bitrate and it could not be confirmed (see the result schema, rule 10), the difference is reported as `duration_estimate_differs` (info) instead. (Amended 2026-12-09; the first version used 0.1 s or 0.5 % for every codec. The durations of MPEG-TS, MPEG-PS and Ogg files, which these formats do not declare and FFprobe takes from timestamps, are also treated as estimates. For Matroska and WebM, whose `DURATION` tag and container duration give the time at which the audio ends, a start time above 0 is subtracted before the comparison.)
- Whether FFmpeg removes encoder delay depends on the file signalling it. The limitation is stated in every decode result.
- The proxy costs disk space and a one-time encode per file that is not played from its original bytes. (Amended 2026-12-09: it is encoded from the decode cache, not by a second decode.)
