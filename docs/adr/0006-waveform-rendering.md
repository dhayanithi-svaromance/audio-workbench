# ADR 0006: Own canvas waveform on a shared timeline

Status: accepted (2026-12-08)

## Context

The specification requires one timeline and one selection shared by every time-based view, and forbids presenting processed or approximated data as a measurement. WaveSurfer.js 8 (BSD-3-Clause) was evaluated for the waveform. With precomputed peaks it draws each channel as a mirrored absolute-value envelope, so asymmetric signals, such as one with a DC offset, would be drawn as if they were symmetric. Its timeline state also lives inside the library.

## Decision

- Draw the waveform on a canvas in this project (`frontend/src/components/Waveform.tsx`), showing the true minimum and maximum sample for each pixel column, per channel.
- Keep timeline state (visible range, selection, playhead) in the application and put all time↔pixel↔bucket mapping in pure functions (`frontend/src/timeline.ts`) with unit tests.
- Future views (spectrogram, pitch curve, notes, annotations) reuse the same state and functions.

## Consequences

- One fewer dependency, and the picture matches the data.
- Interaction features (zoom, pan, selection, keyboard control) are this project's code to maintain.
- Sample-accurate zoom still needs the service to return finer peaks for the visible range; this is on the roadmap. (Amended 2026-12-09: done. The service answers waveform requests for any frame range from the decode cache of [ADR 0008](0008-decode-once-cache.md), down to one sample per bucket, and the spectrogram lane of [ADR 0009](0009-spectrogram.md) shares the same view, selection and playhead.)
