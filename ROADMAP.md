# Roadmap

Work proceeds in phases. A phase is done only when its user workflow works end to end, automated tests pass, errors and cancellation are handled, documentation and licence notes are updated, and no earlier phase has regressed.

Legend: ✅ done · 🟡 partly done · ⬜ not started

## Where things stand

| Phase | Scope | Status |
|---|---|---|
| 0 | Foundation | ✅ |
| 1 | Audio Inspector MVP | 🟡 |
| 2 | Audio Health and guided cleanup | ⬜ |
| 3 | Music analysis | ⬜ |
| 4 | Indian music research modules | ⬜ |
| 5 | Transcription and dataset workflows | ⬜ |
| 6 | Desktop app, browser extension, public API | ⬜ |

## Phase 0 — Foundation ✅

- ✅ Environment inspected (Linux, Python 3.13, Node 20, FFmpeg 6.1); no existing code to reuse
- ✅ Architecture decision records ([docs/adr/](docs/adr/))
- ✅ Dependency and licence inventory ([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md))
- ✅ Result schema and timebase conventions ([docs/result-schema.md](docs/result-schema.md))
- ✅ End-to-end file-ingestion test (API test opens, probes, decodes and closes a file)
- ✅ Continuous integration for the core and the UI

Ongoing alongside the phases, not a Phase 0 gate:

- 🟡 Competitive matrix: structure and licence notes in place; hands-on evaluation of each tool still to do ([docs/competitive-matrix.md](docs/competitive-matrix.md))

## Phase 1 — Audio Inspector MVP 🟡

| Item | Status | Notes |
|---|---|---|
| Single-file drag-and-drop and file picker | ✅ | |
| Multi-file selection | ✅ | Files open one after another; a failed file does not block the rest |
| FFprobe technical report | ✅ | Container, codec, profile, rate, channels, bit depth, bitrate, duration, tags, artwork |
| File integrity and metadata checks | ✅ | Extension vs. content, declared vs. present audio data (WAV, RF64, Wave64, AIFF), full-decode check, SHA-256. Formats without a declared length cannot reveal every truncation; each report says which |
| Waveform | ✅ | True per-channel min/max at every zoom, down to single samples, read from one decode per file |
| Playback and region selection | ✅ | Play, seek, select, loop selection, keyboard control. No playback above 8 channels. Audible playback and keyboard control have not been checked in a browser yet ([TEST_PLAN.md](TEST_PLAN.md)) |
| Folder scan | 🟡 | CLI only (`scan`, recursive by opt-in). Not in the web UI |
| CSV / JSON export | 🟡 | Batch CSV and JSON from the CLI; per-file JSON from the UI. No batch export in the UI |
| Duplicate detection | 🟡 | Exact duplicates by SHA-256. Audio fingerprinting not started |
| Spectrogram | ✅ | On the waveform's timeline and selection; levels in dBFS; window size, channel, log or linear axis and level range selectable. Hop fixed at a quarter of the window; no zoom on the frequency axis |
| Frequency spectrum | ⬜ | |
| Conversion to WAV / FLAC / MP3 | ⬜ | |
| Job queue: progress, cancel, retry, resume | 🟡 | Progress, cancel and retry for decode, playback proxy and spectrogram in the service and the web UI. No pause or resume; jobs do not survive a restart; folder scans do not use the queue |
| Result cache keyed by hash + configuration | ⬜ | Decoded audio and spectrograms are cached on disk per opened file for the session only. Nothing is keyed by content hash and nothing survives a restart |

**Next steps, in order**

1. SQLite for jobs and cached results, keyed by content hash and configuration, so that results survive a restart.
2. Frequency spectrum on the shared timeline, with FFT zero-padding labelled as display interpolation.
3. Folder scan and batch table in the web UI, with CSV/JSON export.
4. Conversion to WAV / FLAC / MP3 as new derivative files, with lossy-to-lossless warnings.
5. Generate the UI's TypeScript types from the service's OpenAPI description.

## Phase 2 — Audio Health and guided cleanup ⬜

- Sample peak, true peak, RMS, integrated / short-term / momentary loudness, loudness range, crest factor, DC offset, clipping
- Noise floor from a user-selected noise-only region; an explicit "unavailable / uncertain" state otherwise; SNR only when signal and noise can be separated
- Hum, hiss, rumble and click indicators based on measured spectral evidence
- Stereo correlation, phase and mono-compatibility checks
- Recommendations that state observation, evidence, suggested operation, reason and risk
- Previewable high-pass, low-pass, notch, bell, shelf and denoise operations with level-matched A/B
- Processing recipes and derivative export; the original is never overwritten
- The five distinct kinds of padding, each named separately and covered by tests

## Phase 3 — Music analysis ⬜

- F0 tracking with voiced/unvoiced and confidence; raw and smoothed curves kept separately
- Tempo with half/double-time candidates, beats and onsets
- Key and scale as ranked candidates; chroma
- Tuning reference, frequency ratios and cents (the maths is already in `maths.py` with tests)
- Note events as a separate, editable interpretation of the pitch curve
- Batch analysis

Engine choice needs a benchmark first. Essentia is AGPLv3 and may only be an optional adapter ([ADR 0005](docs/adr/0005-licensing.md)).

## Phase 4 — Indian music research modules ⬜

- Tonic (Sa) estimation with user correction; swara labelling relative to the tonic
- Shruti / cents views with configurable reference systems
- Raga and Pann candidates with ranking, evidence and an "insufficient evidence" state
- Gamaka contour visualisation; motif search; tala analysis
- Manual annotation and model comparison

## Phase 5 — Transcription and dataset workflows ⬜

- Audio-to-MIDI, MusicXML output and a correction interface
- Score-image recognition
- Dataset explorer and advanced batch exports

## Phase 6 — Product ecosystem ⬜

- Desktop packaging, including a licence review of any bundled FFmpeg
- Browser extension with explicit capture permission
- Optional hosted processing with clear upload, retention and deletion rules
- Public API, model manager and plugin registry

## MVP acceptance criteria

The first usable release is complete when every line below is ✅.

| Criterion | Status |
|---|---|
| Drag in one supported file and inspect its technical properties | ✅ |
| Select a folder and get a table of file properties without loading the folder into memory | 🟡 CLI only |
| Play audio and inspect a waveform **and spectrogram** on a shared timeline | ✅ |
| Inspect the spectrum and basic audio-health metrics | ⬜ |
| Distinguish a measured noise floor from an uncertain estimate | ⬜ |
| Suggest a plausible cleanup operation and explain its risk | ⬜ |
| Preview an operation before applying it | ⬜ |
| The original file is never overwritten | ✅ enforced by tests |
| A processed derivative has a saved recipe and accurate output properties | ⬜ |
| Export a batch report in CSV and JSON | 🟡 CLI only |
| A failed or corrupt file does not crash the job | ✅ |
| All outputs disclose the engine, method and important limitations | ✅ |
