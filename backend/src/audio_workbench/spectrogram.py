"""Spectrogram: short-time Fourier transform levels, stored as a zoom pyramid.

Conventions (docs/result-schema.md, "Spectrogram"):

* Window: periodic Hann, ``w[i] = 0.5 - 0.5*cos(2*pi*i/N)``. Hop ``H = N/4``.
* Frame ``k`` is centred on the middle of hop ``k``: it uses samples
  ``k*H + H/2 - N/2 ... + N``, with zeros where that runs past either end of the
  file (never mirrored audio). So **column k stands for samples [k*H, (k+1)*H)**
  and there are ``ceil(total/H)`` columns.
* Level: ``P = c * |X[b]|^2 * 16/N^2`` with ``c = 1/4`` for the DC and Nyquist
  bins and 1 otherwise. A sine of peak amplitude 1.0 (full scale) centred on a
  bin gives ``P = 1``, that is 0 dBFS.
* Stored value: one byte, ``code = clip(round(16*log10(P)) + 241, 0, 255)``.
  One step is 0.625 dB. Code 241 is 0 dBFS, code 1 is -150 dBFS, code 0 means
  "below -150.3 dBFS" (including digital silence) and code 255 means
  "+8.4 dBFS or more".
* Zoom levels hold the maximum of 4 columns of the level below. Because the
  quantiser is monotonic, the maximum of codes equals the code of the maximum,
  so every level is exact, not an approximation of level 0.
"""

from __future__ import annotations

import math
import os
import threading
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path

import numpy as np

from .pcmstore import DiskGuard, StoreError, pread_exact, write_all

WINDOW_NAME = "hann_periodic"
ALLOWED_N_FFT = (256, 512, 1024, 2048, 4096, 8192, 16384)
HOP_DIVISOR = 4
POOL = 4
CODE_ZERO_DBFS = 241
CODES_PER_DECADE_OF_POWER = 16
DB_PER_CODE = 10.0 / CODES_PER_DECADE_OF_POWER  # 0.625 dB
TOP_LEVEL_MAX_COLUMNS = 256
MAX_TILE_COLUMNS = 4096
MAX_TILE_ROWS = 2048
#: Samples transformed per batch (frames x n_fft). About 1 MiB of doubles: fits the CPU cache,
#: which measured fastest, and keeps working memory per thread small.
BATCH_SAMPLES = 1 << 17
#: Threads that transform disjoint blocks of frames for one job. NumPy releases the GIL in the
#: FFT, the multiply and the logarithm, so blocks scale; more than 4 measured no faster.
MAX_STFT_THREADS = 4
_LOG_TO_CODES = np.float32(CODES_PER_DECADE_OF_POWER / math.log(10.0))
_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()
#: Bytes of level data processed per step when reading a tile.
TILE_BLOCK_BYTES = 8 << 20

ReadFrames = Callable[[int, int], np.ndarray]


class SpectrogramCancelled(RuntimeError):
    pass


def default_n_fft(sample_rate_hz: int) -> int:
    """Transform size giving a window of roughly 43 ms (2048 samples at 44.1/48 kHz)."""
    exact = max(1.0, sample_rate_hz * (2048 / 48000))
    n = 2 ** round(math.log2(exact))
    return int(min(max(n, ALLOWED_N_FFT[0]), ALLOWED_N_FFT[-1]))


def hann_periodic(n_fft: int) -> np.ndarray:
    return 0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(n_fft) / n_fft)


