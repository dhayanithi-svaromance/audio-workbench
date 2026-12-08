"""Local HTTP service used by the web UI.

Security model (docs/adr/0004-local-service-and-file-access.md):
* Binds to 127.0.0.1 by default; Host header restricted to loopback names
  (protects against DNS-rebinding attacks from web pages).
* No endpoint accepts a local filesystem path. Files arrive only through an
  explicit user action in the UI (file picker / drag-and-drop) and are copied
  into a temporary session workspace.
* No CORS headers are sent, so other origins cannot read responses.
* Pages on other origins cannot act through the service either: a state-changing
  request whose Origin is not the service's own is refused, no page may frame the
  UI, and responses may not be embedded cross-origin (LocalGuard below).
* Request bodies are bounded: 64 KiB for everything but the file upload, which
  has its own limit.
* No page served by the service loads anything from another origin (the
  interactive API documentation pages, which use a CDN, are switched off).

Long work (decode, playback proxy, spectrogram) runs in background jobs; see
``jobs.py`` and docs/adr/0007-background-jobs.md. Requests never wait for a job: they
either return finished data or say, with a stable ``code``, what is missing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Query, Request
from fastapi.routing import APIRoute
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect
from starlette.routing import Match, Route
from starlette.types import Message, Receive, Scope, Send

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


#: Largest request body accepted anywhere but the file upload (job requests are a few hundred bytes).
SMALL_BODY_BYTES = 64 * 1024
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SECURITY_HEADERS = (
    (b"content-security-policy", b"frame-ancestors 'none'"),
    (b"x-frame-options", b"DENY"),
    (b"x-content-type-options", b"nosniff"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"referrer-policy", b"no-referrer"),
)


class ProblemBody(BaseModel):
    """Every error answer of the service."""

    detail: str = Field(description="What went wrong, in plain words.")
    code: str = Field(description="Stable machine-readable reason, e.g. 'decode_pending'.")
    job: dict[str, Any] | None = Field(
        default=None, description="The job that is producing, or failed to produce, what was asked for."
    )


PROBLEM_RESPONSES: dict[int | str, dict[str, Any]] = {
    status: {"model": ProblemBody, "description": text}
    for status, text in {
        400: "The request or upload was incomplete.",
        403: "Refused: the request came from another web page.",
        404: "No such file, job or route in this session.",
        405: "The route does not accept this method.",
        409: "What was asked for is not ready yet; 'job' says what is making it.",
        413: "The request or file is larger than allowed.",
        415: "Wrong content type.",
        422: "A parameter is not valid, or the work cannot be done for this file.",
        500: "An unexpected internal error; the service log has the details.",
        503: "FFmpeg or FFprobe is not available.",
        507: "Not enough free disk space in the session workspace.",
    }.items()
}


class LocalGuard:
    """Keeps other web pages from acting through the service, bounds request bodies, sets safe headers.

    * A state-changing request (not GET/HEAD/OPTIONS) that carries an Origin other than the
      service's own is refused with 403. Browsers send Origin on such requests; tools such as
      curl send none and are let through (they are not a web page acting for someone else).
    * Every request body except the file upload is read here, up to ``SMALL_BODY_BYTES``, before
      the application sees it; a larger one is refused with 413 without being kept in memory.
    * Every response says it may not be framed or embedded by another origin, and the UI's own
      files are cached safely: ``index.html`` is checked on every visit, hashed assets forever
      (only when they were found: a missing asset is not cached).
    * An unexpected error becomes a 500 with the usual problem body and the same headers; the
      traceback goes to the service log, never to the client.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        path = scope["path"]
        headers = dict(scope["headers"])
        static = not path.startswith("/api/") and path != "/api"

        started = False

        async def send_safely(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                out = [(k, v) for k, v in message.get("headers", []) if k.lower() not in {h for h, _ in SECURITY_HEADERS}]
                out += list(SECURITY_HEADERS)
                if static and not any(k.lower() == b"cache-control" for k, _ in out):
                    status = int(message.get("status", 200))
                    found = 200 <= status < 300 or status == 304  # a 304 refreshes the stored asset's headers
                    immutable = path.startswith("/assets/") and found
                    out.append((b"cache-control", b"public, max-age=31536000, immutable" if immutable else b"no-cache"))
                message = {**message, "headers": out}
            await send(message)

        async def run(receive_body: Receive) -> None:
            try:
                await self.app(scope, receive_body, send_safely)
            except Exception:
                if started:
                    raise  # the response is under way; only the server can end it now
                _log.exception("Unexpected error answering %s %s", method, path)
                problem = Problem(500, "internal_error", "The service failed unexpectedly; the service log has the details.")
                await _problem_response(problem)(scope, receive_body, send_safely)

        if method not in SAFE_METHODS:
            origin = headers.get(b"origin")
            host = headers.get(b"host", b"")
            if origin is not None and origin != b"http://" + host:
                problem = Problem(403, "cross_origin", "Requests from other web pages are refused by the local service.")
                await _problem_response(problem)(scope, receive, send_safely)
                return
        if method == "POST" and path == "/api/files":
            await run(receive)  # the upload route enforces its own limit while streaming
            return
        declared = headers.get(b"content-length", b"")
        if declared.isdigit() and int(declared) > SMALL_BODY_BYTES:
            await _problem_response(_too_large())(scope, receive, send_safely)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            if len(body) > SMALL_BODY_BYTES:
                await _problem_response(_too_large())(scope, receive, send_safely)
                return
            if not message.get("more_body", False):
                break
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()  # only the disconnect is left to come

        await run(replay)


_log = logging.getLogger("audio_workbench.service")


class ApiFallback:
    """Answers every path under /api that no route serves, for any method.

    405 with the methods the path really takes (an ``Allow`` header), or 404 when no route has
    that path. Registered as a plain route without a method list, so unusual methods such as
    TRACE are answered here too and never reach the UI's static files.
    """

    def __init__(self, router: Any) -> None:
        self.router = router

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        allowed: set[str] = set()
        for route in self.router.routes:
            # Every route with a method list counts (the OpenAPI document is a plain Route).
            if isinstance(route, Route) and route.methods and route.endpoint is not self:
                match, _ = route.matches(scope)
                if match in (Match.PARTIAL, Match.FULL):
                    allowed |= route.methods
        if allowed:
            response = JSONResponse(
                status_code=405,
                content={"detail": "Method Not Allowed", "code": "method_not_allowed", "job": None},
                headers={"Allow": ", ".join(sorted(allowed)), "Cache-Control": "no-store"},
            )
        else:
            response = JSONResponse(
                status_code=404, content={"detail": "Not Found", "code": "not_found", "job": None},
                headers={"Cache-Control": "no-store"},
            )
        await response(scope, receive, send)


def _too_large() -> Problem:
    return Problem(413, "request_too_large", f"Request bodies are limited to {SMALL_BODY_BYTES // 1024} KiB.")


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
        docs_url=None, redoc_url=None, openapi_url="/api/openapi.json", responses=PROBLEM_RESPONSES,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))
    app.add_middleware(LocalGuard)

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
        """Jobs changed after revision ``since`` (all jobs when omitted), plus the current revision.

        ``removed`` lists jobs that left the list after ``since`` (their file was closed, or they
        aged out of the history). ``resync`` is true when ``since`` is too old for that list to be
        complete; the client should then ask again without ``since``.
        """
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
        playback = of.playback()
        if playback["kind"] == "none":
            has_audio = bool(of.technical.analysis.results.audio_streams)
            raise Problem(422, "proxy_unsupported" if has_audio else "no_audio_stream", playback["note"])
        if not of.needs_proxy():
            raise Problem(404, "proxy_not_needed", "This file is played from its original bytes; it has no proxy.")
        return MissingFileSafeResponse(ws(request).require_proxy(of), media_type="audio/flac")

    # Playback files answer HEAD as well (size and type without the body), for tools that check first.
    app.add_api_route("/api/files/{file_id}/original", original, methods=["HEAD"], include_in_schema=False)
    app.add_api_route("/api/files/{file_id}/proxy", proxy, methods=["HEAD"], include_in_schema=False)

    # A path under /api that no route serves is answered here, whatever the method, and never by
    # the UI's static files: 405 with the methods the route really takes, or 404.
    app.router.routes.append(Route("/api/{rest:path}", endpoint=ApiFallback(app.router), include_in_schema=False))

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
