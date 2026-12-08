"""Per-session workspace for files opened from the web UI.

A browser cannot hand a local path to the service, so the UI streams the
selected file to the local service (127.0.0.1 only), which stores a copy in a
temporary session directory. The user's original file is never touched; the
copy is deleted when the file is closed or the service stops.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from ..decode import compute_waveform
from ..media import find_tool, media_url
from ..probe import probe_file, sanitize_text
from ..schema import ResultEnvelope, TechnicalReport, WaveformPeaks

UPLOAD_CHUNK_BYTES = 1024 * 1024
PROXY_TIMEOUT_SECONDS = 1800

# Codecs/containers that every major browser plays natively from the original bytes
# with a sample-accurate start (no encoder delay). Everything else is played from a
# lossless FLAC proxy decoded by FFmpeg, so playback shares the analysis timeline.
_NATIVE_PLAYBACK = {
    ("wav", "pcm_s16le"),
    ("wav", "pcm_s24le"),
    ("wav", "pcm_u8"),
    ("flac", "flac"),
}

_SAFE_SUFFIX = re.compile(r"^\.[a-z0-9]{1,10}$")


class FileTooLarge(Exception):
    pass


@dataclass
class OpenFile:
    file_id: str
    display_name: str
    path: Path
    technical: ResultEnvelope[TechnicalReport]
    waveforms: dict[int, ResultEnvelope[WaveformPeaks]] = field(default_factory=dict)
    proxy_path: Path | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def playback(self) -> dict[str, str]:
        rep = self.technical.analysis.results
        stream = rep.audio_streams[0] if rep.audio_streams else None
        key = (rep.container.format_name or "", stream.codec_name if stream else "")
        if key in _NATIVE_PLAYBACK:
            return {
                "kind": "original",
                "url": f"/api/files/{self.file_id}/original",
                "note": "Playing the original file bytes.",
            }
        return {
            "kind": "decoded_proxy",
            "url": f"/api/files/{self.file_id}/proxy",
            "note": (
                "Playing a lossless FLAC proxy decoded by FFmpeg so that playback uses the same timeline as "
                "the analysis. The original file is unchanged; the proxy is not a quality upgrade."
            ),
        }


class Workspace:
    def __init__(self, max_upload_bytes: int) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="audio-workbench-"))
        self.max_upload_bytes = max_upload_bytes
        self._files: dict[str, OpenFile] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ files
    def reserve(self, original_name: str) -> tuple[str, str, Path]:
        """Allocate a slot for an incoming file. Returns (file_id, display_name, destination path)."""
        file_id = uuid.uuid4().hex
        display = safe_display_name(original_name)
        folder = self.root / file_id
        folder.mkdir()
        suffix = Path(display).suffix.lower()
        suffix = suffix if _SAFE_SUFFIX.match(suffix) else ""
        return file_id, display, folder / f"source{suffix}"

    def register(self, file_id: str, display: str, dest: Path, sha256: str) -> OpenFile:
        """Probe a fully written file and make it available. Cleans up the slot on failure."""
        try:
            technical = probe_file(dest, compute_hash=False, display_name=display)
        except BaseException:
            self.discard_slot(file_id)
            raise
        technical.source.sha256 = sha256
        technical.source.file_id = sha256[:16]
        technical.analysis.parameters["sha256"] = True
        of = OpenFile(file_id=file_id, display_name=display, path=dest, technical=technical)
        with self._lock:
            self._files[file_id] = of
        return of

    def discard_slot(self, file_id: str) -> None:
        shutil.rmtree(self.root / file_id, ignore_errors=True)

    def add_upload(self, stream: BinaryIO, original_name: str) -> OpenFile:
        """Synchronous variant used by tests and scripts: copy ``stream`` in, then probe."""
        file_id, display, dest = self.reserve(original_name)
        digest = hashlib.sha256()
        written = 0
        try:
            with open(dest, "wb") as out:
                while chunk := stream.read(UPLOAD_CHUNK_BYTES):
                    written += len(chunk)
                    if written > self.max_upload_bytes:
                        raise FileTooLarge(self.limit_message())
                    digest.update(chunk)
                    out.write(chunk)
        except BaseException:
            self.discard_slot(file_id)
            raise
        return self.register(file_id, display, dest, digest.hexdigest())

    def limit_message(self) -> str:
        return f"File exceeds the {self.max_upload_bytes // (1024 * 1024)} MiB upload limit"

    def get(self, file_id: str) -> OpenFile | None:
        with self._lock:
            return self._files.get(file_id)

    def list(self) -> list[OpenFile]:
        with self._lock:
            return list(self._files.values())

    def remove(self, file_id: str) -> bool:
        with self._lock:
            of = self._files.pop(file_id, None)
        if of is None:
            return False
        shutil.rmtree(of.path.parent, ignore_errors=True)
        return True

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    # --------------------------------------------------------------- derived
    def waveform(self, of: OpenFile, buckets: int) -> ResultEnvelope[WaveformPeaks]:
        with of.lock:
            if buckets not in of.waveforms:
                of.waveforms[buckets] = compute_waveform(of.path, of.technical, target_buckets=buckets)
            return of.waveforms[buckets]

    def proxy(self, of: OpenFile) -> Path:
        """Create (once) a lossless FLAC listening proxy of the first audio stream."""
        with of.lock:
            if of.proxy_path and of.proxy_path.exists():
                return of.proxy_path
            rep = of.technical.analysis.results
            stream = rep.audio_streams[0]
            dest = of.path.parent / "playback-proxy.flac"
            tmp = dest.with_suffix(".partial.flac")
            cmd = [
                find_tool("ffmpeg"), "-nostdin", "-hide_banner", "-v", "error", "-y",
                "-i", media_url(of.path),
                "-map", f"0:{stream.index}", "-vn", "-sn", "-dn",
                "-c:a", "flac", "-sample_fmt", "s32",
                "-ar", str(stream.sample_rate_hz), "-ac", str(stream.channels),
                str(tmp),
            ]
            proc = subprocess.run(cmd, capture_output=True, timeout=PROXY_TIMEOUT_SECONDS, check=False)
            if proc.returncode != 0 or not tmp.exists():
                tmp.unlink(missing_ok=True)
                raise RuntimeError("Could not create a playback proxy for this file")
            tmp.replace(dest)
            of.proxy_path = dest
            return dest


def safe_display_name(name: str) -> str:
    """Base name only, control characters removed (Unicode kept); for display, never used as a path."""
    base = Path((name or "").replace("\\", "/")).name
    cleaned = sanitize_text(base).strip() or "untitled"
    return cleaned[:200]
