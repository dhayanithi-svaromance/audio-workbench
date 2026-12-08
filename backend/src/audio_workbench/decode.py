"""Streaming decode with FFmpeg, waveform peaks and decode-integrity checks.

Audio is decoded to 32-bit float PCM at the stream's *native* sample rate and
channel count, and read in bounded chunks: memory use does not grow with file
length. No resampling, filtering, dithering or normalisation is applied.
"""

from __future__ import annotations

import math
import subprocess
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .media import MediaToolError, find_tool, media_url, scrub_paths, tool_version
from .schema import (
    Analysis,
    ChannelPeaks,
    Issue,
    ResultEnvelope,
    TechnicalReport,
    WaveformPeaks,
)

CHUNK_FRAMES = 65536
MAX_STDERR_LINES = 50
DEFAULT_DECODE_TIMEOUT_SECONDS = 3600
# Decoded vs container duration tolerance. Encoder delay/padding (MP3, AAC) legitimately
# produces differences of a few tens of milliseconds, so small gaps are not flagged.
DURATION_TOLERANCE_SECONDS = 0.1
DURATION_TOLERANCE_RATIO = 0.005


class DecodeError(RuntimeError):
    pass


class Cancelled(RuntimeError):
    pass


@dataclass
class DecodeStats:
    decoded_frames: int = 0
    stderr_lines: list[str] = field(default_factory=list)
    returncode: int | None = None


