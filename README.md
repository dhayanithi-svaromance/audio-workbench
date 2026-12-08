# Audio Workbench

An open-source, local-first workbench for inspecting audio: what a file technically is, what is in it, and — in later phases — what can be measured, estimated, cleaned and exported.

> **Measure first. Explain second. Recommend third. Process only with the user's approval.**

![Audio Workbench showing a stereo file's technical summary, waveform and a selected region](docs/images/overview.png)

## Status

This is an early release: **Phase 0 (foundation) and a first slice of Phase 1 (Audio Inspector)**. It does one thing end to end and is honest about the rest.

| Works today | Not built yet |
|---|---|
| Technical report from file *content* (container, codec, sample rate, channels, bit depth, bitrate, duration, tags, artwork) | Spectrogram and spectrum |
| Integrity checks: extension vs. content, full-decode check, truncated-file detection, SHA-256 | Loudness, noise, clipping and other audio-health metrics |
| Waveform with true per-channel min/max, playback, region selection and loop | Guided cleanup, filters, conversion |
| Folder scan with CSV/JSON export and exact-duplicate detection (CLI) | Pitch, tempo, key, Indian-music modules, transcription |
| Local web UI, CLI and local HTTP API | Folder scan in the web UI, job queue, desktop app, browser extension |

The web UI lists every planned section and marks the unbuilt ones as planned. Nothing in the UI shows a placeholder number. See [ROADMAP.md](ROADMAP.md) for the full plan and what each phase must prove before it counts as done.

## Principles

- **Local-first.** Audio is processed on your computer. The service listens on `127.0.0.1` only and the UI makes no requests to any other host.
- **Non-destructive.** Analysis is read-only. Your original files are never modified or overwritten.
- **Explainable.** Every result names the engine, version, method and its known limitations.
- **Confidence-aware.** A value that cannot be determined is shown as unavailable, never guessed. Confidence is `null` unless an engine actually provides one.
- **Time-aligned.** All results share one timeline: seconds on the decoded source, derived from sample positions.

## Requirements

- [FFmpeg](https://ffmpeg.org/download.html) with `ffmpeg` and `ffprobe` on your `PATH` (or set `AWB_FFMPEG` / `AWB_FFPROBE`)
- Python 3.10 or newer and [uv](https://docs.astral.sh/uv/)
- Node.js 20.19 or newer (only to build the web UI)

Developed and tested on Linux with FFmpeg 6.1. macOS and Windows should work but are not tested yet.

## Quick start

```bash
git clone https://github.com/dhayanithi-svaromance/audio-workbench.git
cd audio-workbench

# 1. Build the web UI (once)
cd frontend && npm ci && npm run build && cd ..

# 2. Start the local service; it serves the UI too
cd backend && uv sync
uv run audio-workbench serve
```

Open <http://127.0.0.1:8765> and drop in audio files.

When you open a file in the browser, it is copied into a temporary workspace belonging to the local service, because a web page cannot read a file path directly. The copy is deleted when you close the file or stop the service. Nothing leaves your machine.

## Command line

```bash
cd backend

# One file: technical report (add --deep to decode the whole stream and check integrity)
uv run audio-workbench probe recording.wav --deep
uv run audio-workbench probe recording.wav --json > report.json

# A folder: one row per file, corrupt files reported and skipped
uv run audio-workbench scan ~/Music/session --recursive --csv session.csv --json session.json
```

`scan` reads one file at a time, so memory use does not grow with folder size. It only descends into sub-folders with `--recursive`. Exports contain paths relative to the scanned folder, never absolute paths.

Example of what the inspector catches — an MP3 that was renamed to `.wav`:

```text
Container:  mp3  (MP2/3 (MPEG audio layer 2/3), probe score 51)
Stream 0:   mp3 [lossy]  44100 Hz  2 ch (stereo)  bit depth: n/a  bitrate: 192000 bps (stream)
            note: Lossy codec: there is no stored PCM bit depth. The decoder outputs 'fltp', which
            says nothing about the original recording precision.
Extension:  .wav -> mismatch
[warning] extension_mismatch: The file extension '.wav' does not match the detected container 'mp3'
```

## Development

```bash
# Core engine and API
cd backend
uv sync
uv run pytest

# Web UI with hot reload (proxies /api to the service on port 8765)
cd frontend
npm ci
npm run dev        # http://127.0.0.1:5173
npm run typecheck && npm test
```

Tests generate their audio fixtures with FFmpeg at run time; no audio files are stored in the repository.

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) — components, data flow, security model
- [ROADMAP.md](ROADMAP.md) — phases, current status, acceptance criteria
- [TEST_PLAN.md](TEST_PLAN.md) — what is tested and what is not
- [docs/result-schema.md](docs/result-schema.md) — the versioned result format and timebase
- [docs/adr/](docs/adr/) — architecture decision records
- [docs/competitive-matrix.md](docs/competitive-matrix.md) — existing tools to learn from
- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) — dependencies and their licences

## Licence

Audio Workbench's own code is released under the [MIT Licence](LICENSE).

FFmpeg is required but is not bundled; it is installed separately and has its own licence, which depends on how your copy was built. Dependencies, and the rules this project follows for models and datasets added later, are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