def frame_count(total_frames: int, hop: int) -> int:
    return -(-total_frames // hop)


def frame_start(k: int, n_fft: int) -> int:
    """Index of the first sample used by frame ``k`` (negative near the start of the file)."""
    hop = n_fft // HOP_DIVISOR
    return k * hop + hop // 2 - n_fft // 2


def power_to_codes(power: np.ndarray) -> np.ndarray:
    """Quantise power (1.0 = full-scale sine) to level codes. ``power`` (float32) is overwritten."""
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        np.log(power, out=power)  # natural log is about 4x faster than log10 in NumPy
        power *= _LOG_TO_CODES
        np.rint(power, out=power)
        power += CODE_ZERO_DBFS
    # fmax/fmin ignore NaN, so a NaN can never reach the integer cast.
    np.fmax(power, 0.0, out=power)
    np.fmin(power, 255.0, out=power)
    return power.astype(np.uint8)


def code_to_dbfs(code: int) -> float | None:
    """Nominal level of a code in dBFS; ``None`` for code 0 (below the floor)."""
    return None if code <= 0 else (code - CODE_ZERO_DBFS) * DB_PER_CODE


def scaled_window(n_fft: int) -> np.ndarray:
    """Periodic Hann window with the level scale folded in: ``|rfft(x*w)|^2`` is then the power itself."""
    return hann_periodic(n_fft) * (4.0 / n_fft)


def stft_power(samples: np.ndarray, n_fft: int, window: np.ndarray) -> np.ndarray:
    """Power of the frames laid out in ``samples`` (1-D float32, frames start every hop).

    ``window`` is :func:`scaled_window`. Returns float32 of shape ``(frames, n_fft/2 + 1)``, where
    1.0 is a full-scale sine. The transform is done in double precision, so the numerical floor
    is far below the -150 dBFS display floor even next to a full-scale tone.
    """
    hop = n_fft // HOP_DIVISOR
    view = np.lib.stride_tricks.sliding_window_view(samples, n_fft)[::hop]
    frames = np.multiply(view, window, dtype=np.float64)
    spectrum = np.fft.rfft(frames, axis=1)
    with np.errstate(over="ignore", invalid="ignore"):
        re = spectrum.real.astype(np.float32)
        im = spectrum.imag.astype(np.float32)
        re *= re
        im *= im
        re += im
        re[:, 0] *= np.float32(0.25)
        re[:, -1] *= np.float32(0.25)
    return re


def _stft_pool() -> ThreadPoolExecutor:
    """One small pool shared by all jobs, so concurrent spectrogram jobs do not oversubscribe the CPU."""
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(
                max_workers=max(1, min(MAX_STFT_THREADS, os.cpu_count() or 1)), thread_name_prefix="awb-stft"
            )
        return _pool


def compute_levels(
    read: ReadFrames,
    *,
    total_frames: int,
    n_fft: int,
    channels: Sequence[int],
    on_columns: Callable[[np.ndarray], None],
    should_cancel: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    threads: int | None = None,
) -> int:
    """Compute level codes for every frame and pass them on in time order.

    ``read(start, stop)`` returns decoded samples ``(stop-start, all_channels)`` for a valid frame
    range and must be safe to call from several threads. With several ``channels`` the result is
    the maximum across them, taken on power before quantising. ``on_columns`` receives uint8
    arrays of shape ``(frames, n_fft/2 + 1)``, always from the calling thread and in order.
    ``threads=1`` computes everything in the calling thread; the result is identical.
    Returns the number of frames.
    """
    if n_fft not in ALLOWED_N_FFT:
        raise ValueError(f"n_fft must be one of {ALLOWED_N_FFT}")
    if not channels:
        raise ValueError("at least one channel is required")
    hop = n_fft // HOP_DIVISOR
    total = frame_count(total_frames, hop)
    window = scaled_window(n_fft)
    batch = max(8, BATCH_SAMPLES // n_fft)

    def block(k: int, k1: int) -> np.ndarray:
        first = frame_start(k, n_fft)
        last = frame_start(k1 - 1, n_fft) + n_fft
        lo, hi = max(first, 0), min(last, total_frames)
        data = read(lo, hi) if hi > lo else None
        power: np.ndarray | None = None
        for ch in channels:
            padded = np.zeros(last - first, dtype=np.float32)
            if data is not None:
                padded[lo - first:hi - first] = data[:, ch]
            p = stft_power(padded, n_fft, window)
            power = p if power is None else np.maximum(power, p, out=power)
        assert power is not None
        return power_to_codes(power)

    def cancelled() -> bool:
        return should_cancel is not None and should_cancel()

    ranges = ((k, min(total, k + batch)) for k in range(0, total, batch))
    workers = max(1, min(MAX_STFT_THREADS, os.cpu_count() or 1)) if threads is None else max(1, threads)
    if workers == 1 or total <= batch:
        for k, k1 in ranges:
            if cancelled():
                raise SpectrogramCancelled()
            on_columns(block(k, k1))
            if on_progress is not None:
                on_progress(k1, total)
        return total

    pool = _stft_pool()
    pending: deque[tuple[int, Future[np.ndarray]]] = deque()
    try:
        for k, k1 in islice(ranges, workers * 2):
            pending.append((k1, pool.submit(block, k, k1)))
        while pending:
            if cancelled():
                raise SpectrogramCancelled()
            done, future = pending.popleft()
            on_columns(future.result())
            if on_progress is not None:
                on_progress(done, total)
            nxt = next(ranges, None)
            if nxt is not None:
                pending.append((nxt[1], pool.submit(block, *nxt)))
    finally:
        for _, future in pending:
            future.cancel()
    return total


# --------------------------------------------------------------------------- #
# Zoom pyramid on disk
# --------------------------------------------------------------------------- #


def level_columns(frames: int) -> list[int]:
    """Column counts of every pyramid level, level 0 first."""
    counts = [frames]
    while counts[-1] > TOP_LEVEL_MAX_COLUMNS:
        counts.append(-(-counts[-1] // POOL))
    return counts


def pyramid_bytes(total_frames: int, n_fft: int) -> int:
    """Exact size in bytes of the whole pyramid for a stream of ``total_frames`` samples."""
    frames = frame_count(total_frames, n_fft // HOP_DIVISOR)
    return sum(level_columns(frames)) * (n_fft // 2 + 1)


@dataclass(frozen=True)
class TilePlan:
    level: int            # pyramid level the pixels are read from
    group: int            # level columns merged into one tile column
    frames_per_column: int
    first_column: int     # in units of frames_per_column
    columns: int


def plan_tile(frames: int, hop: int, start_sample: int, end_sample: int, max_columns: int, levels: int) -> TilePlan:
    """Choose the columns of a tile covering samples ``[start_sample, end_sample)``.

    Columns are aligned to a fixed grid (multiples of ``frames_per_column`` frames from frame 0), so
    a column always shows the same audio however the view is panned. Alignment can add up to two
    columns to ``max_columns``.
    """
    k0 = max(0, start_sample // hop)
    k1 = min(frames, -(-end_sample // hop))
    if k1 <= k0 or max_columns < 1 or end_sample <= start_sample:
        return TilePlan(0, 1, 1, k0, 0)
    span = k1 - k0
    level = 0
    while POOL ** (level + 1) * max_columns <= span:
        level += 1
    group = max(1, -(-span // (max_columns * POOL**level)))
    if group >= POOL:
        level, group = level + 1, 1
    fpc = group * POOL**level
    use = min(level, levels - 1)
    first = k0 // fpc
    return TilePlan(use, fpc // POOL**use, fpc, first, -(-k1 // fpc) - first)


def row_bins(
    n_fft: int, sample_rate_hz: int, rows: int, scale: str, fmin_hz: float, fmax_hz: float
) -> tuple[np.ndarray, np.ndarray]:
    """Bins shown by each image row, as half-open ranges ``[lo[r], hi[r])``; row 0 is the LOWEST band.

    Row ``r`` spans frequencies ``[e_r, e_(r+1))`` with ``e_r = fmin*(fmax/fmin)^(r/rows)`` on the log
    scale and ``e_r = fmin + (fmax-fmin)*r/rows`` on the linear one. It shows the maximum of the bins
    whose centre frequency lies in that span; a span narrower than one bin shows the single nearest bin.
    """
    df = sample_rate_hz / n_fft
    n_bins = n_fft // 2 + 1
    r = np.arange(rows + 1, dtype=np.float64)
    if scale == "log":
        edges = fmin_hz * (fmax_hz / fmin_hz) ** (r / rows)
        centre = np.sqrt(edges[:-1] * edges[1:])
    else:
        edges = fmin_hz + (fmax_hz - fmin_hz) * r / rows
        centre = 0.5 * (edges[:-1] + edges[1:])
    first = np.clip(np.ceil(edges / df - 1e-9), 0, n_bins).astype(np.int64)
    if fmax_hz >= sample_rate_hz / 2 * (1 - 1e-12):
        first[-1] = n_bins  # include the Nyquist bin in the top row
    lo, hi = first[:-1].copy(), first[1:].copy()
    empty = hi <= lo
    nearest = np.clip(np.floor(centre / df + 0.5), 0, n_bins - 1).astype(np.int64)
    lo[empty] = nearest[empty]
    hi[empty] = nearest[empty] + 1
    return lo, hi


def _reduce_rows(block: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    """``block`` is ``(columns, bins)``; returns the image ``(rows, columns)`` with row 0 = HIGHEST band.

    Each row is the maximum of bins ``[lo, hi)`` of its band. A loop of slice reductions over a
    bin-major copy measured several times faster than ``np.maximum.reduceat`` and has no edge cases.
    """
    rows = lo.size
    by_bin = np.ascontiguousarray(block.T)
    out = np.empty((rows, block.shape[0]), dtype=np.uint8)
    for band in range(rows):
        a, b = int(lo[band]), int(hi[band])
        if b - a == 1:
            out[rows - 1 - band] = by_bin[a]
        else:
            by_bin[a:b].max(axis=0, out=out[rows - 1 - band])
    return out


@dataclass
class SpectrogramStore:
    """A finished pyramid. Level ``L`` is a file of ``columns x bins`` bytes, time-major."""

    n_fft: int
    channel: str                      # "max" or a channel index as text
    channels_used: list[int]
    sample_rate_hz: int
    total_frames: int                 # samples in the decoded stream
    frames: int                       # STFT frames = level-0 columns
    paths: list[Path] = field(default_factory=list)
    columns: list[int] = field(default_factory=list)

    @property
    def hop(self) -> int:
        return self.n_fft // HOP_DIVISOR

    @property
    def bins(self) -> int:
        return self.n_fft // 2 + 1

    @property
    def byte_size(self) -> int:
        return sum(self.columns) * self.bins

    def read_columns(self, level: int, first: int, last: int) -> np.ndarray:
        first = max(0, min(first, self.columns[level]))
        last = max(first, min(last, self.columns[level]))
        buf = pread_exact(self.paths[level], first * self.bins, (last - first) * self.bins)
        if len(buf) != (last - first) * self.bins:
            raise StoreError("cache_unreadable", "The spectrogram cache is shorter than expected.")
        return np.frombuffer(buf, dtype=np.uint8).reshape(last - first, self.bins)

    def tile(
        self, *, start_sample: int, end_sample: int, max_columns: int, rows: int,
        scale: str, fmin_hz: float, fmax_hz: float,
    ) -> tuple[dict[str, object], bytes]:
        """Level codes for a view, as ``rows x columns`` bytes, row 0 = HIGHEST band, plus metadata."""
        plan = plan_tile(self.frames, self.hop, start_sample, end_sample, max_columns, len(self.paths))
        lo, hi = row_bins(self.n_fft, self.sample_rate_hz, rows, scale, fmin_hz, fmax_hz)
        parts: list[np.ndarray] = []
        step = max(1, TILE_BLOCK_BYTES // (self.bins * plan.group))
        for c in range(0, plan.columns, step):
            c1 = min(plan.columns, c + step)
            block = self.read_columns(plan.level, (plan.first_column + c) * plan.group, (plan.first_column + c1) * plan.group)
            if plan.group > 1:
                full = (block.shape[0] // plan.group) * plan.group
                merged = [block[:full].reshape(-1, plan.group, self.bins).max(axis=1)]
                if full < block.shape[0]:
                    merged.append(block[full:].max(axis=0, keepdims=True))
                block = np.concatenate(merged)
            parts.append(_reduce_rows(block, lo, hi))
        image = np.concatenate(parts, axis=1) if parts else np.empty((rows, 0), dtype=np.uint8)
        data = np.ascontiguousarray(image).tobytes()
        meta: dict[str, object] = {
            "n_fft": self.n_fft,
            "hop": self.hop,
            "channel": self.channel,
            "sample_rate_hz": self.sample_rate_hz,
            "decoded_frames": self.total_frames,
            "first_sample": plan.first_column * plan.frames_per_column * self.hop,
            "samples_per_column": plan.frames_per_column * self.hop,
            "frames_per_column": plan.frames_per_column,
            "columns": int(image.shape[1]),
            "rows": rows,
            "scale": scale,
            "fmin_hz": fmin_hz,
            "fmax_hz": fmax_hz,
            "level": plan.level,
        }
        return meta, data

    def delete(self) -> None:
        for path in self.paths:
            path.unlink(missing_ok=True)


def build_spectrogram(
    read: ReadFrames,
    *,
    folder: Path,
    stem: str,
    tag: str,
    sample_rate_hz: int,
    total_frames: int,
    n_fft: int,
    channel: str,
    channels_used: Sequence[int],
    guard: DiskGuard,
    should_cancel: Callable[[], bool] | None = None,
    on_progress: Callable[[float], None] | None = None,
) -> SpectrogramStore:
    """Compute the spectrogram and write the whole pyramid under ``folder``.

    Files are written as ``<stem>.L<n>.<tag>.partial`` and renamed to ``<stem>.<tag>.L<n>.u8`` only
    when every level is complete. On any failure the partial files are removed. The final names
    carry ``tag`` too, so deleting an evicted pyramid can never remove the files of a later build
    with the same parameters.
    """
    hop = n_fft // HOP_DIVISOR
    bins = n_fft // 2 + 1
    counts = level_columns(frame_count(total_frames, hop))
    needed = sum(counts) * bins
    if needed > guard.max_file_bytes:
        raise StoreError(
            "spectrogram_too_large",
            f"This spectrogram would need {needed // (1024 * 1024)} MiB, more than the "
            f"{guard.max_file_bytes // (1024 * 1024)} MiB limit. Use a smaller transform size.",
        )
    guard.check_free(folder, needed)
    partial = [folder / f"{stem}.L{i}.{tag}.partial" for i in range(len(counts))]
    final = [folder / f"{stem}.{tag}.L{i}.u8" for i in range(len(counts))]
    try:
        with open(partial[0], "wb") as out:
            def keep(codes: np.ndarray) -> None:
                write_all(out, memoryview(np.ascontiguousarray(codes)).cast("B"))

            def progress(done: int, total: int) -> None:
                if on_progress is not None:
                    on_progress(0.95 * done / max(total, 1))

            compute_levels(
                read, total_frames=total_frames, n_fft=n_fft, channels=channels_used,
                on_columns=keep, should_cancel=should_cancel, on_progress=progress,
            )
        # Each further level is the maximum of POOL columns of the level below.
        block_columns = max(POOL, (TILE_BLOCK_BYTES // bins) // POOL * POOL)
        for i in range(1, len(counts)):
            if should_cancel is not None and should_cancel():
                raise SpectrogramCancelled()
            with open(partial[i], "wb") as out:
                for c in range(0, counts[i - 1], block_columns):
                    n = min(block_columns, counts[i - 1] - c)
                    buf = pread_exact(partial[i - 1], c * bins, n * bins)
                    if len(buf) != n * bins:
                        raise StoreError("cache_unreadable", "The spectrogram cache is shorter than expected.")
                    block = np.frombuffer(buf, dtype=np.uint8).reshape(n, bins)
                    full = (n // POOL) * POOL
                    if full:
                        write_all(out, memoryview(np.ascontiguousarray(block[:full].reshape(-1, POOL, bins).max(axis=1))).cast("B"))
                    if full < n:
                        write_all(out, memoryview(np.ascontiguousarray(block[full:].max(axis=0))).cast("B"))
        for src, dst in zip(partial, final):
            os.replace(src, dst)
    except BaseException:
        for path in partial:
            path.unlink(missing_ok=True)
        raise
    if on_progress is not None:
        on_progress(1.0)
    return SpectrogramStore(
        n_fft=n_fft, channel=channel, channels_used=list(channels_used), sample_rate_hz=sample_rate_hz,
        total_frames=total_frames, frames=counts[0], paths=final, columns=counts,
    )