def iter_decoded_chunks(
    path: Path,
    *,
    sample_rate_hz: int,
    channels: int,
    stats: DecodeStats,
    chunk_frames: int = CHUNK_FRAMES,
    stream_index: int | None = None,
    label: str | None = None,
    should_cancel: Callable[[], bool] | None = None,
    timeout_seconds: float = DEFAULT_DECODE_TIMEOUT_SECONDS,
) -> Iterator[np.ndarray]:
    """Yield float32 arrays of shape ``(frames, channels)`` decoded by FFmpeg.

    ``stats`` is filled in as decoding proceeds (frames, decoder messages, exit code).
    The FFmpeg process is always terminated when the generator is closed.
    """
    if sample_rate_hz <= 0 or channels <= 0:
        raise DecodeError("sample rate and channel count must be known to decode")
    stream_map = f"0:{stream_index}" if stream_index is not None else "0:a:0"
    cmd = [
        find_tool("ffmpeg"),
        "-nostdin", "-hide_banner",
        "-v", "error",
        "-i", media_url(path),
        "-map", stream_map,
        "-vn", "-sn", "-dn",
        "-f", "f32le", "-acodec", "pcm_f32le",
        "-ar", str(sample_rate_hz), "-ac", str(channels),
        "pipe:1",
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:  # pragma: no cover - environment failure
        raise MediaToolError(f"Could not run ffmpeg: {exc}") from exc

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        for raw in proc.stderr:
            if len(stats.stderr_lines) < MAX_STDERR_LINES:
                stats.stderr_lines.append(scrub_paths(raw.decode("utf-8", "replace").rstrip(), path, label))

    reader = threading.Thread(target=_drain_stderr, daemon=True)
    reader.start()
    timer = threading.Timer(timeout_seconds, proc.kill)
    timer.start()

    frame_bytes = 4 * channels
    want = chunk_frames * frame_bytes
    leftover = b""
    try:
        assert proc.stdout is not None
        while True:
            if should_cancel is not None and should_cancel():
                raise Cancelled("decode cancelled")
            buf = proc.stdout.read(want)
            if not buf:
                break
            buf = leftover + buf
            usable = len(buf) - (len(buf) % frame_bytes)
            leftover = buf[usable:]
            if usable == 0:
                continue
            arr = np.frombuffer(buf[:usable], dtype="<f4").reshape(-1, channels)
            stats.decoded_frames += arr.shape[0]
            yield arr
        stats.returncode = proc.wait()
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        reader.join(timeout=5)
        if stats.returncode is None:
            stats.returncode = proc.returncode


class PeakAccumulator:
    """Streaming per-channel min/max over fixed-size frame buckets."""

    def __init__(self, channels: int, samples_per_bucket: int) -> None:
        self.channels = channels
        self.spb = samples_per_bucket
        self._mins: list[np.ndarray] = []
        self._maxs: list[np.ndarray] = []
        self._carry = np.empty((0, channels), dtype=np.float32)

    def add(self, chunk: np.ndarray) -> None:
        data = np.concatenate([self._carry, chunk]) if self._carry.size else chunk
        full = (data.shape[0] // self.spb) * self.spb
        if full:
            blocks = data[:full].reshape(-1, self.spb, self.channels)
            self._mins.append(blocks.min(axis=1))
            self._maxs.append(blocks.max(axis=1))
        self._carry = data[full:].copy()

    def finish(self) -> tuple[np.ndarray, np.ndarray]:
        if self._carry.shape[0]:
            self._mins.append(self._carry.min(axis=0, keepdims=True))
            self._maxs.append(self._carry.max(axis=0, keepdims=True))
            self._carry = np.empty((0, self.channels), dtype=np.float32)
        if not self._mins:
            empty = np.empty((0, self.channels), dtype=np.float32)
            return empty, empty
        return np.concatenate(self._mins), np.concatenate(self._maxs)


def samples_per_bucket_for(duration_seconds: float | None, sample_rate_hz: int, target_buckets: int) -> int:
    if target_buckets <= 0:
        raise ValueError("target_buckets must be positive")
    total = (duration_seconds or 0.0) * sample_rate_hz
    return max(1, math.ceil(total / target_buckets)) if total > 0 else 1024


def compute_waveform(
    path: Path,
    technical: ResultEnvelope[TechnicalReport],
    *,
    target_buckets: int = 4000,
    should_cancel: Callable[[], bool] | None = None,
) -> ResultEnvelope[WaveformPeaks]:
    """Decode the first audio stream once and return waveform peaks plus integrity findings."""
    report = technical.analysis.results
    if not report.audio_streams:
        raise DecodeError("no audio stream to decode")
    stream = report.audio_streams[0]
    if not stream.sample_rate_hz or not stream.channels:
        raise DecodeError("stream sample rate / channel count unknown; cannot decode reliably")

    sr, ch = stream.sample_rate_hz, stream.channels
    container_duration = report.container.duration_seconds
    spb = samples_per_bucket_for(container_duration, sr, target_buckets)
    acc = PeakAccumulator(ch, spb)
    stats = DecodeStats()
    for chunk in iter_decoded_chunks(
        path, sample_rate_hz=sr, channels=ch, stats=stats, stream_index=stream.index,
        label=technical.source.file_name, should_cancel=should_cancel,
    ):
        acc.add(chunk)
    mins, maxs = acc.finish()

    decoded_seconds = stats.decoded_frames / sr
    warnings, errors = integrity_issues(stats, decoded_seconds, container_duration)

    peaks = WaveformPeaks(
        sample_rate_hz=sr,
        channels=ch,
        samples_per_bucket=spb,
        bucket_count=int(mins.shape[0]),
        decoded_frames=stats.decoded_frames,
        decoded_duration_seconds=decoded_seconds,
        container_duration_seconds=container_duration,
        peaks=[
            ChannelPeaks(min=_round_list(mins[:, c]), max=_round_list(maxs[:, c])) for c in range(ch)
        ],
    )
    analysis = Analysis[WaveformPeaks](
        type="waveform_peaks",
        engine="ffmpeg+numpy",
        engine_version=f"ffmpeg {tool_version('ffmpeg')}; numpy {np.__version__}",
        method=(
            "Per-channel minimum and maximum of decoded samples in fixed-size frame buckets. "
            "Bucket i spans frames [i*samples_per_bucket, (i+1)*samples_per_bucket)."
        ),
        parameters={"target_buckets": target_buckets, "samples_per_bucket": spb, "stream_index": stream.index},
        preprocessing=[
            "Decoded by FFmpeg to 32-bit float PCM at the stream's native sample rate and channel count; "
            "no resampling, filtering, dithering or normalisation."
        ],
        results=peaks,
        warnings=warnings,
        errors=errors,
        limitations=[
            "Time zero is the first decoded sample. FFmpeg removes encoder delay (priming) when the file "
            "signals it, so for MP3/AAC the decoded timeline can start slightly after the container start_time.",
            "Peaks are rounded to 4 decimal places for display; they are not a substitute for sample-peak metering.",
        ],
    )
    return ResultEnvelope[WaveformPeaks](source=technical.source, analysis=analysis)


def integrity_issues(
    stats: DecodeStats, decoded_seconds: float, container_seconds: float | None
) -> tuple[list[Issue], list[Issue]]:
    warnings: list[Issue] = []
    errors: list[Issue] = []
    if stats.stderr_lines:
        sample = "; ".join(stats.stderr_lines[:5])
        more = f" (+{len(stats.stderr_lines) - 5} more)" if len(stats.stderr_lines) > 5 else ""
        warnings.append(
            Issue(
                code="decoder_messages",
                message=f"The decoder reported {len(stats.stderr_lines)} message(s): {sample}{more}",
            )
        )
    if stats.returncode not in (0, None):
        errors.append(
            Issue(code="decode_failed", message=f"FFmpeg exited with code {stats.returncode}; output may be incomplete.", severity="error")
        )
    if stats.decoded_frames == 0:
        errors.append(Issue(code="no_audio_decoded", message="No audio samples could be decoded.", severity="error"))
    elif container_seconds:
        diff = decoded_seconds - container_seconds
        tolerance = max(DURATION_TOLERANCE_SECONDS, DURATION_TOLERANCE_RATIO * container_seconds)
        if abs(diff) > tolerance:
            warnings.append(
                Issue(
                    code="duration_mismatch",
                    message=(
                        f"Decoded length ({decoded_seconds:.3f} s) differs from the container-reported duration "
                        f"({container_seconds:.3f} s) by {diff:+.3f} s. The file may be truncated, or the container "
                        "duration may be an estimate."
                    ),
                )
            )
    return warnings, errors


def _round_list(values: np.ndarray) -> list[float]:
    return [round(float(v), 4) for v in values]
