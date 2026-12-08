# ADR 0002: FFmpeg and FFprobe as an external media backend

Status: accepted (2026-12-08)

## Context

The inspector must identify containers and codecs from content, decode many formats, and later encode and filter. Writing or binding individual decoders would be slow and less reliable than FFmpeg.

## Decision

Use the user's installed `ffprobe` and `ffmpeg` as separate processes.

- Start them with argument arrays, never a shell string.
- Pass inputs as absolute `file:` URLs so a file name cannot act as an option or protocol.
- Read FFprobe output as JSON and decoded audio as raw 32-bit float PCM on a pipe, in bounded chunks.
- Apply timeouts and collect a bounded number of decoder messages.
- Record the tool version in every result.

FFmpeg is not bundled or linked.

Amended 2026-12-09: every call on a user's file also allows only the local-file protocol and a reviewed list of single-file demuxers (`-protocol_whitelist file -format_whitelist …`, built by `media.safe_input_args`), so playlists, concat scripts and image sequences are refused before FFmpeg reads what they refer to. The decoder writes its 32-bit float samples inside a WAV stream on the pipe, so that the sample rate and channel count it actually produced are read from that header.

## Consequences

- Format support equals whatever the user's FFmpeg build supports; results can differ slightly between FFmpeg versions, which is why the version is recorded.
- Because FFmpeg is a separate program that the user installs, its licence (LGPL or GPL depending on the build) does not change the licence of this project's code. This must be re-examined before any release that ships FFmpeg inside an installer (Phase 6).
- FFprobe does not report everything. Constant versus variable bitrate is not available, so it is not reported at all.
