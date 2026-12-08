# Audio Workbench

An open-source, local-first workbench for inspecting audio: what a file technically is, what is in it, and — in later phases — what can be measured, estimated, cleaned and exported.

> **Measure first. Explain second. Recommend third. Process only with the user's approval.**

![Audio Workbench with a stereo AAC file open: the technical summary, the two-channel waveform and the spectrogram lane below it with the same five-second region selected in both, the level readout for the cell under the pointer, and the spectrogram and playback controls](docs/images/overview.png)

## Status

This is an early release: **Phase 0 (foundation) and a first slice of Phase 1 (Audio Inspector)**. It does one thing end to end and is honest about the rest.

| Works today | Not built yet |
|---|---|
| Technical report from file *content* (container, codec, sample rate, channels, bit depth, bitrate, duration, tags, artwork) | Frequency spectrum |
| Integrity checks: extension vs. content, declared vs. present audio data, full-decode check, SHA-256 | Loudness, noise, clipping and other audio-health metrics |
| Waveform with true per-channel min/max at every zoom, down to single samples | Guided cleanup, filters, conversion |
| Spectrogram on the same timeline, with levels in dBFS | Pitch, tempo, key, Indian-music modules, transcription |
| Playback, region selection and loop | Folder scan and batch export in the web UI |
| Background jobs with progress, cancel and retry (web UI and API) | Results that survive a restart; pause and resume of jobs |
| Folder scan with CSV/JSON export and exact-duplicate detection (CLI) | Desktop app, browser extension |
| Local web UI, CLI and local HTTP API | |

The web UI lists every planned section and marks the unbuilt ones as planned. Nothing in the UI shows a placeholder number. See [ROADMAP.md](ROADMAP.md) for the full plan and what each phase must prove before it counts as done.

What the built parts do, and where they stop:

- **Integrity.** A WAV, RF64, Wave64 or AIFF file that holds less audio than its header declares is reported as truncated, with the exact number of missing bytes (and frames and seconds for PCM). Other formats have no such header field. Those that declare a duration (FLAC, MP4, Matroska) reveal missing audio as a duration mismatch after the full decode. An Ogg file can only show a missing end-of-stream page, and a cut between frames of an MP3 or raw AAC stream cannot be detected at all.
- **Bit depth and bitrate.** A stored bit depth is stated only for lossless codecs (G.711 is lossy; DSD is 1-bit). A bitrate is labelled as declared by the file or measured from packet sizes. A duration that FFprobe estimated from the bitrate, and that could not be confirmed from the header or the packets, is labelled as an estimate.
- **Waveform.** The file is decoded once. Every view, from the whole file to single samples, shows the true minimum and maximum of the decoded samples it covers.
- **Spectrogram.** Short-time Fourier transform with a Hann window; a full-scale sine reads 0 dBFS. Window size, channel, logarithmic or linear frequency axis and the displayed level range can be changed. The hop is fixed at a quarter of the window, and the UI always shows the whole band up to half the sample rate. Zoomed-out views show the maximum of what each cell covers, so a short event stays visible; the readout under the pointer says how many transform frames (time steps) and frequency bins a cell combines.
- **Jobs.** Decoding, encoding the playback proxy (see Playback below) and each spectrogram run in the background with a progress bar, a Cancel button and a retry after failure. Their results last until the file is closed or the service stops, except that only the two most recently used spectrograms of each file are kept; an older one is computed again when it is asked for.
- **Playback.** 8-, 16- and 24-bit PCM WAV, and FLAC up to 24 bits, play from the original bytes. Everything else plays from a 24-bit FLAC proxy encoded from the decoded audio, so that what you hear is on the timeline of what you see. Files with more than 8 channels are analysed but cannot be played, and the UI says so. Selection playback uses the browser's audio element: it is for listening, not for sample-accurate or seamless loops.

## Principles

- **Local-first.** Audio is processed on your computer. The service listens on `127.0.0.1` only and the UI makes no requests to any other host.
- **Non-destructive.** Analysis is read-only. Your original files are never modified or overwritten. `scan` checks its report paths before it starts: it never writes a report over a file it reads or over any name with a media extension, and replaces an existing report only with `--force`.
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

When you open a file in the browser, it is copied into a temporary workspace belonging to the local service, because a web page cannot read a file path directly. The service then decodes it once into the same workspace. The copy and everything derived from it are deleted when you close the file in the UI or stop the service. Closing the browser tab does not close the files; they are listed again when you reopen the page. Nothing leaves your machine.

Decoded audio is kept as 32-bit float, 4 bytes per sample per channel. For a ten-minute 48 kHz stereo file the decode cache measured 232 MB (230.4 MB of samples and 1.8 MB of peaks), and its spectrogram with the default window a further 77 MB. When the header gives a length, a file is refused before decoding starts if its decoded audio would exceed the limit below or would not leave enough free disk space; the same checks continue while the cache is written.

