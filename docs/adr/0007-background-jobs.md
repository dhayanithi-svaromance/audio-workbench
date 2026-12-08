# ADR 0007: In-process job queue with polling

Status: accepted (2026-12-09)

## Context

Decoding a long file, encoding a playback proxy and computing a spectrogram take from a fraction of a second to minutes. In the first release the HTTP request that needed a result did the work, so a slow file blocked the request, there was no progress, nothing could be cancelled, and a failed decode was repeated by every request that followed.

The specification asks for a job queue with progress, cancellation and retry. The service is a single local process for a single user (ADR 0004).

## Decision

- Run long work as jobs inside the service process (`backend/src/audio_workbench/jobs.py`): a small pool of worker threads, no external broker, no database. NumPy and the FFmpeg subprocess release the interpreter lock, so threads are enough.
- A job has a kind (`decode`, `proxy`, `spectrogram`), a file, parameters, a state (`queued`, `running`, `succeeded`, `failed`, `cancelled`), a progress fraction that is `null` until a real one is known, a message, and an error with a stable code.
- `POST /api/files/{id}/jobs` is an idempotent "make sure this exists": it answers `200 {"ready": true}` when the product already exists, or `202` with the job that is making it. An identical request while a job is queued or running returns that job. Asking again after a failure or a cancel starts a new job; that is the retry.
- Requests for results never wait for work. If the product does not exist they answer `409` with a code (`decode_not_started`, `decode_pending`, …) or `422` with the error of the job that failed.
- Clients poll (`GET /api/jobs/{id}`, or `GET /api/jobs?since=<revision>` for everything that changed). No server-sent events or WebSocket.
- Cancelling is cooperative: the job checks a flag between blocks of work, and a hook kills the FFmpeg process so a blocked read ends at once. Closing a file cancels its jobs; the file's folder is deleted when the last job using it has let go.
- The newest request runs first, so what the user asked for last is not stuck behind older work.

## Consequences

- No new dependency and nothing to install or run beside the service.
- Jobs do not survive a restart. That is acceptable: everything they produce lives in the session workspace, which does not survive a restart either.
- Polling adds a request every 250 ms while a job runs. On the loopback interface this is negligible, and it keeps the client and the HTTP stack simple. If a future client needs push updates, the revision counter is the hook for it.
- Heavy analysis engines that must not share the service's Python environment (planned for later phases) will need worker processes; the job interface was kept independent of threads for that reason.
