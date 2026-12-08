# Test plan

## How to run

```bash
cd backend && uv run pytest                        # core engine, job queue, CLI, local API
cd ../frontend && npm run typecheck && npm test    # UI types and display logic
```

Both run in CI on every push to `main` and every pull request (Python 3.10 and 3.13, Node 20), followed by a build of the web UI. The backend tests need FFmpeg on the `PATH`.

There are no automated browser tests in the repository. The UI tests run in Node. They cover the pure functions the components are built on, some components called as functions or rendered to static HTML, and the rules in the stylesheet; nothing in them draws to a canvas or plays audio. See [Checked by hand](#checked-by-hand-for-this-release).

## Test corpus

No audio is stored in the repository. Every fixture is created when the tests run, so the corpus is reproducible and has no licence questions. There are three sources:

- `backend/tests/conftest.py` generates the shared fixtures in the table below with FFmpeg.
- `backend/tests/wavutil.py` writes WAV files sample by sample, with no encoder involved, so a test can demand that a decode returns exactly the samples that were written.
- `backend/tests/wavefiles.py` writes container headers byte by byte (RIFF/WAVE, RF64, Wave64, AIFF and AIFF-C, Ogg pages), so a test can cut, extend or corrupt a file at a known byte.

Individual tests also generate what they need with FFmpeg: multichannel FLAC and Vorbis, low-rate MP3, Ogg with stream tags, and others.

| Fixture | What it is | Used to check |
|---|---|---|
| `mono_s16_44k.wav` | 440 Hz sine, amplitude 0.5, 2 s, 16-bit mono | Exact technical values, exact frame count, peak ≈ 0.5 |
| `stereo_s24_48k.wav` | 24-bit stereo, 48 kHz | Bit depth, channel layout, per-channel peaks |
| `float32_48k.wav` | 32-bit float PCM | Float sample type |
| `tone.flac` | 24-bit FLAC | Stored bit depth of a lossless codec |
| `tone.mp3` | 192 kb/s MP3 | Lossy handling; encoder padding is not flagged as truncation |
| `silence.wav` | 1 s of digital silence | Zero peaks, no false warnings |
| `really_mp3.wav` | The MP3 with a `.wav` name | Extension mismatch detected from content |
| `truncated.flac` | A 10 s FLAC cut to 40 % of its bytes | `duration_mismatch` reported |
| `garbage.wav`, `empty.wav` | Non-audio bytes; zero bytes | Clean errors, no crash, no local paths in messages |

All of these are synthetic. They prove that the measurements are computed correctly; they say nothing about behaviour on real music or speech.

## What is covered

| Requirement | Covered by |
|---|---|
| FFprobe values agree with known fixtures | `test_probe.py` |
| Bit depth is stated only for lossless codecs; bitrate and duration say where they come from; unknown values are null, not zero | `test_probe.py`, `test_scan_export.py`, `test_cli.py` |
| Audio data missing from the end is measured exactly from the header (WAV, RF64, Wave64, AIFF); a streamed WAV is not called truncated; a missing Ogg end-of-stream page is a warning; a WAV whose data chunk declares less audio than follows it is reported (`undeclared_data`) | `test_container_check.py`, `test_probe.py` |
| Headerless raw formats are reported as assumptions, not facts | `test_probe.py` |
| FFmpeg and FFprobe open the named file and nothing else: playlists, concat scripts, image-sequence patterns and synthesised audio are refused | `test_media.py` (each attack is first shown to work against plain `ffprobe` on the installed build, otherwise that case is skipped), `test_decode.py` |
| Frequency and cents calculations pass known-value tests | `test_maths.py` (octave, fifth = 701.955 c, semitone = 100 c, invalid input) |
| Time conversions are exact | `test_maths.py` (frame↔second round trip), `timeline.test.ts` |
| Sources are never modified | `test_probe.py`, `test_container_check.py`, `test_decode.py`, `test_api.py` compare the file before and after |
| A report is never written over a scanned file or a media file, and over another existing file only with `--force` | `test_cli.py`, `test_scan_export.py` |
| A failed file does not stop the folder; the report does not depend on the number of parallel jobs | `test_scan_export.py`, `test_cli.py` |
| Cancellation keeps earlier results | `test_scan_export.py`, `test_decode.py`, `test_cli.py` (Ctrl-C during a scan) |
| Exported CSV / JSON is valid and round-trips, including CR and LF inside cells; no CSV cell starts a formula, and the guard is reversible | `test_scan_export.py` |
| Corrupt, truncated and mislabelled files | `test_probe.py`, `test_decode.py`, `test_api.py` |
| No absolute paths in reports or errors | `test_probe.py`, `test_scan_export.py`, `test_api.py`, `test_media.py`, `test_jobs.py` |
| Hostile file names are not treated as options or protocols | `test_probe.py`, `test_media.py` |
| Terminal output carries no escape sequences from file names or tags; JSON printed to standard output by `probe --json` and by `scan` (also when it hands over a report it could not write) writes bidirectional-override, C1 and DEL characters as escapes; names that are not UTF-8 do not stop `probe` or `scan` | `test_cli.py`, `test_media.py`, `test_probe.py`, `test_scan_export.py` |
| CLI exit statuses, one-line errors, `probe --json` shape; output that cannot be written to standard output is exit status 1 | `test_cli.py` |
| `serve` rejects senseless limits, stops cleanly on a signal and removes its workspace; a workspace left by a dead service is swept | `test_cli.py`, `test_api.py` |
| Streaming peak computation equals a direct computation; the per-channel extremes, peak reduction and peak rounding equal reference implementations (NaN, infinities, ties, denormals, the float32 extremes) | `test_decode.py` (random data, irregular chunk sizes) |
| Every channel is decoded bit-exactly, unmixed, for 18 declared layouts of up to 8 channels and for undeclared layouts of up to 32 channels; more than 64 channels is refused with a reason | `test_decode.py` |
| Non-finite samples are counted and replaced; a finite 64-bit float sample beyond the 32-bit range is not called NaN or infinity; samples above full scale are reported, not hidden | `test_decode.py`, `test_api.py` |
| Lossy encoder padding is not flagged as a duration mismatch; a missing second is. Durations taken from timestamps (MPEG-TS, Ogg, chained Ogg) and Matroska audio that starts after 0 are not called a mismatch; a cut Matroska file still is; the probe does not call late-starting Matroska audio truncated either | `test_decode.py`, `test_probe.py` |
| A decoder killed by a signal from outside is a failure (`decoder_killed`), not a short file; a cancel that kills it stays a cancel | `test_decode.py` |
| Decode cache: waveform views are exact at every zoom, and fine views read in bounded blocks give the same result; size and free-space limits; a truncated cache is detected; a cache whose files are gone or cut short is noticed by every request and job that needs it, and is decoded again on request | `test_pcmstore.py`, `test_api.py` |
| Job queue: progress, cancel while queued and while running, cancel racing completion, cancel hook for blocking reads, deduplication and retry, newest request first, bounded history, jobs of a closed file leaving the history when they end, pollers told which jobs left the list (and to resync when too far behind), shutdown, many threads at once | `test_jobs.py` (no sleeps: the tests use gates and an inline mode) |
| Jobs through the API: listing, cancel, retry, the error code of a failed job, closing a file while its job runs | `test_api.py` |
| Spectrogram known answers: frame geometry, a bin-centre sine at 0 dBFS, scalloping between bins, DC and Nyquist not doubled, an impulse in the right column, two tones 100 dB apart, levels above full scale, the 16-bit dither floor, the level-code quantiser | `test_spectrogram.py` (NumPy only, no FFmpeg) |
| Spectrogram tiles equal a brute-force maximum at every zoom and do not change when panned; channels never cancel; results do not depend on the thread count; cancel and limits leave no files | `test_spectrogram.py` |
| Spectrogram through the API, including an antiphase stereo file; only two spectrograms kept per file; deleting an evicted one never touches its rebuild; one whose files can no longer be read is computed again on request; the log-scale lower frequency has a floor | `test_api.py` |
| Playback: proxy has the same sample count as the analysis and carries every channel unmixed; refused above 8 channels; originals a browser cannot play are not offered; clipping in the proxy is disclosed | `test_api.py` |
| Service rejects foreign `Host` headers, state-changing requests from other web pages, wrong content types, oversized uploads, other request bodies over 64 KiB, and uploads or decodes that cannot fit on the disk | `test_api.py` |
| Byte-range requests work for playback, and `HEAD` for the original file; a wrong method, unusual ones such as TRACE included, gets `405` with the methods the route takes; the OpenAPI description declares the error body | `test_api.py` |
| No page loads third-party scripts; every response forbids framing and cross-origin embedding; `index.html` is revalidated, hashed assets are cached and a missing asset is not, and a revalidated one keeps its long life; an unexpected error is a `500` with the usual body and headers; without a built UI the root page explains itself | `test_api.py` |
| The licence text is inside the Python package | `test_packaging.py` (needs Python 3.11 or newer; skipped on 3.10) |

Web UI logic, tested in Node with Vitest:

| File | What it checks |
|---|---|
| `timeline.test.ts` | Time↔pixel↔bucket mapping, zoom and pan limits, following the playhead |
| `waveformDetail.test.ts` | When a zoomed view needs finer data from the service and for which range |
| `spectrogram.test.ts` | Level codes to dBFS and to colours, the window sizes offered, tile requests and placement, the frequency axis, what the cell under the pointer covers, the row-to-bin mapping against cases stored in `spectrogram.fixtures.json`, and the one-retry budget for a lost decode or spectrogram, and a user's Try again restoring it |
| `playback.test.ts`, `selectionEdit.test.ts`, `playerEngine.test.ts` | Rules for playing and looping a selection; editing a selection by typing; the player against a stand-in audio element and clock (loading, play and pause, the selection end and loop without animation frames) |
| `waveformKeys.test.ts`, `colourScheme.test.ts` | Keys on the waveform, with Ctrl, ⌘ and Alt combinations left to the browser; following the system's light or dark scheme |
| `api.test.ts`, `serviceState.test.ts`, `session.test.ts` | An unreachable service is reported in plain words; closing a file; listing the files the service holds; the service state the page keeps; health checks, opening and closing, and files closed or opened in another tab, against a stand-in service and clock |
| `jobs.test.ts` | Following a job to its end, failures and cancels, a forgotten job, aborts, a job started for a request abandoned before its answer, and checks on spectrogram tiles |
| `fileList.test.ts`, `droppedFiles.test.ts`, `summary.test.ts`, `format.test.ts`, `reportExport.test.ts` | The list of open files and its sync with the service after a reload or restart; dropped folders are named, not sent; how the duration in the header is labelled; number and unit formatting; the exported technical report |
| `App.test.ts`, `components/FileView.test.ts`, `components/SelectionFields.test.ts`, `components/TechnicalPanel.test.ts`, `components/Transport.test.ts` | The page, the file header, the Start and End fields, the technical panel and its export button, and the transport, rendered or called without a browser |
| `styles.test.ts` | Contrast of field edges and the playhead (at least 3:1 in both colour schemes); the word 'planned' stays visible at every width |

`spectrogram.fixtures.json` holds outputs of the Python row-mapping and default-window functions. Only the TypeScript test reads it; no test regenerates it from the Python engine. For this release the six row-mapping cases were recomputed with `audio_workbench.spectrogram.row_bins` and agree.

## Checked by hand for this release

The built web UI was exercised in headless Chromium against the running service, by scripts that are not in the repository:

- opening three files at once (an MP3, a 10-channel WAV and a text file): the waveform and the spectrogram were drawn for both audio files, the text file was listed as unreadable without blocking the others, and the 10-channel file stated why it has no playback;
- dragging a selection on the waveform (the Start and End fields followed it) and reading the level readout for the cell under the pointer on the spectrogram;
- the Technical tab of an Ogg Vorbis file, which listed the tags stored on its audio stream;
- a ten-minute 48 kHz stereo FLAC file: cancelling the decode with its Cancel button, starting it again, and pressing Zoom in until the waveform showed individual samples;
- a 400-pixel-wide viewport, both when a file is opened at that width and when the window is narrowed from 1280 pixels with a file open (three runs): the page did not scroll sideways.

During these runs the page made no request to any host other than `127.0.0.1`.

Not checked this way: audible playback, keyboard control and touch gestures.

## Not covered yet

- Automated browser tests for the UI. Drawing and pointer interaction are checked by hand only; audible playback, keyboard control and touch gestures are not checked in a browser at all.
- macOS and Windows.
- Files with several audio streams; video containers beyond the bitrate and duration cases in `test_probe.py`.
- Very long files (hours) and very large files. Memory use is bounded by design but not measured in a test, and no test measures speed.
- Behaviour under a full disk beyond the simulated limits in `test_api.py` and `test_pcmstore.py`.
- Real recordings: speech, dense mixes, percussion, Indian classical passages.
- Resampling, filtering and padding. Nothing in this release resamples, filters or pads, so there is nothing to test; these tests must arrive with the features in Phase 2.
- Level-matched A/B preview and noise-reduction quality (Phase 2).
- Music-analysis accuracy. Phase 3 must add a benchmark with ground truth, defined splits and metrics before any accuracy claim is made.

## Rules for new tests

- A new analysis needs a known-answer test: a signal whose correct result is known in advance.
- Anything that changes sample positions (resampling, chunking, padding) needs a test proving that timestamps still map to the original frames.
- Anything that writes audio needs a test proving the source is byte-identical afterwards.
- Synthetic tests are not evidence of accuracy on real music. Say so wherever results are reported.
