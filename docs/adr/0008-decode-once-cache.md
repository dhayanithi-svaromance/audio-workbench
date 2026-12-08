# ADR 0008: Decode once into a session cache; play a proxy made from it

Status: accepted (2026-12-09)

## Context

The first release ran FFmpeg once for the waveform and again for the playback proxy, and both commands forced a channel count (`-ac`). Forcing it made FFmpeg remix any stream whose layout was not its default for that count: a quad file was drawn with one silent channel and one channel that was a mix of two. Every further view (zoomed waveform, spectrogram, later analysis) would have needed another decode, each a new chance to disagree with the others about the timeline.

## Decision

- Decode the first audio stream **once**, with no rate or channel options, to 32-bit float PCM. The sample rate and channel count are read from what FFmpeg actually produced, and a difference from the header is reported.
- Store that PCM in the session workspace (`pcm.f32`) together with exact min/max peaks for every 256 frames (`peaks.f32`). Files are written under a temporary name and renamed when complete.
- Everything else reads this cache: waveform views at any zoom (coarse views reduce the stored peaks, fine views read the samples, so every bucket is the true minimum and maximum), the spectrogram, and the playback proxy.
- The proxy is 24-bit FLAC encoded from the cache, so playback follows exactly the timeline of the analysis. It is made only for files the browser cannot play directly, and only up to 8 channels (FLAC's limit). It is a listening copy: samples above full scale are clipped in it and floating-point sources are reduced to 24 bits. The UI says so.
- NaN and infinite samples are counted, reported with the position of the first one, and replaced by 0.0 in the cache.
- Free space is checked before and during writing (`AWB_MIN_FREE_MB`), the cache has a size limit (`AWB_MAX_PCM_MB`), and a workspace left behind by a crashed service is removed at the next start.

## Consequences

- One decode per file, and every view agrees on the samples.
- Disk use: 4 bytes per sample per channel. An hour of 48 kHz stereo is 1.4 GB; an hour of 192 kHz 5.1 is 16.6 GB. The limits above turn "disk full" into a clear refusal before the work starts. The cache is deleted when the file is closed or the service stops.
- Streams with more than 64 channels are refused with a reason (FFmpeg's sample-format converter stops there).
- Source audio is still never modified.
