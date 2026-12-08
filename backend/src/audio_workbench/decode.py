"""Streaming decode with FFmpeg, waveform peaks and decode-integrity checks.

Audio is decoded to 32-bit float PCM with the decoder's own sample rate, channel
count and channel order. Nothing is forced: no ``-ar``, no ``-ac``, no filters.
FFmpeg writes a WAV stream to a pipe, so the sample rate and channel count that
were *actually produced* are read from the stream header instead of being
assumed from the probe. Audio is read in bounded chunks; memory use does not
grow with file length.
"""

from __future__ import annotations

import math
import re
import struct
import subprocess
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

import numpy as np

from .media import MediaToolError, clean_tool_message, find_tool, safe_input_args, scrub_paths, tool_version
from .schema import (
    Analysis,
    ChannelPeaks,
    Issue,
    ResultEnvelope,
    TechnicalReport,
    WaveformPeaks,
)

CHUNK_FRAMES = 65536
#: Frames per bucket of the base peak level. Coarser views are exact reductions of it.
BASE_BUCKET_FRAMES = 256
MAX_STORED_MESSAGES = 50
DEFAULT_DECODE_TIMEOUT_SECONDS = 3600
#: FFmpeg's sample-format converter (libswresample) handles at most this many channels.
MAX_DECODE_CHANNELS = 64
#: Allowed gap between decoded length and the declared duration before it is reported.
LOSSLESS_DURATION_TOLERANCE_SECONDS = 0.005
LOSSY_DURATION_TOLERANCE_SECONDS = 0.1
#: Lossy codecs pad and delay by whole coding frames, which last longer at low sample rates
#: (an 8 kHz MP3 is padded by about 0.18 s). The lossy tolerance is never less than this many samples.
# The decode passes AudioStreamInfo.decoder_override to FFmpeg (see scan.decode_applies_override).
APPLIES_DECODER_OVERRIDE = True

LOSSY_DURATION_TOLERANCE_SAMPLES = 4096
PEAK_DECIMALS = 5

_LEVEL_RE = re.compile(r"\[(panic|fatal|error|warning|info|verbose|debug|trace)\] ")
_ADDRESS_RE = re.compile(r" @ 0x[0-9a-fA-F]+")
_RESAMPLE_RE = re.compile(
    r"auto_(?:aresample|resampler).*?ch:(\d+) chl:(.+?) fmt:\S+ r:(\d+)Hz -> ch:(\d+) chl:(.+?) fmt:\S+ r:(\d+)Hz"
)
_ERROR_LEVELS = frozenset({"panic", "fatal", "error"})
#: FFmpeg's PCM decoder on a final packet shorter than one sample frame (for example the padding
#: that aligns a Sony Wave64 data chunk to 8 bytes). It is followed by a generic "Decoding error".
_SHORT_PCM_PACKET_RE = re.compile(r"Invalid PCM packet, data has size (\d+) but at least a size of (\d+) was expected")
_GENERIC_DECODING_ERROR_RE = re.compile(r"Decoding error: Invalid data found when processing input")


class DecodeError(RuntimeError):
    """The file cannot be decoded. ``code`` is a stable identifier; the message never contains a path."""

    def __init__(self, message: str, code: str = "decode_error") -> None:
        super().__init__(message)
        self.code = code


class Cancelled(RuntimeError):
    pass


@dataclass
class DecodeStats:
    """Filled in while decoding. Rate and channel count are what FFmpeg actually produced."""

    sample_rate_hz: int | None = None
    channels: int | None = None
    decoded_frames: int = 0
    #: Error-level decoder messages (first ``MAX_STORED_MESSAGES`` only; see ``message_count``).
    messages: list[str] = field(default_factory=list)
    message_count: int = 0
    #: Rate/layout conversions FFmpeg applied because the stream changed format part-way.
    conversions: list[str] = field(default_factory=list)
    returncode: int | None = None
    timed_out: bool = False
    #: Bytes at the end of the stream that did not form a whole sample frame.
    trailing_bytes: int = 0
    #: ``(bytes_present, bytes_per_frame)`` for each PCM packet shorter than one sample frame.
    short_pcm_packets: list[tuple[int, int]] = field(default_factory=list)


def _read_exact(stream: BinaryIO, n: int) -> bytes:
    parts: list[bytes] = []
    got = 0
    while got < n:
        buf = stream.read(n - got)
        if not buf:
            break
        parts.append(buf)
        got += len(buf)
    return b"".join(parts)


