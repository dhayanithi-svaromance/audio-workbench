# ADR 0001: Shared Python core with thin clients

Status: accepted (2026-12-08)

## Context

The product will have a web UI, a CLI, a desktop app and a browser extension. If each implemented its own analysis, results would differ between clients and every fix would be made several times.

## Decision

All analysis lives in one Python package, `audio_workbench`. Clients are thin:

- the CLI calls the package directly;
- the web UI calls a local FastAPI service that wraps the package;
- a future desktop shell packages the same service as a sidecar;
- a future browser extension sends captured audio to the same service.

Python was chosen because the MIR and DSP ecosystem the roadmap depends on (NumPy, SciPy, librosa, pitch and transcription models) is Python-first. React with TypeScript was chosen for the UI because it is widely known and well suited to interactive timeline views.

## Consequences

- One result schema and one timebase for every client.
- Using the web UI requires running a local process. A browser-only mode is not offered; the specification says it must not weaken local batch processing.
- Heavy work must stay off the UI thread and, later, move into a job queue. (Amended 2026-12-09: the service now runs decoding, the playback proxy and spectrograms as jobs; see [ADR 0007](0007-background-jobs.md).)
