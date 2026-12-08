"""Local HTTP service used by the web UI.

Security model (docs/adr/0004-local-service-and-file-access.md):
* Binds to 127.0.0.1 by default; Host header restricted to loopback names
  (protects against DNS-rebinding attacks from web pages).
* No endpoint accepts a local filesystem path. Files arrive only through an
  explicit user action in the UI (file picker / drag-and-drop) and are copied
  into a temporary session workspace.
* No CORS headers are sent, so other origins cannot read responses.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .. import __version__
from ..decode import DecodeError
from ..media import MediaToolError, tool_version
from ..probe import ProbeError
from ..schema import SCHEMA_VERSION
from .workspace import OpenFile, Workspace

DEFAULT_MAX_UPLOAD_MB = 2048
MIN_BUCKETS, MAX_BUCKETS = 16, 20000

MEDIA_TYPES = {"wav": "audio/wav", "flac": "audio/flac"}


def create_app(*, max_upload_mb: int | None = None, static_dir: Path | None = None) -> FastAPI:
    limit_mb = max_upload_mb or int(os.environ.get("AWB_MAX_UPLOAD_MB", DEFAULT_MAX_UPLOAD_MB))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.workspace = Workspace(max_upload_bytes=limit_mb * 1024 * 1024)
        try:
            yield
        finally:
            app.state.workspace.close()

    app = FastAPI(title="Audio Workbench local service", version=__version__, lifespan=lifespan)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"]
    )

    def ws(request: Request) -> Workspace:
        return request.app.state.workspace

    def get_file(request: Request, file_id: str) -> OpenFile:
        of = ws(request).get(file_id)
        if of is None:
            raise HTTPException(status_code=404, detail="File not open in this session")
        return of

    def file_payload(of: OpenFile) -> dict[str, Any]:
        return {
            "file_id": of.file_id,
            "display_name": of.display_name,
            "technical": of.technical.model_dump(mode="json"),
            "playback": of.playback(),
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

    @app.post("/api/files", status_code=201)
    async def open_file(request: Request, name: str = Query(..., min_length=1, max_length=1024)) -> dict[str, Any]:
        """Receive the raw bytes of a user-selected file (``Content-Type: application/octet-stream``)."""
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/octet-stream":
            raise HTTPException(status_code=415, detail="Send the file body as application/octet-stream")
        workspace = ws(request)
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > workspace.max_upload_bytes:
            raise HTTPException(status_code=413, detail=workspace.limit_message())

        file_id, display, dest = workspace.reserve(name)
        digest = hashlib.sha256()
        written = 0
        try:
            with open(dest, "wb") as out:
                async for chunk in request.stream():
                    written += len(chunk)
                    if written > workspace.max_upload_bytes:
                        raise HTTPException(status_code=413, detail=workspace.limit_message())
                    digest.update(chunk)
                    out.write(chunk)
        except BaseException:
            workspace.discard_slot(file_id)
            raise
        if written == 0:
            workspace.discard_slot(file_id)
            raise HTTPException(status_code=400, detail="The file is empty")
        try:
            of = await run_in_threadpool(workspace.register, file_id, display, dest, digest.hexdigest())
        except ProbeError as exc:
            raise HTTPException(status_code=422, detail=f"Not readable as audio/media: {exc}") from exc
        except MediaToolError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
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

    @app.get("/api/files/{file_id}/waveform")
    def waveform(
        request: Request, file_id: str, buckets: int = Query(4000, ge=MIN_BUCKETS, le=MAX_BUCKETS)
    ) -> dict[str, Any]:
        of = get_file(request, file_id)
        try:
            env = ws(request).waveform(of, buckets)
        except DecodeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return env.model_dump(mode="json")

    @app.get("/api/files/{file_id}/original")
    def original(request: Request, file_id: str) -> FileResponse:
        of = get_file(request, file_id)
        fmt = of.technical.analysis.results.container.format_name or ""
        return FileResponse(of.path, media_type=MEDIA_TYPES.get(fmt, "application/octet-stream"))

    @app.get("/api/files/{file_id}/proxy")
    def proxy(request: Request, file_id: str) -> FileResponse:
        of = get_file(request, file_id)
        try:
            path = ws(request).proxy(of)
        except RuntimeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return FileResponse(path, media_type="audio/flac")

    @app.delete("/api/files/{file_id}", status_code=204)
    def close_file(request: Request, file_id: str) -> None:
        if not ws(request).remove(file_id):
            raise HTTPException(status_code=404, detail="File not open in this session")

    static = static_dir or _default_static_dir()
    if static and (static / "index.html").is_file():
        app.mount("/", StaticFiles(directory=static, html=True), name="ui")

    return app


def _default_static_dir() -> Path | None:
    env = os.environ.get("AWB_STATIC_DIR")
    if env:
        return Path(env)
    # Repository layout: backend/src/audio_workbench/api/app.py -> frontend/dist
    candidate = Path(__file__).resolve().parents[4] / "frontend" / "dist"
    return candidate if candidate.is_dir() else None