def _read_wav_header(stream: BinaryIO) -> tuple[int, int] | None:
    """Consume a RIFF/WAVE header up to the start of the sample data.

    Returns ``(sample_rate_hz, channels)``, or ``None`` when FFmpeg produced no output.
    """
    head = _read_exact(stream, 12)
    if len(head) < 12:
        return None
    if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        raise DecodeError("FFmpeg produced an unexpected output stream", "decoder_output_invalid")
    fmt: tuple[int, int] | None = None
    while True:
        chunk_head = _read_exact(stream, 8)
        if len(chunk_head) < 8:
            return None
        chunk_id, size = chunk_head[:4], struct.unpack("<I", chunk_head[4:])[0]
        if chunk_id == b"data":
            if fmt is None:
                raise DecodeError("FFmpeg produced a stream without a format header", "decoder_output_invalid")
            return fmt
        body = _read_exact(stream, size + (size & 1))
        if len(body) < size:
            return None
        if chunk_id == b"fmt ":
            tag, channels, rate, _, _, bits = struct.unpack("<HHIIHH", body[:16])
            if tag == 0xFFFE and len(body) >= 26:
                tag = struct.unpack("<H", body[24:26])[0]
            if tag != 3 or bits != 32 or channels < 1 or rate < 1:
                raise DecodeError("FFmpeg produced an unexpected sample format", "decoder_output_invalid")
            fmt = (rate, channels)


def _clean_message(line: str) -> tuple[str | None, str]:
    """Split an FFmpeg ``-loglevel level+...`` line into (level, message without addresses)."""
    match = _LEVEL_RE.search(line)
    level = match.group(1) if match else None
    text = _LEVEL_RE.sub("", line, count=1) if match else line
    return level, clean_tool_message(_ADDRESS_RE.sub("", text)).strip()


