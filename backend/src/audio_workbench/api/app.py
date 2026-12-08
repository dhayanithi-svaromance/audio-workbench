"""Local HTTP service used by the web UI.

Security model (docs/adr/0004-local-service-and-file-access.md):
* Binds to 127.0.0.1 by default; Host header restricted to loopback names
  (protects against DNS-rebinding attacks from web pages).
* No endpoint accepts a local filesystem path. Files arrive only through an
  explicit user action in the UI (file picker / drag-and-drop) and are copied
  into a temporary session workspace.
* No CORS headers are sent, so other origins cannot read responses.
* No page served by the service loads anything from another origin (the
  interactive API documentation pages, which use a CDN, are switched off).

Long work (decode, playback proxy, spectrogram) runs in background jobs; see
``jobs.py`` and docs/adr/0007-job-queue.md. Requests never wait for a job: they
either return finished data or say, with a stable ``code``, what is missing.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from .. import __version__
from ..jobs import JobManager
from ..media import MediaToolError, tool_version
from ..probe import ProbeError
from ..schema import SCHEMA_VERSION
from ..spectrogram import MAX_TILE_COLUMNS, MAX_TILE_ROWS
from .workspace import OpenFile, Problem, Workspace, sweep_stale_workspaces

DEFAULT_MAX_UPLOAD_MB = 2048
MIN_BUCKETS, MAX_BUCKETS = 16, 20000
UPLOAD_FLUSH_BYTES = 1024 * 1024
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")

MEDIA_TYPES = {"wav": "audio/wav", "flac": "audio/flac"}

NO_UI_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Audio Workbench</title>
<body style="font-family:system-ui,sans-serif;max-width:40rem;margin:3rem auto;line-height:1.5">
<h1>Audio Workbench service is running</h1>
<p>The web interface has not been built, so there is nothing to show here yet.</p>
<p>From a source checkout, run <code>npm ci</code> and <code>npm run build</code> in the <code>frontend</code>
folder and restart the service, or set <code>AWB_STATIC_DIR</code> to a folder containing the built interface.</p>
<p>The API is available under <code>/api</code>; try <a href="/api/health">/api/health</a>.</p></body></html>"""


class EnsureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["decode", "proxy", "spectrogram"]
    params: dict[str, Any] = Field(default_factory=dict)


