"""On-disk cache of one decoded stream: float32 PCM plus base-level waveform peaks.

A file is decoded once. Every later consumer (waveform views at any zoom, the
spectrogram, the playback proxy) reads this cache instead of running the decoder
again, so all of them see exactly the same samples on exactly the same timeline.

Files are written with plain ``write`` calls to a ``.partial`` name and renamed
into place only when complete, so a reader never sees a half-written cache and a
full disk is an ordinary error, not a crash.
"""

from __future__ import annotations

import errno
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import numpy as np

from .decode import BASE_BUCKET_FRAMES, PeakAccumulator, plan_buckets, reduce_peaks

#: Free space is checked every this many chunks while writing.
DISK_CHECK_EVERY = 64
#: Largest block (bytes of float32 samples) read from the PCM cache in one call when computing fine
#: waveform buckets, so a request costs the same bounded memory whatever its range and channel count.
DIRECT_BLOCK_BYTES = 16 * 1024 * 1024


class StoreError(RuntimeError):
    """A cache could not be written or read. ``code`` is stable; the message contains no path."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class DiskGuard:
    """Limits that keep a derived file from filling the disk."""

    min_free_bytes: int
    max_file_bytes: int

    def check_free(self, folder: Path, needed: int = 0) -> None:
        try:
            free = shutil.disk_usage(folder).free
        except OSError:  # pragma: no cover - the folder vanished or the platform cannot tell
            return
        if free - needed < self.min_free_bytes:
            raise StoreError(
                "workspace_full",
                "Not enough free disk space in the session workspace for this file. "
                f"{_mib(max(needed, 0))} MiB are needed and {_mib(self.min_free_bytes)} MiB must stay free; "
                f"{_mib(free)} MiB are free.",
            )


def _mib(n: int) -> int:
    return n // (1024 * 1024)


def write_all(handle: BinaryIO, data: bytes | memoryview | np.ndarray) -> None:
    """``write`` that reports a full disk as a :class:`StoreError`."""
    try:
        handle.write(data)  # type: ignore[arg-type]
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT, errno.EFBIG):
            raise StoreError("workspace_full", "The disk holding the session workspace is full.") from exc
        raise


def pread_exact(path: Path, offset: int, size: int) -> bytes:
    """Read exactly ``size`` bytes at ``offset`` (fewer only at end of file)."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        parts: list[bytes] = []
        got = 0
        while got < size:
            buf = os.pread(fd, size - got, offset + got) if hasattr(os, "pread") else _seek_read(fd, offset + got, size - got)
            if not buf:
                break
            parts.append(buf)
            got += len(buf)
        return parts[0] if len(parts) == 1 else b"".join(parts)
    finally:
        os.close(fd)


def _seek_read(fd: int, offset: int, size: int) -> bytes:  # pragma: no cover - Windows
    os.lseek(fd, offset, os.SEEK_SET)
    return os.read(fd, size)