def iter_decoded_chunks(
    path: Path,
    *,
    stats: DecodeStats,
    stream_index: int | None = None,
    decoder_override: str | None = None,
    chunk_frames: int = CHUNK_FRAMES,
    label: str | None = None,
    should_cancel: Callable[[], bool] | None = None,
    on_process: Callable[[subprocess.Popen[bytes]], None] | None = None,
    timeout_seconds: float = DEFAULT_DECODE_TIMEOUT_SECONDS,
) -> Iterator[np.ndarray]:
    """Yield float32 arrays of shape ``(frames, channels)`` decoded by FFmpeg.

    ``stats`` is filled in as decoding proceeds; ``stats.sample_rate_hz`` and
    ``stats.channels`` are set before the first chunk is yielded. ``on_process``
    receives the FFmpeg process so that a caller can kill it to cancel a blocked
    read. The process is always terminated when the generator is closed.
    """
    stream_map = f"0:{stream_index}" if stream_index is not None else "0:a:0"
    cmd = [
        find_tool("ffmpeg"),
        "-nostdin", "-hide_banner", "-nostats",
        "-loglevel", "level+verbose",
        # Per-input options go before the input. The override comes from the probe, never from user input.
        *(["-c:a", decoder_override] if decoder_override else []),
        *safe_input_args(path),
        "-map", stream_map,
        "-vn", "-sn", "-dn",
        "-map_metadata", "-1", "-fflags", "+bitexact",
        "-c:a", "pcm_f32le", "-f", "wav",
        "pipe:1",
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:  # pragma: no cover - environment failure
        raise MediaToolError(f"Could not run ffmpeg: {type(exc).__name__}") from exc
    assert proc.stdout is not None and proc.stderr is not None
    stdout, stderr = proc.stdout, proc.stderr

    def _drain_stderr() -> None:
        after_short_packet = False
        for raw in stderr:
            level, text = _clean_message(scrub_paths(raw.decode("utf-8", "replace").rstrip(), path, label))
            if level in _ERROR_LEVELS:
                short = _SHORT_PCM_PACKET_RE.search(text)
                if short:
                    if len(stats.short_pcm_packets) < MAX_STORED_MESSAGES:
                        stats.short_pcm_packets.append((int(short.group(1)), int(short.group(2))))
                    after_short_packet = True
                    continue
                if after_short_packet and _GENERIC_DECODING_ERROR_RE.search(text):
                    after_short_packet = False
                    continue
                after_short_packet = False
                stats.message_count += 1
                if len(stats.messages) < MAX_STORED_MESSAGES:
                    stats.messages.append(text)
            elif level == "verbose":
                m = _RESAMPLE_RE.search(text)
                if m and (m.group(1), m.group(2), m.group(3)) != (m.group(4), m.group(5), m.group(6)):
                    note = f"{m.group(3)} Hz {m.group(2)} converted to {m.group(6)} Hz {m.group(5)}"
                    if note not in stats.conversions and len(stats.conversions) < MAX_STORED_MESSAGES:
                        stats.conversions.append(note)

    def _on_timeout() -> None:
        stats.timed_out = True
        proc.kill()

    reader = threading.Thread(target=_drain_stderr, name="awb-ffmpeg-stderr", daemon=True)
    reader.start()
    timer = threading.Timer(timeout_seconds, _on_timeout)
    timer.daemon = True
    timer.start()
    try:
        if on_process is not None:
            on_process(proc)
        header = _read_wav_header(stdout)
        if header is not None:
            stats.sample_rate_hz, stats.channels = header
            frame_bytes = 4 * header[1]
            want = max(1, chunk_frames) * frame_bytes
            while True:
                if should_cancel is not None and should_cancel():
                    raise Cancelled("decode cancelled")
                buf = _read_exact(stdout, want)
                usable = len(buf) - (len(buf) % frame_bytes)
                if usable:
                    arr = np.frombuffer(buf, dtype="<f4", count=usable // 4).reshape(-1, header[1])
                    stats.decoded_frames += arr.shape[0]
                    yield arr
                if len(buf) < want:
                    stats.trailing_bytes = len(buf) - usable
                    break
        stats.returncode = proc.wait()
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        reader.join(timeout=5)
        stdout.close()
        stderr.close()
        if stats.returncode is None:
            stats.returncode = proc.returncode


class PeakAccumulator:
    """Streaming per-channel min/max over fixed-size frame buckets.

    ``add`` returns the buckets completed by that call; the open bucket is kept
    as a running minimum and maximum, so the cost per call does not depend on
    the bucket size.
    """

    def __init__(self, channels: int, samples_per_bucket: int) -> None:
        if channels < 1 or samples_per_bucket < 1:
            raise ValueError("channels and samples_per_bucket must be positive")
        self.channels = channels
        self.spb = samples_per_bucket
        self._open_min: np.ndarray | None = None
        self._open_max: np.ndarray | None = None
        self._open_count = 0

    def _merge_open(self, part: np.ndarray) -> None:
        lo, hi = part.min(axis=0), part.max(axis=0)
        if self._open_min is None or self._open_max is None:
            self._open_min, self._open_max = lo, hi
        else:
            self._open_min = np.minimum(self._open_min, lo)
            self._open_max = np.maximum(self._open_max, hi)
        self._open_count += part.shape[0]

    def _take_open(self) -> tuple[np.ndarray, np.ndarray]:
        assert self._open_min is not None and self._open_max is not None
        out = (self._open_min[None, :], self._open_max[None, :])
        self._open_min = self._open_max = None
        self._open_count = 0
        return out

    def add(self, chunk: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        mins: list[np.ndarray] = []
        maxs: list[np.ndarray] = []
        pos, n = 0, chunk.shape[0]
        if self._open_count and n:
            take = min(self.spb - self._open_count, n)
            self._merge_open(chunk[:take])
            pos = take
            if self._open_count == self.spb:
                lo, hi = self._take_open()
                mins.append(lo)
                maxs.append(hi)
        full = ((n - pos) // self.spb) * self.spb
        if full:
            # Channel-major layout lets NumPy reduce along contiguous memory (about 40x faster).
            blocks = np.ascontiguousarray(chunk[pos:pos + full].T).reshape(self.channels, -1, self.spb)
            mins.append(blocks.min(axis=2).T)
            maxs.append(blocks.max(axis=2).T)
            pos += full
        if pos < n:
            self._merge_open(chunk[pos:])
        if not mins:
            empty = np.empty((0, self.channels), dtype=np.float32)
            return empty, empty
        return np.concatenate(mins), np.concatenate(maxs)

    def finish(self) -> tuple[np.ndarray, np.ndarray]:
        """Return the final, shorter bucket (zero or one row)."""
        if self._open_count:
            return self._take_open()
        empty = np.empty((0, self.channels), dtype=np.float32)
        return empty, empty


def _channel_extremes(chunk: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Per-channel minimum and maximum of a ``(frames, channels)`` block.

    Reducing over axis 0 of interleaved samples is strided and slow; a
    channel-major copy reduces along contiguous memory (tens of times faster)
    and gives the same values, NaN propagation included.
    """
    planar = np.ascontiguousarray(chunk.T)
    return planar.min(axis=1), planar.max(axis=1)


def reduce_peaks(mins: np.ndarray, maxs: np.ndarray, factor: int) -> tuple[np.ndarray, np.ndarray]:
    """Merge every ``factor`` consecutive buckets (the last group may be shorter). Exact."""
    if factor <= 1 or mins.shape[0] == 0:
        return mins, maxs
    rows, channels = mins.shape
    full = (rows // factor) * factor
    # Channel-major copies reduce along contiguous memory (about 10x faster than the interleaved axis).
    out_min = [np.ascontiguousarray(
        np.ascontiguousarray(mins[:full].T).reshape(channels, -1, factor).min(axis=2).T)]
    out_max = [np.ascontiguousarray(
        np.ascontiguousarray(maxs[:full].T).reshape(channels, -1, factor).max(axis=2).T)]
    if full < rows:
        out_min.append(mins[full:].min(axis=0, keepdims=True))
        out_max.append(maxs[full:].max(axis=0, keepdims=True))
    return np.concatenate(out_min), np.concatenate(out_max)


def plan_buckets(start_frame: int, end_frame: int, max_buckets: int) -> tuple[int, int, int]:
    """Choose a bucket grid for the frame range ``[start_frame, end_frame)``.

    Returns ``(first_frame, samples_per_bucket, bucket_count)`` with ``bucket_count <= max_buckets``.
    Buckets are aligned to multiples of ``samples_per_bucket`` counted from frame 0, so a bucket
    covers the same frames however the view is panned. Bucket sizes of ``BASE_BUCKET_FRAMES`` or
    more are multiples of it, so they can be computed from the stored base level.
    """
    if max_buckets < 1:
        raise ValueError("max_buckets must be positive")
    span = end_frame - start_frame
    if span <= 0:
        return start_frame, 1, 0
    spb = max(1, -(-span // max_buckets))
    while True:
        if spb >= BASE_BUCKET_FRAMES:
            spb = -(-spb // BASE_BUCKET_FRAMES) * BASE_BUCKET_FRAMES
        first = (start_frame // spb) * spb
        count = -(-(end_frame - first) // spb)
        if count <= max_buckets:
            return first, spb, count
        spb += 1


@dataclass
class DecodeResult:
    """Outcome of one full decode pass."""

    stats: DecodeStats
    sample_rate_hz: int
    channels: int
    decoded_frames: int
    probed_sample_rate_hz: int | None
    probed_channels: int | None
    stream_index: int
    #: Largest absolute finite sample value per channel (sample peak, not true peak).
    sample_peak: list[float]
    #: Number of NaN/Inf samples per channel that were replaced by 0.0.
    non_finite_samples: list[int]
    first_non_finite_frame: int | None
    reference_duration_seconds: float | None
    reference_duration_source: str | None
    reference_is_estimate: bool
    lossless: bool
    #: Container format name as FFprobe gives it (e.g. "w64", "matroska,webm").
    container_format: str | None = None
    #: FFmpeg's sample format of the source stream (e.g. "dbl" for 64-bit float).
    source_sample_format: str | None = None

    @property
    def decoded_duration_seconds(self) -> float:
        return self.decoded_frames / self.sample_rate_hz if self.sample_rate_hz else 0.0


#: Formats without a length field: FFprobe's duration comes from timestamps, not from a header.
_FORMATS_WITHOUT_LENGTH = frozenset({"mpegts", "mpeg", "ogg"})


def reference_duration(report: TechnicalReport) -> tuple[float | None, str | None, bool]:
    """The duration the decoded stream should be compared with: ``(seconds, source, is_estimate)``.

    The stream's own duration is used when the file gives one (from the stream, a stream tag or
    the container header, as the probe reports). The container duration is that of the longest
    stream in the file, so it is only used when the audio stream is the only one.

    ``is_estimate`` is true when the file does not really declare the figure: FFprobe derived it
    from the bitrate, or the format has no length field at all (MPEG-TS and MPEG-PS give the time
    of the last timestamp found; Ogg the end of the last chain), so a difference from the decoded
    length says nothing about the file's integrity.

    Matroska/WebM give the end time of a track (its DURATION tag, and the segment duration),
    which includes a start offset; the offset is taken off so that a stream whose audio starts
    later than 0 is compared with its own length.
    """
    stream = report.audio_streams[0]
    formats = set((report.container.format_name or "").split(","))
    no_length_field = bool(formats & _FORMATS_WITHOUT_LENGTH)
    matroska = bool(formats & {"matroska", "webm"})
    seconds: float | None = None
    source: str | None = None
    estimate = False
    if stream.duration_seconds:
        seconds, source, estimate = stream.duration_seconds, "stream", stream.duration_is_estimate
        if matroska and stream.duration_source == "stream_tag" and (stream.start_time_seconds or 0) > 0:
            seconds -= stream.start_time_seconds or 0
    elif len(report.audio_streams) == 1 and not report.other_stream_types and report.container.duration_seconds:
        seconds, source, estimate = report.container.duration_seconds, "container", report.container.duration_is_estimate
        start = report.container.start_time_seconds or 0
        if matroska and start > 0:
            seconds -= start
    if seconds is None or seconds <= 0:
        return None, None, False
    return seconds, source, estimate or no_length_field


def decode_audio(
    path: Path,
    technical: ResultEnvelope[TechnicalReport],
    *,
    on_format: Callable[[int, int], None] | None = None,
    on_chunk: Callable[[np.ndarray], None] | None = None,
    on_peaks: Callable[[np.ndarray, np.ndarray], None] | None = None,
    on_progress: Callable[[int, int | None], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    on_process: Callable[[subprocess.Popen[bytes]], None] | None = None,
    timeout_seconds: float = DEFAULT_DECODE_TIMEOUT_SECONDS,
) -> DecodeResult:
    """Decode the first audio stream once, in bounded memory.

    Callbacks: ``on_format(sample_rate_hz, channels)`` once the decoder's output format is known;
    ``on_chunk(samples)`` for every block of decoded frames, shape ``(frames, channels)``, with
    NaN/Inf already replaced by 0.0; ``on_peaks(mins, maxs)`` for completed base-level buckets
    (``BASE_BUCKET_FRAMES`` frames each, the last one possibly shorter);
    ``on_progress(decoded_frames, expected_frames_or_None)``.
    """
    report = technical.analysis.results
    if not report.audio_streams:
        raise DecodeError("This file has no audio stream to decode.", "no_audio_stream")
    stream = report.audio_streams[0]
    if stream.channels and stream.channels > MAX_DECODE_CHANNELS:
        raise DecodeError(
            f"This stream has {stream.channels} channels. FFmpeg's sample-format converter handles at most "
            f"{MAX_DECODE_CHANNELS}, so it cannot be decoded here.",
            "too_many_channels",
        )
    ref_seconds, ref_source, ref_is_estimate = reference_duration(report)
    expected_frames = int(round(ref_seconds * stream.sample_rate_hz)) if ref_seconds and stream.sample_rate_hz else None

    stats = DecodeStats()
    acc: PeakAccumulator | None = None
    peak: np.ndarray | None = None
    bad_counts: np.ndarray | None = None
    first_bad: int | None = None

    for chunk in iter_decoded_chunks(
        path, stats=stats, stream_index=stream.index,
        decoder_override=stream.decoder_override,
        label=technical.source.file_name, should_cancel=should_cancel,
        on_process=on_process, timeout_seconds=timeout_seconds,
    ):
        channels = chunk.shape[1]
        if acc is None:
            acc = PeakAccumulator(channels, BASE_BUCKET_FRAMES)
            peak = np.zeros(channels, dtype=np.float64)
            bad_counts = np.zeros(channels, dtype=np.int64)
            if on_format is not None:
                assert stats.sample_rate_hz is not None
                on_format(stats.sample_rate_hz, channels)
        assert peak is not None and bad_counts is not None
        lo, hi = _channel_extremes(chunk)
        if not (np.isfinite(lo).all() and np.isfinite(hi).all()):
            bad = ~np.isfinite(chunk)
            if first_bad is None:
                first_bad = stats.decoded_frames - chunk.shape[0] + int(np.argmax(bad.any(axis=1)))
            bad_counts += bad.sum(axis=0)
            chunk = np.where(bad, np.float32(0.0), chunk)
            lo, hi = _channel_extremes(chunk)
        np.maximum(peak, np.maximum(np.abs(lo), np.abs(hi)), out=peak)
        mins, maxs = acc.add(chunk)
        if on_peaks is not None and mins.shape[0]:
            on_peaks(mins, maxs)
        if on_chunk is not None:
            on_chunk(chunk)
        if on_progress is not None:
            on_progress(stats.decoded_frames, expected_frames)
    if acc is not None and on_peaks is not None:
        mins, maxs = acc.finish()
        if mins.shape[0]:
            on_peaks(mins, maxs)

    if stats.timed_out:
        raise DecodeError(
            f"Decoding did not finish within the {timeout_seconds:.0f} s time limit and was stopped.", "decode_timeout"
        )
    if stats.returncode is not None and stats.returncode < 0:
        # FFmpeg was ended by a signal: a cancel, or something outside (the out-of-memory killer, a
        # user). Either way the stream was not read to its end, and that says nothing about the file.
        if should_cancel is not None and should_cancel():
            raise Cancelled("decode cancelled")
        raise DecodeError(
            f"The decoder (FFmpeg) was stopped by signal {-stats.returncode} before it finished, so the audio was "
            "not fully read. This is not a fault of the file; try again.",
            "decoder_killed",
        )
    sample_rate = stats.sample_rate_hz or stream.sample_rate_hz or 0
    channels = stats.channels or stream.channels or 0
    return DecodeResult(
        stats=stats,
        sample_rate_hz=sample_rate,
        channels=channels,
        decoded_frames=stats.decoded_frames,
        probed_sample_rate_hz=stream.sample_rate_hz,
        probed_channels=stream.channels,
        stream_index=stream.index,
        sample_peak=[float(v) for v in peak] if peak is not None else [0.0] * channels,
        non_finite_samples=[int(v) for v in bad_counts] if bad_counts is not None else [0] * channels,
        first_non_finite_frame=first_bad,
        reference_duration_seconds=ref_seconds,
        reference_duration_source=ref_source,
        reference_is_estimate=ref_is_estimate,
        lossless=stream.compression == "lossless",
        container_format=report.container.format_name,
        source_sample_format=stream.decoder_sample_format,
    )


def _dbfs(value: float) -> str:
    return f"{20 * math.log10(value):+.2f} dBFS" if value > 0 else "-inf dBFS"


def integrity_issues(result: DecodeResult) -> tuple[list[Issue], list[Issue]]:
    """Warnings and errors established by a full decode."""
    stats = result.stats
    warnings: list[Issue] = []
    errors: list[Issue] = []
    if stats.message_count:
        sample = "; ".join(stats.messages[:5])
        more = f" (+{stats.message_count - 5} more)" if stats.message_count > 5 else ""
        warnings.append(
            Issue(code="decoder_messages", message=f"The decoder reported {stats.message_count} error message(s): {sample}{more}")
        )
    if len(stats.short_pcm_packets) == 1:
        present, frame = stats.short_pcm_packets[0]
        warnings.append(
            Issue(
                code="partial_final_frame",
                message=(
                    f"The audio data ends with {present} byte(s) that do not form a whole sample frame "
                    f"({frame} bytes); this incomplete frame was dropped."
                    + (
                        " Wave64 files normally end like this because the data chunk is padded to 8 bytes."
                        if (result.container_format or "") == "w64" else ""
                    )
                ),
                severity="info",
            )
        )
    elif stats.short_pcm_packets:
        warnings.append(
            Issue(
                code="partial_pcm_packets",
                message=(
                    f"{len(stats.short_pcm_packets)} blocks of PCM data were shorter than one sample frame and "
                    "were skipped by the decoder. The audio data is probably damaged or misaligned."
                ),
            )
        )
    if stats.returncode not in (0, None):
        errors.append(
            Issue(code="decode_failed", message=f"FFmpeg exited with code {stats.returncode}; the decoded audio may be incomplete.", severity="error")
        )
    if stats.trailing_bytes:
        errors.append(
            Issue(code="decode_incomplete_frame", message="The decoded stream ended in the middle of a sample frame; the last frame was dropped.", severity="error")
        )
    if result.decoded_frames == 0:
        errors.append(Issue(code="no_audio_decoded", message="No audio samples could be decoded.", severity="error"))
        return warnings, errors

    differs = []
    if result.probed_sample_rate_hz and result.probed_sample_rate_hz != result.sample_rate_hz:
        differs.append(f"sample rate {result.probed_sample_rate_hz} Hz in the header, {result.sample_rate_hz} Hz decoded")
    if result.probed_channels and result.probed_channels != result.channels:
        differs.append(f"{result.probed_channels} channel(s) in the header, {result.channels} decoded")
    if differs:
        warnings.append(
            Issue(
                code="decoded_format_differs",
                message=(
                    "The decoder produced a different format from the one the header declares ("
                    + "; ".join(differs) + "). The timeline and all results use the decoded format."
                ),
            )
        )
    if stats.conversions:
        warnings.append(
            Issue(
                code="stream_parameters_changed",
                message=(
                    "The stream changes sample rate or channel layout part-way. FFmpeg converted the later part to "
                    "the format of the first part (" + "; ".join(stats.conversions[:3]) + "), so that part is "
                    "resampled or remixed in the waveform, the analysis and the playback proxy."
                ),
            )
        )
    bad_total = sum(result.non_finite_samples)
    if bad_total:
        per_channel = ", ".join(f"ch {i + 1}: {n}" for i, n in enumerate(result.non_finite_samples) if n)
        first = result.first_non_finite_frame or 0
        if (result.source_sample_format or "") in ("dbl", "dblp"):
            # FFmpeg hands over 32-bit float, so a finite 64-bit value beyond ±3.4e38 arrives as infinity.
            what = (
                "are not finite after conversion to 32-bit float (NaN, infinity, or a value beyond ±3.4e38 in "
                f"the 64-bit source; {per_channel})"
            )
        else:
            what = f"are not finite numbers (NaN or infinity; {per_channel})"
        warnings.append(
            Issue(
                code="non_finite_samples",
                message=(
                    f"{bad_total} sample(s) {what}; the first is at "
                    f"frame {first} ({first / result.sample_rate_hz:.6f} s). They were replaced by 0.0 for the "
                    "waveform, the analysis and the playback proxy. The file itself is unchanged."
                ),
            )
        )
    top = max(result.sample_peak, default=0.0)
    if top > 1.0:
        channel = result.sample_peak.index(top) + 1
        warnings.append(
            Issue(
                code="over_full_scale",
                message=(
                    f"Decoded samples exceed full scale: the sample peak is {top:.4f} ({_dbfs(top)}) on channel "
                    f"{channel}. Integer formats and the playback proxy clip at 0 dBFS."
                ),
                severity="info",
            )
        )

    ref = result.reference_duration_seconds
    if ref:
        diff = result.decoded_duration_seconds - ref
        if result.lossless:
            tolerance = max(LOSSLESS_DURATION_TOLERANCE_SECONDS, 2.0 / result.sample_rate_hz)
        else:
            tolerance = max(LOSSY_DURATION_TOLERANCE_SECONDS, LOSSY_DURATION_TOLERANCE_SAMPLES / result.sample_rate_hz)
        if abs(diff) > tolerance:
            where = "the stream's declared duration" if result.reference_duration_source == "stream" else "the container-reported duration"
            if result.reference_is_estimate:
                where = "the stream duration FFprobe gives" if result.reference_duration_source == "stream" else "the file duration FFprobe gives"
                warnings.append(
                    Issue(
                        code="duration_estimate_differs",
                        message=(
                            f"Decoded length ({result.decoded_duration_seconds:.3f} s) differs from {where} "
                            f"({ref:.3f} s) by {diff:+.3f} s. The file does not declare that duration (FFprobe "
                            "estimated it), so the decoded length is the reliable figure."
                        ),
                        severity="info",
                    )
                )
            else:
                tail = (
                    "Audio is missing: the file may be truncated or damaged."
                    if diff < 0 else
                    "The file holds more audio than its header declares."
                )
                warnings.append(
                    Issue(
                        code="duration_mismatch",
                        message=(
                            f"Decoded length ({result.decoded_duration_seconds:.3f} s) differs from {where} "
                            f"({ref:.3f} s) by {diff:+.3f} s. {tail}"
                        ),
                    )
                )
    return warnings, errors


def round_peaks(values: np.ndarray) -> list[float]:
    """Round for transport; ``+ 0.0`` turns negative zero into zero.

    For float32 input the vectorised path equals ``round(float(v), PEAK_DECIMALS)``
    exactly: a float32 times 10**5 needs at most 36 significant bits, so the
    product is exact in float64, ``rint`` rounds half to even as ``round`` does,
    and the division is correctly rounded. Other dtypes take the exact slow path.
    """
    values = np.asarray(values)
    if values.dtype == np.float32:
        return (np.round(values.astype(np.float64), PEAK_DECIMALS) + 0.0).tolist()
    return [round(float(v), PEAK_DECIMALS) + 0.0 for v in values]


def waveform_envelope(
    technical: ResultEnvelope[TechnicalReport],
    result: DecodeResult,
    mins: np.ndarray,
    maxs: np.ndarray,
    *,
    first_frame: int,
    samples_per_bucket: int,
    requested_buckets: int,
    source_level: str,
) -> ResultEnvelope[WaveformPeaks]:
    """Wrap peak arrays of shape ``(buckets, channels)`` in the result envelope."""
    warnings, errors = integrity_issues(result)
    peaks = WaveformPeaks(
        sample_rate_hz=result.sample_rate_hz,
        channels=result.channels,
        first_frame=first_frame,
        samples_per_bucket=samples_per_bucket,
        bucket_count=int(mins.shape[0]),
        decoded_frames=result.decoded_frames,
        decoded_duration_seconds=result.decoded_duration_seconds,
        container_duration_seconds=technical.analysis.results.container.duration_seconds,
        reference_duration_seconds=result.reference_duration_seconds,
        reference_duration_source=result.reference_duration_source,  # type: ignore[arg-type]
        sample_peak=[float(f"{v:.7g}") for v in result.sample_peak],
        non_finite_samples=result.non_finite_samples,
        peaks=[ChannelPeaks(min=round_peaks(mins[:, c]), max=round_peaks(maxs[:, c])) for c in range(result.channels)],
    )
    preprocessing = [
        "Decoded by FFmpeg to 32-bit float PCM with the decoder's own sample rate, channel count and channel "
        "order; no resampling, remixing, filtering, dithering or normalisation was requested."
    ]
    if result.stats.conversions:
        preprocessing.append(
            "The stream changes format part-way, so FFmpeg converted the later part: " + "; ".join(result.stats.conversions[:3]) + "."
        )
    if sum(result.non_finite_samples):
        preprocessing.append(f"{sum(result.non_finite_samples)} non-finite sample(s) (NaN/Inf) were replaced by 0.0.")
    analysis = Analysis[WaveformPeaks](
        type="waveform_peaks",
        engine="ffmpeg+numpy",
        engine_version=f"ffmpeg {tool_version('ffmpeg')}; numpy {np.__version__}",
        method=(
            "Per-channel minimum and maximum of decoded samples in fixed-size frame buckets. Bucket i spans "
            "frames [first_frame + i*samples_per_bucket, first_frame + (i+1)*samples_per_bucket), limited to "
            "the decoded length."
        ),
        parameters={
            "requested_buckets": requested_buckets,
            "samples_per_bucket": samples_per_bucket,
            "first_frame": first_frame,
            "stream_index": result.stream_index,
            "computed_from": source_level,
        },
        preprocessing=preprocessing,
        results=peaks,
        warnings=warnings,
        errors=errors,
        limitations=[
            "Time zero is the first decoded sample. FFmpeg removes encoder delay (priming) when the file "
            "signals it, so for MP3/AAC the decoded timeline can start slightly after the container start_time.",
            f"Peak values are rounded to {PEAK_DECIMALS} decimal places for transport. sample_peak is the largest "
            "absolute sample value, not an inter-sample (true) peak.",
            "Truncation shows as a duration mismatch only when the file declares a duration. Formats without a "
            "length header (for example Ogg, raw ADTS, MP3 without a Xing/VBRI header) cannot reveal it this way.",
        ],
    )
    return ResultEnvelope[WaveformPeaks](source=technical.source, analysis=analysis)


def compute_waveform(
    path: Path,
    technical: ResultEnvelope[TechnicalReport],
    *,
    target_buckets: int = 4000,
    should_cancel: Callable[[], bool] | None = None,
    timeout_seconds: float = DEFAULT_DECODE_TIMEOUT_SECONDS,
) -> ResultEnvelope[WaveformPeaks]:
    """Decode the first audio stream once and return waveform peaks plus integrity findings.

    At most ``target_buckets`` buckets are returned, whatever the file's length or header says.
    This single-pass form works from ``BASE_BUCKET_FRAMES``-frame buckets, so files shorter than
    ``BASE_BUCKET_FRAMES * target_buckets`` frames give fewer buckets than requested.
    """
    if target_buckets <= 0:
        raise ValueError("target_buckets must be positive")
    all_min: list[np.ndarray] = []
    all_max: list[np.ndarray] = []

    def keep(mins: np.ndarray, maxs: np.ndarray) -> None:
        all_min.append(mins)
        all_max.append(maxs)

    result = decode_audio(path, technical, on_peaks=keep, should_cancel=should_cancel, timeout_seconds=timeout_seconds)
    shape = (0, max(result.channels, 1))
    mins = np.concatenate(all_min) if all_min else np.empty(shape, dtype=np.float32)
    maxs = np.concatenate(all_max) if all_max else np.empty(shape, dtype=np.float32)
    factor = max(1, -(-mins.shape[0] // target_buckets))
    mins, maxs = reduce_peaks(mins, maxs, factor)
    return waveform_envelope(
        technical, result, mins, maxs,
        first_frame=0, samples_per_bucket=BASE_BUCKET_FRAMES * factor,
        requested_buckets=target_buckets, source_level="base_peaks",
    )