| Setting | Default | Meaning |
|---|---|---|
| `--port`, `--host` | `8765`, `127.0.0.1` | Where the service listens. Only loopback addresses are supported. |
| `--max-upload-mb` or `AWB_MAX_UPLOAD_MB` | 2048 | Largest file the web UI may open, in MiB. |
| `AWB_MAX_PCM_MB` | 65536 | Largest decoded-audio cache for one file, in MiB. |
| `AWB_MIN_FREE_MB` | 512 | Free disk space that must remain in the workspace, in MiB. |
| `AWB_WORKSPACE_DIR` | system temporary folder | Where the session workspace is created. |
| `AWB_STATIC_DIR` | `frontend/dist` in a source checkout | Folder holding the built web UI. |
| `AWB_FFMPEG`, `AWB_FFPROBE` | found on `PATH` | The FFmpeg programs to run. |

`serve` stops on Ctrl-C, on `SIGTERM` and when its terminal is closed; in each case running jobs are cancelled and the workspace is deleted. A workspace left behind by a service that crashed is removed at the next start. A limit that makes no sense (`--max-upload-mb 0`, `AWB_MAX_UPLOAD_MB=abc`) is refused with a one-line message. If no built web UI is found, `serve` says so, serves the API, and shows a page that gives the build command for a source checkout and, for an installed copy, `AWB_STATIC_DIR`.

## Command line

```bash
cd backend

# One file: technical report (add --deep to decode the whole stream and check integrity)
uv run audio-workbench probe recording.wav --deep
uv run audio-workbench probe recording.wav --json > report.json

# A folder: one row per file tried; a corrupt file gets an error row and the scan goes on
uv run audio-workbench scan ~/Music/session --recursive --csv session.csv --json session.json
```

What `scan` reads and writes:

- It tries files with a known media extension and counts the rest as skipped; `--all-files` tries everything. Names starting with a dot are skipped and counted. It descends into sub-folders only with `--recursive` and does not follow links to folders. A sub-folder that cannot be read gets a row of its own.
- A row is `ok` only if no error was found: a file without audio, with truncated data, whose first audio stream has no readable sample rate or channel count or, with `--deep`, with audio that does not decode is an `error` row.
- It never loads audio into memory. It processes a few files at a time (`--jobs`, default up to 4) and keeps one small record per file until the report is written, so memory grows with the number of files, not with their size.
- An existing report is replaced only with `--force`. Ctrl-C stops the scan and still writes the files finished so far. If a report cannot be written after the scan, the JSON goes to standard output instead.
- Exports contain paths relative to the scanned folder, never absolute paths. CSV cells that a spreadsheet would run as a formula are prefixed with an apostrophe.

`probe --json` prints the result envelope itself; with `--deep` it adds a `decode_check` object. Exit status is 0 when nothing is wrong, 1 when a file is unreadable or has an error-level finding (`probe`), the scan could not run or write its report (`scan`), or standard output could not be written, 2 for a usage error and 130 when interrupted. The details are in [docs/result-schema.md](docs/result-schema.md).

Example of what the inspector catches — an MP3 that was renamed to `.wav`:

```text
File:       really_mp3.wav  (49,572 bytes)
SHA-256:    cd9c5a7bef81d8c9779a68a537ad481c10d253c42cab02f32c9f35f3de519a60
Container:  mp3  (MP2/3 (MPEG audio layer 2/3), probe score 51)
Duration:   2.037551 s (container)
Stream 0:   mp3 [lossy]  44100 Hz  2 ch (stereo)  bit depth: n/a  bitrate: 192000 bps (declared by the stream)
            note: Lossy codec: there is no stored PCM bit depth. The decoder outputs 'fltp', which says nothing about the original recording precision.
Extension:  .wav -> mismatch
Tag:        encoder = Lavf60.16.100
Tag (stream 0): encoder = Lavc60.31
[warning] extension_mismatch: The file extension '.wav' does not match the detected container 'mp3' (expected one of .m2a, .mp1, .mp2, .mp3, .mpa, .mpga).
```

Tags are listed where the file stores them: Ogg files (Vorbis, Opus) keep theirs on the audio stream, and both the CLI and the Technical tab show them.

## Development

```bash
# Core engine and API
cd backend
uv sync
uv run pytest

# Web UI
cd ../frontend
npm ci
npm run typecheck && npm test
npm run dev        # hot reload at http://127.0.0.1:5173; proxies /api to the service on port 8765
```

To use a service on another port with the hot-reload server, set `AWB_SERVICE_URL`, for example `AWB_SERVICE_URL=http://127.0.0.1:8831 npm run dev`.

Tests create their audio fixtures at run time, with FFmpeg or byte by byte; no audio files are stored in the repository.

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) — components, data flow, security model
- [ROADMAP.md](ROADMAP.md) — phases, current status, acceptance criteria
- [TEST_PLAN.md](TEST_PLAN.md) — what is tested and what is not
- [docs/result-schema.md](docs/result-schema.md) — the versioned result format, the timebase, the local API and the exit statuses
- [docs/adr/](docs/adr/) — architecture decision records
- [docs/competitive-matrix.md](docs/competitive-matrix.md) — existing tools to learn from
- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) — dependencies and their licences

## Licence

Audio Workbench's own code is released under the [MIT Licence](LICENSE).

FFmpeg is required but is not bundled; it is installed separately and has its own licence, which depends on how your copy was built. Dependencies, and the rules this project follows for models and datasets added later, are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
