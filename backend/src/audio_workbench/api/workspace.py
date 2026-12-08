"""Per-session workspace for files opened from the web UI.

A browser cannot hand a local path to the service, so the UI streams the
selected file to the local service (127.0.0.1 only), which stores a copy in a
temporary session directory. The user's original file is never touched; the
copy and everything derived from it are deleted when the file is closed or the
service stops.

Derived data per file, each made once by a background job (see ``jobs.py``):

* the decode: float32 PCM cache plus base waveform peaks (``pcmstore.py``);
* the playback proxy (FLAC), encoded from that cache;
* spectrogram pyramids (``spectrogram.py``), computed from that cache.

Request handlers only ever read finished files. A file's folder is deleted only
when no job or reader still holds a lease on it.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np

from ..decode import (
    BASE_BUCKET_FRAMES,
    Cancelled,
    DecodeError,
    DecodeResult,
    decode_audio,
    reference_duration,
    waveform_envelope,
)
from ..jobs import FAILED, QUEUED, RUNNING, SUCCEEDED, JobCancelled, JobContext, JobError, JobManager
from ..media import MediaToolError, find_tool, media_url, scrub_paths, tool_version
from ..pcmstore import DiskGuard, PcmStore, PcmWriter, StoreError
from ..probe import probe_file, sanitize_text
from ..schema import Analysis, Issue, ResultEnvelope, SpectrogramInfo, TechnicalReport, WaveformPeaks
from ..spectrogram import (
    ALLOWED_N_FFT,
    CODE_ZERO_DBFS,
    DB_PER_CODE,
    MAX_TILE_COLUMNS,
    MAX_TILE_ROWS,
    POOL,
    WINDOW_NAME,
    SpectrogramCancelled,
    SpectrogramStore,
    build_spectrogram,
    default_n_fft,
    frame_start,
)

UPLOAD_CHUNK_BYTES = 1024 * 1024
PROXY_TIMEOUT_SECONDS = 1800
PROXY_MAX_CHANNELS = 8  # FLAC carries at most 8 channels
#: Lowest fmin_hz on the logarithmic scale; far below any bin spacing, and keeps the band edges finite.
MIN_LOG_FMIN_HZ = 1e-3
PLAYBACK_MAX_CHANNELS = 8  # browsers refuse to play more, whatever the container
SPECTROGRAMS_KEPT_PER_FILE = 2
PROGRESS_INTERVAL_SECONDS = 0.1
OWNER_FILE = "owner.pid"
WORKSPACE_PREFIX = "audio-workbench-"

# Codecs/containers that every major browser plays natively from the original bytes
# with a sample-accurate start (no encoder delay). Everything else is played from a
# FLAC proxy encoded from the decoded audio, so playback shares the analysis timeline.
_NATIVE_PLAYBACK = {
    ("wav", "pcm_s16le"),
    ("wav", "pcm_s24le"),
    ("wav", "pcm_u8"),
    ("flac", "flac"),
}

_SAFE_SUFFIX = re.compile(r"^\.[a-z0-9]{1,10}$")
_CHANNEL_RE = re.compile(r"^(max|[0-9]{1,3})$")

JOB_KINDS = ("decode", "proxy", "spectrogram")


class FileTooLarge(Exception):
    pass


class Problem(Exception):
    """A request that cannot be served, with a stable ``code`` for the UI."""

    def __init__(self, status: int, code: str, detail: str, job: dict[str, Any] | None = None) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail, self.job = status, code, detail, job


@dataclass
class OpenFile:
    file_id: str
    display_name: str
    path: Path
    technical: ResultEnvelope[TechnicalReport]
    pcm: PcmStore | None = None
    decode_result: DecodeResult | None = None
    proxy_path: Path | None = None
    spectrograms: OrderedDict[tuple[int, str], SpectrogramStore] = field(default_factory=OrderedDict)
    leases: int = 0
    closed: bool = False

    @property
    def folder(self) -> Path:
        return self.path.parent

    def needs_proxy(self) -> bool:
        return self.playback()["kind"] == "decoded_proxy"

    def playback(self) -> dict[str, Any]:
        rep = self.technical.analysis.results
        stream = rep.audio_streams[0] if rep.audio_streams else None
        if stream is None:
            return {"kind": "none", "url": None, "ready": False, "note": "This file has no audio stream to play."}
        channels = self.pcm.channels if self.pcm is not None else stream.channels
        if channels and channels > PLAYBACK_MAX_CHANNELS:
            return {
                "kind": "none",
                "url": None,
                "ready": False,
                "note": (
                    f"Playback is not available for this file: it has {channels} channels, and browsers and the "
                    f"FLAC playback proxy handle at most {PLAYBACK_MAX_CHANNELS}. The analysis is unaffected."
                ),
            }
        key = (rep.container.format_name or "", stream.codec_name or "")
        depth_ok = stream.stored_bit_depth is None or stream.stored_bit_depth <= 24
        if key in _NATIVE_PLAYBACK and depth_ok and not stream.decoder_override:
            return {
                "kind": "original",
                "url": f"/api/files/{self.file_id}/original",
                "ready": True,
                "note": "Playing the original file bytes.",
            }
        return {
            "kind": "decoded_proxy",
            "url": f"/api/files/{self.file_id}/proxy",
            "ready": self.proxy_path is not None,
            "note": (
                "Playing a 24-bit FLAC proxy encoded from the decoded audio, so that playback uses the same "
                "timeline as the analysis. The original file is unchanged and the proxy is not a quality "
                "upgrade. Samples above full scale are clipped in the proxy."
            ),
        }


class Workspace:
    def __init__(
        self,
        max_upload_bytes: int,
        *,
        jobs: JobManager | None = None,
        root: Path | None = None,
        min_free_bytes: int = 512 * 1024 * 1024,
        max_pcm_bytes: int = 64 * 1024**3,
        decode_timeout_seconds: float = 3600,
    ) -> None:
        if root is not None:
            root.mkdir(parents=True, exist_ok=True)
            self.root = Path(tempfile.mkdtemp(prefix=WORKSPACE_PREFIX, dir=root))
        else:
            self.root = Path(tempfile.mkdtemp(prefix=WORKSPACE_PREFIX))
        (self.root / OWNER_FILE).write_text(str(os.getpid()), encoding="ascii")
        self.max_upload_bytes = max_upload_bytes
        self.jobs = jobs if jobs is not None else JobManager()
        self.guard = DiskGuard(min_free_bytes=min_free_bytes, max_file_bytes=max_pcm_bytes)
        self.decode_timeout_seconds = decode_timeout_seconds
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

    def free_bytes(self) -> int | None:
        try:
            return shutil.disk_usage(self.root).free
        except OSError:  # pragma: no cover
            return None

    def get(self, file_id: str) -> OpenFile | None:
        with self._lock:
            return self._files.get(file_id)

    def list(self) -> list[OpenFile]:
        with self._lock:
            return list(self._files.values())

    @contextmanager
    def lease(self, file_id: str) -> Iterator[OpenFile]:
        """Keep a file's folder alive for the duration of the block, even if the file is closed meanwhile."""
        with self._lock:
            of = self._files.get(file_id)
            if of is None:
                raise JobError("file_closed", "The file was closed.")
            of.leases += 1
        try:
            yield of
        finally:
            with self._lock:
                of.leases -= 1
                delete = of.closed and of.leases == 0
            if delete:
                shutil.rmtree(of.folder, ignore_errors=True)

    def remove(self, file_id: str) -> bool:
        """Close a file: cancel its jobs and delete its folder as soon as nothing is using it."""
        with self._lock:
            of = self._files.pop(file_id, None)
            if of is None:
                return False
            of.closed = True
            delete = of.leases == 0
        self.jobs.cancel_file(file_id)
        self.jobs.forget_file(file_id)
        if delete:
            shutil.rmtree(of.folder, ignore_errors=True)
        return True

    def close(self) -> None:
        with self._lock:
            for of in self._files.values():
                of.closed = True
            self._files.clear()
        shutil.rmtree(self.root, ignore_errors=True)

    # ------------------------------------------------------------- job control
    def spectrogram_params(self, of: OpenFile, params: dict[str, Any]) -> tuple[int, str, list[int]]:
        """Validate and normalise ``{n_fft, channel}``. Needs the decode (for the real rate and channel count)."""
        pcm = self.require_decoded(of)
        n_fft = params.get("n_fft")
        if n_fft is None:
            n_fft = default_n_fft(pcm.sample_rate_hz)
        if isinstance(n_fft, bool) or not isinstance(n_fft, int) or n_fft not in ALLOWED_N_FFT:
            raise Problem(422, "invalid_parameter", f"n_fft must be one of {', '.join(map(str, ALLOWED_N_FFT))}.")
        channel = str(params.get("channel", "max"))
        if not _CHANNEL_RE.match(channel):
            raise Problem(422, "invalid_parameter", "channel must be 'max' or a channel index.")
        if channel == "max":
            used = list(range(pcm.channels))
            if pcm.channels == 1:
                channel = "0"
        else:
            if int(channel) >= pcm.channels:
                raise Problem(422, "invalid_parameter", f"This stream has {pcm.channels} channel(s); channel indices start at 0.")
            channel = str(int(channel))
            used = [int(channel)]
        return n_fft, channel, used

    def ensure(self, of: OpenFile, kind: str, params: dict[str, Any]) -> tuple[bool, dict[str, Any] | None]:
        """Make sure a derived product exists or is being made. Returns ``(ready, job view or None)``.

        Idempotent: a queued or running job is reused. After a failure or a cancel, calling again
        starts a new job, which is how the UI retries.
        """
        fid = of.file_id
        if kind == "decode":
            if self._intact_pcm(of) is not None:
                return True, self.jobs.latest("decode", fid, {})
            if not of.technical.analysis.results.audio_streams:
                raise Problem(422, "no_audio_stream", "This file has no audio stream to decode.")
            view, _ = self.jobs.submit("decode", fid, {}, lambda ctx: self._run_decode(fid, ctx))
            return False, view
        if kind == "proxy":
            playback = of.playback()
            if playback["kind"] == "original":
                return True, None
            if playback["kind"] == "none":
                has_audio = bool(of.technical.analysis.results.audio_streams)
                raise Problem(422, "proxy_unsupported" if has_audio else "no_audio_stream", playback["note"])
            if of.proxy_path is not None:
                return True, self.jobs.latest("proxy", fid, {})
            self.require_decoded(of)
            view, _ = self.jobs.submit("proxy", fid, {}, lambda ctx: self._run_proxy(fid, ctx))
            return False, view
        if kind == "spectrogram":
            n_fft, channel, used = self.spectrogram_params(of, params)
            norm = {"n_fft": n_fft, "channel": channel}
            with self._lock:
                ready = (n_fft, channel) in of.spectrograms
            if ready:
                return True, self.jobs.latest("spectrogram", fid, norm)
            view, _ = self.jobs.submit(
                "spectrogram", fid, norm, lambda ctx: self._run_spectrogram(fid, n_fft, channel, used, ctx)
            )
            return False, view
        raise Problem(422, "invalid_parameter", f"kind must be one of {', '.join(JOB_KINDS)}.")

    def _pending(self, kind: str, of: OpenFile, params: dict[str, Any], what: str) -> Problem:
        """The right refusal for a product that does not exist (yet)."""
        job = self.jobs.latest(kind, of.file_id, params)
        if job is not None and job["state"] == FAILED and job["error"]:
            return Problem(422, job["error"]["code"], job["error"]["message"], job)
        if job is not None and job["state"] in (QUEUED, RUNNING):
            return Problem(409, f"{kind}_pending", f"{what} is still being prepared.", job)
        if job is not None and job["state"] == SUCCEEDED:
            # It was made, then lost (evicted, or its files could no longer be read).
            return Problem(409, f"{kind}_not_started", f"{what} is no longer available; request it again.", job)
        return Problem(409, f"{kind}_not_started", f"{what} has not been requested yet.", job)

    def _intact_pcm(self, of: OpenFile) -> PcmStore | None:
        """The decode cache, or None. A cache whose files are gone or damaged is forgotten, so that
        asking for the decode again really decodes again instead of answering "ready" for ever."""
        pcm = of.pcm
        if pcm is None or pcm.intact():
            return pcm
        self._forget_pcm(of, pcm)
        return None

    def _forget_pcm(self, of: OpenFile, pcm: PcmStore) -> None:
        with self._lock:
            if of.pcm is pcm:
                of.pcm = None

    def _lost_decode(self, of: OpenFile, pcm: PcmStore) -> JobError:
        self._forget_pcm(of, pcm)
        return JobError("decode_not_started", "The decoded audio is no longer available; decode the file again.")

    def require_decoded(self, of: OpenFile) -> PcmStore:
        pcm = self._intact_pcm(of)
        if pcm is None:
            raise self._pending("decode", of, {}, "The decode of this file")
        return pcm

    def require_proxy(self, of: OpenFile) -> Path:
        if of.proxy_path is None:
            self.require_decoded(of)
            raise self._pending("proxy", of, {}, "The playback proxy")
        return of.proxy_path

    def require_spectrogram(self, of: OpenFile, params: dict[str, Any]) -> SpectrogramStore:
        n_fft, channel, _ = self.spectrogram_params(of, params)
        with self._lock:
            store = of.spectrograms.get((n_fft, channel))
            if store is not None:
                of.spectrograms.move_to_end((n_fft, channel))
        if store is None:
            raise self._pending("spectrogram", of, {"n_fft": n_fft, "channel": channel}, "The spectrogram")
        return store

    # --------------------------------------------------------------------- jobs
    def _reporter(self, ctx: JobContext) -> Any:
        last = [0.0]

        def report(progress: float | None, message: str) -> None:
            now = time.monotonic()
            if now - last[0] >= PROGRESS_INTERVAL_SECONDS:
                last[0] = now
                ctx.report(progress, message)

        return report

    def _run_decode(self, file_id: str, ctx: JobContext) -> None:
        with self.lease(file_id) as of:
            if of.pcm is not None:
                return
            writer = PcmWriter(of.folder, ctx.job_id, self.guard)
            report = self._reporter(ctx)

            def progress(done: int, expected: int | None) -> None:
                seconds = done / writer.sample_rate_hz if writer.sample_rate_hz else 0.0
                report(done / expected if expected else None, f"Decoded {seconds:.1f} s of audio")

            ctx.report(None, "Starting the decoder")
            try:
                expected = self._expected_pcm_bytes(of)
                if expected > self.guard.max_file_bytes:
                    raise StoreError(
                        "pcm_too_large",
                        f"The decoded audio would need about {expected // 2**20} MiB, more than the "
                        f"{self.guard.max_file_bytes // 2**20} MiB limit for one file (AWB_MAX_PCM_MB).",
                    )
                self.guard.check_free(of.folder, expected)
                result = decode_audio(
                    of.path, of.technical,
                    on_format=writer.begin, on_chunk=writer.write_chunk, on_peaks=writer.write_peaks,
                    on_progress=progress, should_cancel=lambda: ctx.cancelled,
                    on_process=lambda proc: ctx.on_cancel(proc.kill),
                    timeout_seconds=self.decode_timeout_seconds,
                )
                ctx.check_cancelled()
                if result.decoded_frames == 0:
                    detail = "; ".join(result.stats.messages[:3])
                    raise JobError(
                        "no_audio_decoded",
                        "No audio samples could be decoded from this file." + (f" The decoder reported: {detail}" if detail else ""),
                    )
                store = writer.commit()
            except Cancelled:
                writer.abort()
                raise JobCancelled() from None
            except (DecodeError, StoreError) as exc:
                writer.abort()
                raise JobError(exc.code, str(exc)) from None
            except MediaToolError as exc:
                writer.abort()
                raise JobError("media_tool_unavailable", str(exc)) from None
            except BaseException:
                writer.abort()
                raise
            store = replace(store, sample_rate_hz=result.sample_rate_hz, channels=result.channels)
            with self._lock:
                of.decode_result, of.pcm = result, store

    @staticmethod
    def _expected_pcm_bytes(of: OpenFile) -> int:
        """Size of the decoded-audio cache predicted from the header, 0 when the header cannot tell.

        Checked before decoding starts so that a file that cannot fit fails at once instead of
        after filling the disk. The decoder keeps checking while it writes, since headers can lie.
        """
        report = of.technical.analysis.results
        if not report.audio_streams:
            return 0
        stream = report.audio_streams[0]
        seconds, _, _ = reference_duration(report)
        if not seconds or not stream.sample_rate_hz or not stream.channels:
            return 0
        frames = int(seconds * stream.sample_rate_hz)
        return frames * stream.channels * 4 + (frames // BASE_BUCKET_FRAMES + 1) * stream.channels * 8

    def _run_proxy(self, file_id: str, ctx: JobContext) -> None:
        with self.lease(file_id) as of:
            if of.proxy_path is not None:
                return
            pcm = of.pcm
            if pcm is None:
                raise JobError("decode_required", "The file must be decoded before a playback proxy can be made.")
            if not pcm.intact():
                raise self._lost_decode(of, pcm)
            if pcm.channels > PROXY_MAX_CHANNELS:
                raise JobError("proxy_unsupported", f"The FLAC playback proxy carries at most {PROXY_MAX_CHANNELS} channels.")
            dest = of.folder / "playback-proxy.flac"
            tmp = of.folder / f"playback-proxy.{ctx.job_id}.partial.flac"
            try:
                self.guard.check_free(of.folder, pcm.frames * pcm.channels * 3)
            except StoreError as exc:
                raise JobError(exc.code, str(exc)) from None
            cmd = [
                find_tool("ffmpeg"), "-nostdin", "-hide_banner", "-nostats", "-v", "error", "-y",
                "-f", "f32le", "-ar", str(pcm.sample_rate_hz), "-ac", str(pcm.channels),
                "-i", media_url(pcm.pcm_path),
                "-map_metadata", "-1",
                "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24",
                "-progress", "pipe:1",
                "-f", "flac", media_url(tmp),
            ]
            report = self._reporter(ctx)
            ctx.report(None, "Encoding the playback proxy")
            errors: list[str] = []
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except OSError as exc:
                raise JobError("media_tool_unavailable", f"Could not run ffmpeg: {type(exc).__name__}") from None
            assert proc.stdout is not None and proc.stderr is not None
            stderr = proc.stderr

            def drain() -> None:
                for raw in stderr:
                    if len(errors) < 20:
                        errors.append(raw.decode("utf-8", "replace").strip())

            reader = threading.Thread(target=drain, name="awb-proxy-stderr", daemon=True)
            reader.start()
            timer = threading.Timer(PROXY_TIMEOUT_SECONDS, proc.kill)
            timer.daemon = True
            timer.start()
            try:
                ctx.on_cancel(proc.kill)
                duration_us = pcm.frames / pcm.sample_rate_hz * 1e6
                for raw in proc.stdout:
                    if raw.startswith(b"out_time_us="):
                        try:
                            done = float(raw.split(b"=", 1)[1])
                        except ValueError:
                            continue
                        report(done / duration_us if duration_us else None, "Encoding the playback proxy")
                code = proc.wait()
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                reader.join(timeout=5)
                proc.stdout.close()
                stderr.close()
            if ctx.cancelled or code != 0 or not tmp.exists():
                tmp.unlink(missing_ok=True)
                ctx.check_cancelled()
                if not pcm.intact():
                    raise self._lost_decode(of, pcm)
                reason = scrub_paths(scrub_paths(errors[-1], tmp, "proxy"), pcm.pcm_path, "decoded audio") if errors else f"exit code {code}"
                raise JobError("proxy_failed", f"FFmpeg could not encode the playback proxy ({reason}).")
            os.replace(tmp, dest)
            with self._lock:
                of.proxy_path = dest

    def _run_spectrogram(self, file_id: str, n_fft: int, channel: str, used: list[int], ctx: JobContext) -> None:
        with self.lease(file_id) as of:
            key = (n_fft, channel)
            with self._lock:
                if key in of.spectrograms:
                    return
            pcm = of.pcm
            if pcm is None:
                raise JobError("decode_required", "The file must be decoded before a spectrogram can be computed.")
            if not pcm.intact():
                raise self._lost_decode(of, pcm)
            report = self._reporter(ctx)
            ctx.report(None, "Computing the spectrogram")
            try:
                store = build_spectrogram(
                    pcm.read_frames, folder=of.folder, stem=f"spec.{n_fft}.{channel}", tag=ctx.job_id,
                    sample_rate_hz=pcm.sample_rate_hz, total_frames=pcm.frames, n_fft=n_fft,
                    channel=channel, channels_used=used, guard=self.guard,
                    should_cancel=lambda: ctx.cancelled,
                    on_progress=lambda fraction: report(fraction, "Computing the spectrogram"),
                )
            except SpectrogramCancelled:
                raise JobCancelled() from None
            except (StoreError, OSError) as exc:
                if not pcm.intact():
                    raise self._lost_decode(of, pcm) from None
                if isinstance(exc, StoreError):
                    raise JobError(exc.code, str(exc)) from None
                raise
            evicted: list[SpectrogramStore] = []
            with self._lock:
                of.spectrograms[key] = store
                while len(of.spectrograms) > SPECTROGRAMS_KEPT_PER_FILE:
                    evicted.append(of.spectrograms.popitem(last=False)[1])
            for old in evicted:
                old.delete()

    # ------------------------------------------------------------------ results
    def waveform(self, of: OpenFile, *, buckets: int, start_frame: int | None, end_frame: int | None) -> ResultEnvelope[WaveformPeaks]:
        pcm = self.require_decoded(of)
        result = of.decode_result
        assert result is not None
        start = 0 if start_frame is None else start_frame
        end = pcm.frames if end_frame is None else end_frame
        try:
            first, spb, mins, maxs, level = pcm.waveform(start, end, buckets)
        except (StoreError, OSError) as exc:
            # The cache's files are gone or damaged. Forget it, so that asking for the decode again
            # really decodes again instead of answering "ready" for ever.
            self._forget_pcm(of, pcm)
            raise Problem(409, "decode_not_started", "The decoded audio is no longer available; request the decode again.") from exc
        return waveform_envelope(
            of.technical, result, mins, maxs,
            first_frame=first, samples_per_bucket=spb, requested_buckets=buckets, source_level=level,
        )

    def spectrogram_info(self, of: OpenFile, params: dict[str, Any]) -> ResultEnvelope[SpectrogramInfo]:
        store = self.require_spectrogram(of, params)
        result = of.decode_result
        assert result is not None
        return spectrogram_envelope(of.technical, result, store)

    def spectrogram_tile(
        self, of: OpenFile, params: dict[str, Any], *, start_sample: int, end_sample: int, max_columns: int,
        rows: int, scale: str, fmin_hz: float | None, fmax_hz: float | None,
    ) -> tuple[dict[str, object], bytes]:
        store = self.require_spectrogram(of, params)
        nyquist = store.sample_rate_hz / 2
        fmax = nyquist if fmax_hz is None else fmax_hz
        fmin = (min(20.0, nyquist / 1000) if scale == "log" else 0.0) if fmin_hz is None else fmin_hz
        if scale == "log" and fmin < MIN_LOG_FMIN_HZ:
            raise Problem(422, "invalid_parameter", f"fmin_hz must be at least {MIN_LOG_FMIN_HZ:g} Hz on the logarithmic scale.")
        if not (0 <= fmin < fmax <= nyquist * (1 + 1e-9)):
            raise Problem(422, "invalid_parameter", f"Need 0 <= fmin_hz < fmax_hz <= {nyquist:g} Hz (half the sample rate).")
        if end_sample <= start_sample:
            raise Problem(422, "invalid_parameter", "end_sample must be greater than start_sample.")
        try:
            return store.tile(
                start_sample=start_sample, end_sample=end_sample, max_columns=max_columns, rows=rows,
                scale=scale, fmin_hz=fmin, fmax_hz=min(fmax, nyquist),
            )
        except (StoreError, OSError) as exc:
            # The pyramid was evicted or the file closed between the lookup and the read, or its
            # files are damaged. Forget it, so that asking for it again really computes it again.
            with self._lock:
                key = (store.n_fft, store.channel)
                if of.spectrograms.get(key) is store:
                    del of.spectrograms[key]
            raise Problem(409, "spectrogram_not_started", "The spectrogram is no longer available; request it again.") from exc


def spectrogram_envelope(
    technical: ResultEnvelope[TechnicalReport], result: DecodeResult, store: SpectrogramStore
) -> ResultEnvelope[SpectrogramInfo]:
    n, hop, sr = store.n_fft, store.hop, store.sample_rate_hz
    first_full = min(store.frames, 2)  # frames 0 and 1 start before the file
    last_fit = (store.total_frames - frame_start(0, n) - n) // hop if store.total_frames >= n + frame_start(0, n) else -1
    partial_end = max(0, store.frames - max(last_fit + 1, first_full))
    info = SpectrogramInfo(
        sample_rate_hz=sr,
        channels=result.channels,
        channel=store.channel,
        channels_used=store.channels_used,
        n_fft=n,
        hop=hop,
        window=WINDOW_NAME,
        frames=store.frames,
        bins=store.bins,
        decoded_frames=store.total_frames,
        bin_spacing_hz=sr / n,
        enbw_hz=1.5 * sr / n,
        window_seconds=n / sr,
        hop_seconds=hop / sr,
        frames_per_column_levels=[POOL**i for i in range(len(store.columns))],
        code_zero_dbfs=CODE_ZERO_DBFS,
        db_per_code=DB_PER_CODE,
        floor_dbfs=(1 - CODE_ZERO_DBFS) * DB_PER_CODE,
        ceiling_dbfs=(255 - CODE_ZERO_DBFS) * DB_PER_CODE,
        partial_frames_start=first_full,
        partial_frames_end=partial_end,
        max_tile_columns=MAX_TILE_COLUMNS,
        max_tile_rows=MAX_TILE_ROWS,
    )
    preprocessing = [
        "Computed from the same decoded samples as the waveform (decoder's own sample rate and channel order; "
        "no resampling, no channel downmix, no filtering, no normalisation)."
    ]
    warnings: list[Issue] = []
    if sum(result.non_finite_samples):
        preprocessing.append(f"{sum(result.non_finite_samples)} non-finite sample(s) (NaN/Inf) were replaced by 0.0 before analysis.")
        warnings.append(
            Issue(
                code="non_finite_samples",
                message=(
                    f"{sum(result.non_finite_samples)} sample(s) are not finite after decoding to 32-bit float "
                    "(NaN or infinity in the file, or a 64-bit value beyond ±3.4e38); they were analysed as 0.0."
                ),
            )
        )
    if len(store.channels_used) > 1:
        channel_method = (
            f"Each of the {len(store.channels_used)} channels is transformed separately and every cell shows the "
            "loudest channel (maximum of power). Channels are never summed, so out-of-phase content cannot cancel."
        )
    else:
        channel_method = f"Channel {store.channels_used[0] + 1} only."
    analysis = Analysis[SpectrogramInfo](
        type="spectrogram",
        engine="numpy",
        engine_version=f"numpy {np.__version__}; decode by ffmpeg {tool_version('ffmpeg')}",
        method=(
            f"Short-time Fourier transform: periodic Hann window of {n} samples, hop {hop} samples, double-precision "
            "FFT. Frame k is centred on the middle of hop k and zero-padded past the ends of the file, so column k "
            f"stands for samples [k*{hop}, (k+1)*{hop}). Level = |X|^2 * 16/N^2 (DC and Nyquist bins * 1/4), so a "
            "full-scale sine centred on a bin reads 0 dBFS. Levels are stored in 0.625 dB steps. " + channel_method
        ),
        parameters={
            "n_fft": n,
            "hop": hop,
            "window": WINDOW_NAME,
            "channel": store.channel,
            "amplitude_reference": "sine with peak amplitude 1.0 (full scale) = 0 dBFS",
            "level_step_db": DB_PER_CODE,
            "zoom_reduction": "maximum over the frames and bins shown by one pixel",
        },
        preprocessing=preprocessing,
        results=info,
        warnings=warnings,
        limitations=[
            f"Frequency resolution: bins are {sr / n:.4g} Hz apart and the Hann window's noise bandwidth is "
            f"{1.5 * sr / n:.4g} Hz. Two tones closer than about {2 * sr / n:.4g} Hz merge into one.",
            f"Time resolution: each frame spans {1000 * n / sr:.4g} ms, so a click is smeared over about that long "
            "and events shorter than the window read lower than their true level.",
            "A tone between two bin centres reads up to 1.42 dB low (scalloping).",
            "Broadband noise reads lower with a larger transform size: 3.01 dB per doubling of n_fft. Tones do not. "
            "Levels are per bin, not per hertz.",
            "Zoomed-out views show the maximum over many frames or bins per pixel (peak hold). For noise this "
            "reads about 6 dB above the average at 64 frames per pixel and about 9 dB at 1024.",
            f"The first {first_full} and last {partial_end} frame(s) extend past the ends of the file and read low.",
            "Content below about 2 bins (including DC offset) is not resolved; the DC and Nyquist bins are scaled so "
            "that a constant or an alternating +/-A signal reads the same as a sine of peak amplitude A.",
            "Levels are quantised to 0.625 dB (shown values are within +/-0.31 dB). Anything below -150.3 dBFS, "
            "including digital silence, is shown as 'below -150 dBFS'; anything above +8.4 dBFS as '+8.75 dBFS or more'.",
            "Hann side lobes fall off slowly near a strong tone: energy a few bins away from a loud partial is leakage, "
            "not signal.",
        ],
    )
    return ResultEnvelope[SpectrogramInfo](source=technical.source, analysis=analysis)


def sweep_stale_workspaces(parent: Path | None = None) -> int:
    """Delete session folders left behind by a service process that no longer exists.

    A folder is removed only when its ``owner.pid`` names a process that is not running.
    Folders without that file are left alone. Returns the number removed.
    """
    base = Path(parent) if parent is not None else Path(tempfile.gettempdir())
    removed = 0
    try:
        candidates = [p for p in base.iterdir() if p.name.startswith(WORKSPACE_PREFIX) and p.is_dir()]
    except OSError:
        return 0
    for folder in candidates:
        try:
            pid = int((folder / OWNER_FILE).read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            continue
        if pid == os.getpid() or _pid_alive(pid):
            continue
        shutil.rmtree(folder, ignore_errors=True)
        removed += 1
    return removed


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - Windows
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


_WINDOWS_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
# Characters that change how the text around them is laid out. In a file name they serve
# only to disguise it ("\u202egnp.exe" is shown as "exe.png"), so they are dropped from display names.
_LAYOUT_CONTROLS = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def safe_display_name(name: str) -> str:
    """Base name only, control characters removed (Unicode kept); for display, never used as a path.

    Line breaks become spaces and bidirectional-layout controls are dropped, so a name cannot
    be made to look like another one. A backslash is a legal character in file names everywhere but Windows, so it only separates
    folders when the name is a Windows path (drive letter or UNC prefix). Spaces are kept as given.
    Names longer than 200 characters are shortened in the middle so the extension survives.
    """
    text = name or ""
    if _WINDOWS_PATH.match(text):
        text = text.replace("\\", "/")
    cleaned = _LAYOUT_CONTROLS.sub("", sanitize_text(text.rsplit("/", 1)[-1]))
    cleaned = re.sub(r"[\t\r\n]+", " ", cleaned)
    if not cleaned.strip() or cleaned in (".", ".."):
        cleaned = "untitled"
    if len(cleaned) <= 200:
        return cleaned
    suffix = Path(cleaned).suffix
    suffix = suffix if 0 < len(suffix) <= 12 else ""
    return cleaned[: 199 - len(suffix)] + "…" + suffix
