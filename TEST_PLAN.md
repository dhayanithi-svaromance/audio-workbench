# Test plan

## How to run

```bash
cd backend  && uv run pytest                      # core engine, CLI helpers, local API
cd frontend && npm run typecheck && npm test      # UI types and timeline/format logic
```

Both run in CI on every push and pull request (Python 3.10 and 3.13, Node 20).

## Test corpus

No audio is stored in the repository. `backend/tests/conftest.py` generates every fixture with FFmpeg when the tests start, so the corpus is reproducible and has no licence questions.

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

| Requirement (specification §18) | Covered by |
|---|---|
| FFprobe values agree with known fixtures | `test_probe.py` |
| Frequency and cents calculations pass known-value tests | `test_maths.py` (octave, fifth = 701.955 c, semitone = 100 c, invalid input) |
| Time conversions are exact | `test_maths.py` (frame↔second round trip at six sample rates), `timeline.test.ts` |
| Sources are never modified | `test_probe.py`, `test_decode.py`, `test_api.py` compare SHA-256, size and mtime before and after |
| A failed file does not stop the folder | `test_scan_export.py` |
| Cancellation keeps earlier results | `test_scan_export.py`, `test_decode.py` |
| Exported CSV / JSON is valid and round-trips | `test_scan_export.py` |
| Corrupt, truncated and mislabelled files | `test_probe.py`, `test_decode.py`, `test_api.py` |
| No absolute paths in reports or errors | `test_probe.py`, `test_scan_export.py`, `test_api.py` |
| Hostile file names are not treated as options | `test_probe.py` |
| Streaming peak computation equals a direct computation | `test_decode.py` (random data, irregular chunk sizes) |
| Playback proxy has the same sample count as the analysis | `test_api.py` |
| Service rejects foreign `Host` headers, wrong content types, oversized uploads | `test_api.py` |
| Byte-range requests work for playback | `test_api.py` |

## Checked by hand for this release

The web UI was exercised in headless Chromium against the running service: opening four files at once (one corrupt), drag-selection, playing a selection, keyboard seeking, zoom, the Technical tab, and a 400-pixel-wide viewport. During that run the page made no request to any host other than `127.0.0.1`.

These browser checks are not yet automated in the repository.

## Not covered yet

- Automated browser tests for the UI.
- macOS and Windows.
- Multichannel layouts beyond stereo, files with several audio streams, video containers.
- Very long files (hours) and very large files; memory use is bounded by design but not measured in a test.
- Real recordings: speech, dense mixes, percussion, Indian classical passages.
- Resampling, filtering and padding. Nothing in this release resamples, filters or pads, so there is nothing to test; these tests must arrive with the features in Phase 2.
- Level-matched A/B preview and noise-reduction quality (Phase 2).
- Music-analysis accuracy. Phase 3 must add a benchmark with ground truth, defined splits and metrics before any accuracy claim is made.

## Rules for new tests

- A new analysis needs a known-answer test: a signal whose correct result is known in advance.
- Anything that changes sample positions (resampling, chunking, padding) needs a test proving that timestamps still map to the original frames.
- Anything that writes audio needs a test proving the source is byte-identical afterwards.
- Synthetic tests are not evidence of accuracy on real music. Say so wherever results are reported.