@dataclass(frozen=True)
class PcmStore:
    """A finished cache. All reads are positional and safe from several threads."""

    pcm_path: Path
    peaks_path: Path
    sample_rate_hz: int
    channels: int
    frames: int

    @property
    def base_buckets(self) -> int:
        return -(-self.frames // BASE_BUCKET_FRAMES)

    @property
    def byte_size(self) -> int:
        return self.frames * self.channels * 4 + self.base_buckets * self.channels * 8

    def read_frames(self, start: int, stop: int) -> np.ndarray:
        """Decoded samples for frames ``[start, stop)``, shape ``(frames, channels)``, float32."""
        start = max(0, min(start, self.frames))
        stop = max(start, min(stop, self.frames))
        if stop == start:
            return np.empty((0, self.channels), dtype=np.float32)
        frame_bytes = 4 * self.channels
        buf = pread_exact(self.pcm_path, start * frame_bytes, (stop - start) * frame_bytes)
        if len(buf) != (stop - start) * frame_bytes:
            raise StoreError("cache_unreadable", "The decoded-audio cache is shorter than expected.")
        return np.frombuffer(buf, dtype="<f4").reshape(-1, self.channels)

    def read_peaks(self, first_bucket: int, last_bucket: int) -> tuple[np.ndarray, np.ndarray]:
        """Base-level ``(mins, maxs)`` for buckets ``[first_bucket, last_bucket)``, each ``(buckets, channels)``."""
        first_bucket = max(0, min(first_bucket, self.base_buckets))
        last_bucket = max(first_bucket, min(last_bucket, self.base_buckets))
        row_bytes = 8 * self.channels
        count = last_bucket - first_bucket
        buf = pread_exact(self.peaks_path, first_bucket * row_bytes, count * row_bytes)
        if len(buf) != count * row_bytes:
            raise StoreError("cache_unreadable", "The waveform-peak cache is shorter than expected.")
        both = np.frombuffer(buf, dtype="<f4").reshape(count, 2, self.channels)
        return both[:, 0, :], both[:, 1, :]

    def waveform(self, start_frame: int, end_frame: int, max_buckets: int) -> tuple[int, int, np.ndarray, np.ndarray, str]:
        """Exact min/max buckets covering ``[start_frame, end_frame)``.

        Returns ``(first_frame, samples_per_bucket, mins, maxs, computed_from)``. Buckets of
        ``BASE_BUCKET_FRAMES`` frames or more are reductions of the stored base level; finer
        buckets are computed from the cached samples themselves, so zooming in stays exact
        down to one sample per bucket.
        """
        start_frame = max(0, min(start_frame, self.frames))
        end_frame = max(start_frame, min(end_frame, self.frames))
        first, spb, count = plan_buckets(start_frame, end_frame, max_buckets)
        if count == 0:
            empty = np.empty((0, self.channels), dtype=np.float32)
            return first, spb, empty, empty, "none"
        last = min(self.frames, first + count * spb)
        if spb >= BASE_BUCKET_FRAMES:
            mins, maxs = self.read_peaks(first // BASE_BUCKET_FRAMES, -(-last // BASE_BUCKET_FRAMES))
            mins, maxs = reduce_peaks(mins, maxs, spb // BASE_BUCKET_FRAMES)
            return first, spb, mins, maxs, "base_peaks"
        acc = PeakAccumulator(self.channels, spb)
        block = max(1, DIRECT_BLOCK_BYTES // (4 * max(1, self.channels)) // spb) * spb
        min_parts: list[np.ndarray] = []
        max_parts: list[np.ndarray] = []
        for at in range(first, last, block):
            mins, maxs = acc.add(self.read_frames(at, min(last, at + block)))
            min_parts.append(mins)
            max_parts.append(maxs)
        tail_min, tail_max = acc.finish()
        min_parts.append(tail_min)
        max_parts.append(tail_max)
        return first, spb, np.concatenate(min_parts), np.concatenate(max_parts), "samples"

    def intact(self) -> bool:
        """True when both cache files exist with the sizes this store was committed with."""
        try:
            return (
                self.pcm_path.stat().st_size == self.frames * self.channels * 4
                and self.peaks_path.stat().st_size == self.base_buckets * self.channels * 8
            )
        except OSError:
            return False

    def delete(self) -> None:
        for path in (self.pcm_path, self.peaks_path):
            path.unlink(missing_ok=True)


class PcmWriter:
    """Writes a PCM cache and its peaks while a decode is running."""

    def __init__(self, folder: Path, tag: str, guard: DiskGuard) -> None:
        self.folder = folder
        self.guard = guard
        self.pcm_path = folder / "pcm.f32"
        self.peaks_path = folder / "peaks.f32"
        self._pcm_tmp = folder / f"pcm.{tag}.partial"
        self._peaks_tmp = folder / f"peaks.{tag}.partial"
        self._pcm: BinaryIO | None = None
        self._peaks: BinaryIO | None = None
        self.sample_rate_hz = 0
        self.channels = 0
        self.frames = 0
        self._bytes = 0
        self._chunks = 0

    def begin(self, sample_rate_hz: int, channels: int) -> None:
        self.guard.check_free(self.folder)
        self.sample_rate_hz, self.channels = sample_rate_hz, channels
        self._pcm = open(self._pcm_tmp, "wb")
        self._peaks = open(self._peaks_tmp, "wb")

    def write_chunk(self, chunk: np.ndarray) -> None:
        assert self._pcm is not None, "begin() must be called first"
        data = np.ascontiguousarray(chunk, dtype="<f4")
        self._bytes += data.nbytes
        if self._bytes > self.guard.max_file_bytes:
            raise StoreError(
                "pcm_too_large",
                f"The decoded audio is larger than the {_mib(self.guard.max_file_bytes)} MiB limit for one file "
                "(AWB_MAX_PCM_MB).",
            )
        self._chunks += 1
        if self._chunks % DISK_CHECK_EVERY == 0:
            self.guard.check_free(self.folder)
        write_all(self._pcm, memoryview(data).cast("B"))
        self.frames += chunk.shape[0]

    def write_peaks(self, mins: np.ndarray, maxs: np.ndarray) -> None:
        assert self._peaks is not None, "begin() must be called first"
        both = np.ascontiguousarray(np.stack([mins, maxs], axis=1), dtype="<f4")
        write_all(self._peaks, memoryview(both).cast("B"))

    def commit(self) -> PcmStore:
        """Close and publish the cache. For a stream that produced no audio, an empty cache is published."""
        if self._pcm is None or self._peaks is None:
            self._pcm_tmp.write_bytes(b"")
            self._peaks_tmp.write_bytes(b"")
        else:
            try:
                self._pcm.flush()
                self._peaks.flush()
            except OSError as exc:
                if exc.errno in (errno.ENOSPC, errno.EDQUOT, errno.EFBIG):
                    raise StoreError("workspace_full", "The disk holding the session workspace is full.") from exc
                raise
            finally:
                self._close()
        os.replace(self._pcm_tmp, self.pcm_path)
        os.replace(self._peaks_tmp, self.peaks_path)
        return PcmStore(self.pcm_path, self.peaks_path, self.sample_rate_hz, max(self.channels, 1), self.frames)

    def abort(self) -> None:
        self._close()
        self._pcm_tmp.unlink(missing_ok=True)
        self._peaks_tmp.unlink(missing_ok=True)

    def _close(self) -> None:
        for handle in (self._pcm, self._peaks):
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
        self._pcm = self._peaks = None