class MissingFileSafeResponse(FileResponse):
    """A file response that answers 404, not 500, if the file was deleted just before it is sent."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not os.path.isfile(self.path):
            await _problem_response(Problem(404, "file_not_open", "File not open in this session"))(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


def _problem_response(problem: Problem) -> JSONResponse:
    return JSONResponse(
        status_code=problem.status,
        content={"detail": problem.detail, "code": problem.code, "job": problem.job},
        headers={"Cache-Control": "no-store"},
    )


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a whole number, got {raw!r}") from exc
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}, got {value}")
    return value


def create_app(
    *,
    max_upload_mb: int | None = None,
    static_dir: Path | None = None,
    job_workers: int | None = None,
    allowed_hosts: Sequence[str] = LOOPBACK_HOSTS,
    workspace_parent: Path | None = None,
) -> FastAPI:
    """Build the service. ``job_workers=0`` runs no worker threads (tests drive jobs with ``run_pending``)."""
    if max_upload_mb is not None and max_upload_mb < 1:
        raise ValueError("max_upload_mb must be at least 1")
    limit_mb = max_upload_mb if max_upload_mb is not None else _env_int("AWB_MAX_UPLOAD_MB", DEFAULT_MAX_UPLOAD_MB, minimum=1)
    min_free_mb = _env_int("AWB_MIN_FREE_MB", 512)
    max_pcm_mb = _env_int("AWB_MAX_PCM_MB", 64 * 1024, minimum=1)
    parent = workspace_parent or (Path(os.environ["AWB_WORKSPACE_DIR"]) if os.environ.get("AWB_WORKSPACE_DIR") else None)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        sweep_stale_workspaces(parent)
        jobs = JobManager(workers=job_workers)
        app.state.jobs = jobs
        app.state.workspace = Workspace(
            max_upload_bytes=limit_mb * 1024 * 1024, jobs=jobs, root=parent,
            min_free_bytes=min_free_mb * 1024 * 1024, max_pcm_bytes=max_pcm_mb * 1024 * 1024,
        )
        try:
            yield
        finally:
            await run_in_threadpool(jobs.shutdown, 5.0)
            await run_in_threadpool(app.state.workspace.close)

    app = FastAPI(
        title="Audio Workbench local service", version=__version__, lifespan=lifespan,
        docs_url=None, redoc_url=None, openapi_url="/api/openapi.json",
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))

    @app.exception_handler(Problem)
    async def on_problem(request: Request, exc: Problem) -> JSONResponse:
        return _problem_response(exc)

    @app.exception_handler(StarletteHTTPException)
    async def on_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        codes = {404: "not_found", 405: "method_not_allowed"}
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": str(exc.detail), "code": codes.get(exc.status_code, "http_error"), "job": None},
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        parts = []
        for err in exc.errors():
            where = ".".join(str(p) for p in err.get("loc", ()) if p not in ("query", "body", "path"))
            parts.append(f"{where}: {err.get('msg', 'invalid')}" if where else str(err.get("msg", "invalid")))
        return JSONResponse(
            status_code=422,
            content={"detail": "; ".join(parts) or "Invalid request", "code": "invalid_parameter", "job": None},
        )

    def ws(request: Request) -> Workspace:
        return request.app.state.workspace

    def get_file(request: Request, file_id: str) -> OpenFile:
        of = ws(request).get(file_id)
        if of is None:
            raise Problem(404, "file_not_open", "File not open in this session")
        return of

    def file_payload(of: OpenFile) -> dict[str, Any]:
        return {
            "file_id": of.file_id,
            "display_name": of.display_name,
            "technical": of.technical.model_dump(mode="json"),
            "playback": of.playback(),
            "decoded": of.pcm is not None,
        }

    @app.get("/api/health")
    def health(request: Request) -> dict[str, Any]:
        tools: dict[str, str] = {}
        for name in ("ffmpeg", "ffprobe"):
            try:
                tools[name] = tool_version(name)
            except MediaToolError as exc:
                tools[name] = f"unavailable: {exc}"
        return {
            "status": "ok",
            "version": __version__,
            "schema_version": SCHEMA_VERSION,
            "tools": tools,
            "max_upload_bytes": ws(request).max_upload_bytes,
            "processing": "local",
        }

    # ------------------------------------------------------------------ files
    @app.post("/api/files", status_code=201)
    async def open_file(request: Request, name: str = Query(..., min_length=1, max_length=1024)) -> dict[str, Any]:
        """Receive the raw bytes of a user-selected file (``Content-Type: application/octet-stream``)."""
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/octet-stream":
            raise Problem(415, "unsupported_media_type", "Send the file body as application/octet-stream")
        workspace = ws(request)
        declared = request.headers.get("content-length")
        if declared and declared.isdigit():
            if int(declared) > workspace.max_upload_bytes:
                raise Problem(413, "file_too_large", workspace.limit_message())
            free = workspace.free_bytes()
            if free is not None and int(declared) > free - workspace.guard.min_free_bytes:
                raise Problem(507, "workspace_full", "Not enough free disk space in the session workspace to open this file.")

        file_id, display, dest = workspace.reserve(name)
        digest = hashlib.sha256()
        written = 0

        def flush(parts: list[bytes], out: Any) -> None:
            data = b"".join(parts)
            digest.update(data)
            out.write(data)

        def discard_later() -> None:
            # Deleting a large partial upload can take a while; never do it on the event loop.
            threading.Thread(target=workspace.discard_slot, args=(file_id,), daemon=True).start()

        try:
            out = await run_in_threadpool(open, dest, "wb")
            try:
                pending: list[bytes] = []
                size = 0
                async for chunk in request.stream():
                    written += len(chunk)
                    if written > workspace.max_upload_bytes:
                        raise Problem(413, "file_too_large", workspace.limit_message())
                    pending.append(chunk)
                    size += len(chunk)
                    if size >= UPLOAD_FLUSH_BYTES:
                        await run_in_threadpool(flush, pending, out)
                        pending, size = [], 0
                if pending:
                    await run_in_threadpool(flush, pending, out)
            finally:
                out.close()
        except ClientDisconnect:
            discard_later()
            raise Problem(400, "upload_aborted", "The upload was interrupted") from None
        except OSError as exc:
            discard_later()
            raise Problem(507, "workspace_full", f"The file could not be stored in the session workspace ({type(exc).__name__}).") from None
        except BaseException:
            discard_later()
            raise
        if written == 0:
            discard_later()
            raise Problem(400, "empty_file", "The file is empty")
        try:
            of = await run_in_threadpool(workspace.register, file_id, display, dest, digest.hexdigest())
        except ProbeError as exc:
            raise Problem(422, "not_media", f"Not readable as audio/media: {exc}") from exc
        except MediaToolError as exc:
            raise Problem(503, "media_tool_unavailable", str(exc)) from exc
        return file_payload(of)

    @app.get("/api/files")
    def list_files(request: Request) -> list[dict[str, Any]]:
        return [
            {"file_id": of.file_id, "display_name": of.display_name, "sha256": of.technical.source.sha256}
            for of in ws(request).list()
        ]

    @app.get("/api/files/{file_id}")
    def file_detail(request: Request, file_id: str) -> dict[str, Any]:
        return file_payload(get_file(request, file_id))

    @app.delete("/api/files/{file_id}", status_code=204)
    def close_file(request: Request, file_id: str) -> Response:
        if not ws(request).remove(file_id):
            raise Problem(404, "file_not_open", "File not open in this session")
        return Response(status_code=204)

    # ------------------------------------------------------------------- jobs
    @app.post("/api/files/{file_id}/jobs")
    def ensure_job(request: Request, file_id: str, body: EnsureRequest) -> JSONResponse:
        """Make sure a derived product (decode, proxy, spectrogram) exists or is being made.

        200 ``{"ready": true}`` when it already exists, 202 ``{"ready": false, "job": ...}`` when a job
        is queued or running. Safe to repeat; repeating after a failure or a cancel starts a new job.
        """
        of = get_file(request, file_id)
        ready, job = ws(request).ensure(of, body.kind, body.params)
        return JSONResponse(status_code=200 if ready else 202, content={"ready": ready, "job": job})

    @app.get("/api/jobs")
    def list_jobs(
        request: Request, file_id: str | None = Query(None, max_length=64), since: int | None = Query(None, ge=0)
    ) -> dict[str, Any]:
        """Jobs changed after revision ``since`` (all jobs when omitted), plus the current revision."""
        return request.app.state.jobs.list(file_id=file_id, since=since)

    @app.get("/api/jobs/{job_id}")
    def job_detail(request: Request, job_id: str) -> dict[str, Any]:
        view = request.app.state.jobs.get(job_id)
        if view is None:
            raise Problem(404, "job_not_found", "No such job in this session")
        return view

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(request: Request, job_id: str) -> dict[str, Any]:
        view = request.app.state.jobs.cancel(job_id)
        if view is None:
            raise Problem(404, "job_not_found", "No such job in this session")
        return view

    # ---------------------------------------------------------------- results
    @app.get("/api/files/{file_id}/waveform")
    def waveform(
        request: Request,
        file_id: str,
        buckets: int = Query(4000, ge=MIN_BUCKETS, le=MAX_BUCKETS),
        start_frame: int | None = Query(None, ge=0),
        end_frame: int | None = Query(None, ge=0),
    ) -> dict[str, Any]:
        """Exact min/max buckets for frames ``[start_frame, end_frame)`` (default: the whole stream)."""
        of = get_file(request, file_id)
        env = ws(request).waveform(of, buckets=buckets, start_frame=start_frame, end_frame=end_frame)
        return env.model_dump(mode="json")

    @app.get("/api/files/{file_id}/spectrogram")
    def spectrogram(
        request: Request, file_id: str, n_fft: int | None = Query(None), channel: str = Query("max", max_length=8)
    ) -> dict[str, Any]:
        of = get_file(request, file_id)
        return ws(request).spectrogram_info(of, {"n_fft": n_fft, "channel": channel}).model_dump(mode="json")

    @app.get("/api/files/{file_id}/spectrogram/tile")
    def spectrogram_tile(
        request: Request,
        file_id: str,
        start_sample: int = Query(..., ge=0),
        end_sample: int = Query(..., ge=1),
        max_columns: int = Query(..., ge=1, le=MAX_TILE_COLUMNS),
        rows: int = Query(..., ge=1, le=MAX_TILE_ROWS),
        scale: Literal["log", "linear"] = Query("log"),
        fmin_hz: float | None = Query(None, ge=0),
        fmax_hz: float | None = Query(None, gt=0),
        n_fft: int | None = Query(None),
        channel: str = Query("max", max_length=8),
    ) -> Response:
        """Level codes as ``rows x columns`` bytes (row 0 = highest band); geometry in the ``X-AWB-Tile`` header."""
        of = get_file(request, file_id)
        meta, data = ws(request).spectrogram_tile(
            of, {"n_fft": n_fft, "channel": channel},
            start_sample=start_sample, end_sample=end_sample, max_columns=max_columns, rows=rows,
            scale=scale, fmin_hz=fmin_hz, fmax_hz=fmax_hz,
        )
        return Response(
            content=data, media_type="application/octet-stream",
            headers={"X-AWB-Tile": json.dumps(meta, separators=(",", ":")), "Cache-Control": "no-store"},
        )

    @app.get("/api/files/{file_id}/original")
    def original(request: Request, file_id: str) -> FileResponse:
        of = get_file(request, file_id)
        fmt = of.technical.analysis.results.container.format_name or ""
        return MissingFileSafeResponse(of.path, media_type=MEDIA_TYPES.get(fmt, "application/octet-stream"))

    @app.get("/api/files/{file_id}/proxy")
    def proxy(request: Request, file_id: str) -> FileResponse:
        of = get_file(request, file_id)
        if not of.needs_proxy():
            raise Problem(404, "proxy_not_needed", "This file is played from its original bytes; it has no proxy.")
        return MissingFileSafeResponse(ws(request).require_proxy(of), media_type="audio/flac")

    static = static_dir or _default_static_dir()
    app.state.ui_available = bool(static and (static / "index.html").is_file())
    if app.state.ui_available:
        assert static is not None
        app.mount("/", StaticFiles(directory=static, html=True), name="ui")
    else:
        @app.get("/", include_in_schema=False)
        def no_ui() -> HTMLResponse:
            return HTMLResponse(NO_UI_PAGE)

    return app


def _default_static_dir() -> Path | None:
    env = os.environ.get("AWB_STATIC_DIR")
    if env:
        return Path(env)
    here = Path(__file__).resolve()
    # Installed package with a bundled interface, then the source checkout (frontend/dist).
    for candidate in (here.parents[1] / "ui", here.parents[4] / "frontend" / "dist" if len(here.parents) > 4 else None):
        if candidate is not None and (candidate / "index.html").is_file():
            return candidate
    return None


__all__ = ["create_app"]
