# ADR 0004: Local service and browser file access

Status: accepted (2026-12-08)

## Context

A web page cannot read a local path. It only receives file contents after the user picks or drops a file. The core, however, needs a real file for FFmpeg. The service also must not become a way for other web pages to read the user's disk.

## Decision

- The UI streams the chosen file's bytes to the local service (`POST /api/files`, raw `application/octet-stream` body). The service writes them to a temporary per-session workspace and hashes them as they arrive.
- The copy is deleted when the file is closed or the service stops. The user's original is not involved after the browser has read it.
- **No API endpoint accepts a filesystem path.** Folder scanning by path is available from the CLI, where the user already has shell access.
- The service binds to `127.0.0.1`, accepts only loopback `Host` headers, and sends no CORS headers.
- Uploads are limited in size (default 2 GiB).

Amended 2026-12-09: other web pages cannot act through the service either. A request with any method but `GET`, `HEAD` and `OPTIONS` whose `Origin` header is not `http://` followed by its own `Host` header is refused with `403 cross_origin`. Every response except a `500` from an unexpected internal error forbids framing (`Content-Security-Policy: frame-ancestors 'none'`, `X-Frame-Options: DENY`) and embedding by another origin (`Cross-Origin-Resource-Policy: same-origin`). Request bodies other than the upload are limited to 64 KiB.

## Consequences

- Opening a file in the UI temporarily uses disk space equal to the file size. (Amended 2026-12-09: plus the decode cache of [ADR 0008](0008-decode-once-cache.md), 4 bytes per sample per channel, and any spectrograms and playback proxy made from it. All of it is deleted with the copy.)
- Folder scanning in the UI is not available yet. It needs either a desktop shell with a native folder picker (planned) or a per-file streamed workflow through the browser's directory picker.
- "Upload" here means a copy between two programs on the same computer. The UI says so, because users reasonably read "upload" as "sent to the internet".
