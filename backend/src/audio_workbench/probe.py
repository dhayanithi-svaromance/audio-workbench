"""Technical inspection with FFprobe.

The codec and container are always taken from FFprobe's content detection,
never from the file extension; the extension is only *compared* against it.

FFprobe is not the only source: a small read-only header check
(:mod:`audio_workbench.container_check`) adds what FFprobe does not report,
namely whether the audio data a WAV/RF64/W64/AIFF header declares is actually
present, the valid bits of a WAVE_FORMAT_EXTENSIBLE file, and whether an Ogg
file ends with an end-of-stream page.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .container_check import DataExtent, HeaderFacts, WaveFormat, inspect_headers
from .hashing import sha256_file
from .media import (
    MediaToolError,
    clean_tool_message,
    display_text,
    find_tool,
    has_undecodable_bytes,
    refused_format_message,
    refused_format_name,
    safe_input_args,
    scrub_paths,
    tool_version,
)
from .schema import (
    Analysis,
    ArtworkInfo,
    AudioStreamInfo,
    ContainerInfo,
    DataSizeCheck,
    ExtensionCheck,
    Issue,
    ResultEnvelope,
    SourceRef,
    TechnicalReport,
)

FFPROBE_TIMEOUT_SECONDS = 60
PACKET_SCAN_TIMEOUT_SECONDS = 60
MAX_TAG_VALUE_CHARS = 2000
MAX_PROBE_MESSAGES = 5
LOW_PROBE_SCORE = 25
#: Formats that are nothing but samples: no header, so no sample rate, channel count or sample
#: format is stored. FFmpeg picks them by file extension and fills in defaults (or the usual
#: telephone rate), which says nothing about the recording.
HEADERLESS_FORMATS = frozenset(
    {"alaw", "mulaw", "vidc", "g722", "g726", "g726le", "sln"}
    | {f"{kind}{bits}{order}" for kind in "su" for bits in (16, 24, 32) for order in ("le", "be")}
    | {"s8", "u8", "f32le", "f32be", "f64le", "f64be"}
)
# A declared stream bitrate within this fraction of the whole-file bitrate is accepted without
# further work. Otherwise the packet sizes are measured, and the declared value is kept only if
# it is within BITRATE_CONFIRM_TOLERANCE of the measurement (short files differ by a few per
# cent through encoder priming and rounding alone; nominal values are typically 20 % or more off).
BITRATE_TOLERANCE = 0.02
BITRATE_CONFIRM_TOLERANCE = 0.05
# How far the time covered by the packets present may differ from the declared duration
# before it is reported. Encoder delay and padding, and a last packet whose length the
# container does not give, account for well under a quarter of a second in intact files.
SPAN_TOLERANCE_SECONDS = 0.25
SPAN_TOLERANCE_RATIO = 0.005
SUMMED_SPAN_TOLERANCE_RATIO = 0.03  # packet durations added up (rounded per packet) are less exact
# A duration FFprobe derived from the bitrate of constant-rate audio is exact when it
# equals the time covered by the packets to within this.
FIXED_RATE_DURATION_TOLERANCE_SECONDS = 0.002

# Codec names are FFmpeg codec names (the ``codec_name`` FFprobe prints), never decoder
# names. tests/test_probe.py compares both tables with the lossy/lossless flags of the
# installed FFmpeg (``ffmpeg -codecs``).
LOSSLESS_CODECS = {
    "flac", "alac", "ape", "tta", "mlp", "truehd", "shorten", "tak", "s302m", "wmalossless", "ralf", "mp4als",
    "dst", "osq", "wavarc", "apac", "atrac3al", "atrac3pal",
}
LOSSY_CODECS = {
    "mp3", "mp2", "mp1", "mp3adu", "mp3on4", "aac", "aac_latm", "vorbis", "opus", "ac3", "eac3",
    "ac4", "wmav1", "wmav2", "wmapro", "wmavoice", "amr_nb", "amr_wb", "speex", "gsm", "gsm_ms",
    "cook", "ra_144", "ra_288", "sipr", "atrac1", "atrac3", "atrac3p", "atrac9",
    "qdm2", "qdmc", "qcelp", "evrc", "nellymoser", "g723_1", "g729", "ilbc", "aptx", "aptx_hd", "sbc",
    "codec2", "roq_dpcm", "dfpwm", "comfortnoise", "musepack7", "musepack8", "twinvq", "metasound",
    "truespeech", "dsicinaudio", "imc", "iac", "mace3", "mace6", "bmv_audio", "binkaudio_dct",
    "binkaudio_rdft", "smackaudio", "vmdaudio", "paf_audio", "avc", "siren", "g728", "lc3",
    "interplay_dpcm", "xan_dpcm", "sol_dpcm", "sdx2_dpcm", "gremlin_dpcm", "derf_dpcm", "cbd2_dpcm", "wady_dpcm",
    "4gv", "8svx_exp", "8svx_fib", "acelp.kelvin", "celt", "dolby_e", "dss_sp", "dvaudio", "fastaudio", "ftr",
    "hca", "hcom", "interplayacm", "misc4", "mpegh_3d_audio", "msnsiren", "smv", "westwood_snd1", "xma1", "xma2",
}
# Codecs with a lossless and a lossy mode under one codec name. FFprobe does not say which
# mode a stream uses, so they are "unknown" unless something else settles it:
# * dts: DTS-HD Master Audio is lossless, core DTS is lossy, and the profile is not always reliable;
# * wavpack: "hybrid" mode is lossy. For a .wv file the block header says which (see _audio_stream);
# * bonk, rka: both have a lossy mode.
DUAL_MODE_CODECS = {"dts", "wavpack", "bonk", "rka"}

# Logarithmic companding (ITU-T G.711 and Acorn VIDC): 8-bit codes for a wider linear
# range. The original samples cannot be recovered, so these are lossy despite the "pcm_" name.
COMPANDED_PCM_CODECS = {
    "pcm_alaw": "8-bit logarithmic companding (G.711 A-law)",
    "pcm_mulaw": "8-bit logarithmic companding (G.711 mu-law)",
    "pcm_vidc": "8-bit logarithmic companding (Acorn VIDC)",
}

# Expected file extensions keyed by FFprobe's format_name. Lists follow the "common
# extensions" FFmpeg documents for each demuxer.
FORMAT_EXTENSIONS: dict[str, set[str]] = {
    "wav": {".wav", ".wave", ".bwf", ".rf64", ".amb"},
    "w64": {".w64"},
    "aiff": {".aif", ".aiff", ".aifc", ".afc"},
    "flac": {".flac"},
    "mp3": {".mp3", ".mp2", ".mp1", ".m2a", ".mpa", ".mpga"},
    "ogg": {".ogg", ".oga", ".opus", ".spx", ".ogx", ".ogv", ".ogm"},
    "mov,mp4,m4a,3gp,3g2,mj2": {
        ".m4a", ".m4b", ".m4r", ".m4p", ".mp4", ".m4v", ".mov", ".qt", ".3gp", ".3g2", ".3gpp", ".3gp2",
        ".f4a", ".f4b", ".f4v", ".mj2", ".isma", ".ismv", ".3ga",
    },
    "aac": {".aac", ".adts"},
    "matroska,webm": {".mka", ".mkv", ".mks", ".mk3d", ".webm", ".weba"},
    "caf": {".caf"},
    "wv": {".wv"},
    "ape": {".ape", ".apl", ".mac"},
    "asf": {".wma", ".wmv", ".asf"},
    "ac3": {".ac3"},
    "eac3": {".eac3", ".ec3"},
    "amr": {".amr", ".awb"},
    "au": {".au", ".snd"},
    "dts": {".dts", ".dtshd", ".dtsma"},
    "dtshd": {".dtshd"},
    "tta": {".tta"},
    "truehd": {".thd", ".truehd"},
    "mlp": {".mlp"},
    "dsf": {".dsf"},
    "tak": {".tak"},
    "shn": {".shn"},
    "mpc": {".mpc"},
    "mpc8": {".mpc"},
    "gsm": {".gsm"},
    "voc": {".voc"},
    "oma": {".oma", ".omg", ".aa3"},
    "sbc": {".sbc", ".msbc"},
    "aptx": {".aptx"},
    "aptx_hd": {".aptxhd"},
}

# C0 and C1 control characters except tab, line feed and carriage return.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_LOG_LINE = re.compile(r"^(?:\[(?P<context>[^\]]*)\] )?\[(?P<level>[a-z]+)\] (?P<text>.*)$")
_ERROR_LEVELS = {"error", "fatal", "panic"}
_ESTIMATED_DURATION = "Estimating duration from bitrate"


class ProbeError(RuntimeError):
    """FFprobe could not read the file as media."""


# --------------------------------------------------------------------------- #
# Low-level
# --------------------------------------------------------------------------- #


_LINE_BREAKS = re.compile("[\\r\\n\\v\\f\\x1c-\\x1e\\x85\\u2028\\u2029]")


_INPUT = "\x00input\x00"  # stands for the input path while the log is taken apart


def name_in_messages(name: str) -> str:
    """The form in which a file name appears inside FFprobe messages: one line, no control characters."""
    return sanitize_text(_LINE_BREAKS.sub(" ", name))


def _tool_lines(text: str, name: str) -> tuple[list[str], list[str]]:
    """Split FFprobe's log into (errors, warnings); pointer values removed.

    ``text`` has the input path replaced by ``_INPUT``; it is shown as ``name``, kept on
    one line so that a name with a line break cannot pass for a log line of its own.
    """
    name = name_in_messages(name)
    errors: list[str] = []
    warnings: list[str] = []
    # Only "\n" ends a log line: a file name in the message may itself contain "\r" or other breaks.
    for line in text.split("\n"):
        match = _LOG_LINE.match(line.strip())
        if not match:
            continue  # banner noise or "Last message repeated N times"
        context = match["context"]
        message = match["text"].strip()
        if context:
            message = f"[{context}] {message}"
        # The name goes in last: it is free text and must not be read as part of the log.
        message = sanitize_text(clean_tool_message(message).replace(_INPUT, name))
        target = errors if match["level"] in _ERROR_LEVELS else warnings
        if match["level"] in _ERROR_LEVELS | {"warning"} and message not in target:
            target.append(message)
    return errors, warnings


def _ffprobe(path: Path, label: str | None) -> tuple[dict[str, Any], list[str]]:
    """Run FFprobe once and return (JSON data, warning-level messages)."""
    cmd = [
        find_tool("ffprobe"),
        "-hide_banner",
        "-loglevel", "level+warning",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        *safe_input_args(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=FFPROBE_TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ProbeError(f"FFprobe timed out after {FFPROBE_TIMEOUT_SECONDS} s") from exc
    except OSError as exc:  # pragma: no cover - environment failure
        raise MediaToolError(f"Could not run ffprobe: {exc.strerror or type(exc).__name__}") from exc
    # surrogateescape keeps the bytes of a non-UTF-8 path intact so that it can be scrubbed.
    raw = proc.stderr.decode("utf-8", "surrogateescape")
    # The refusal is looked for with the path taken out: a file name is free text and may
    # itself contain the words, or a line break followed by them.
    text = scrub_paths(raw.replace("\x00", ""), path, _INPUT)
    refused = refused_format_name(text)
    if refused is not None:
        raise ProbeError(refused_format_message(refused))
    errors, warnings = _tool_lines(text, label or path.name)
    if proc.returncode != 0:
        if proc.returncode < 0:
            raise ProbeError(f"FFprobe stopped unexpectedly (signal {-proc.returncode}) while reading this file")
        raise ProbeError("; ".join(errors) or f"FFprobe exited with code {proc.returncode}")
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise ProbeError("FFprobe returned invalid JSON") from exc
    if not isinstance(data, dict) or not data.get("format"):
        raise ProbeError("; ".join(errors) or "FFprobe did not recognise a media container")
    return data, warnings


def run_ffprobe(path: Path, *, label: str | None = None) -> dict[str, Any]:
    """Raw ``-show_format -show_streams`` JSON for one file (opened through the safe-input rules)."""
    return _ffprobe(Path(path), label)[0]


@dataclass(frozen=True)
class PacketMeasurement:
    """What a demux-only pass over one stream found. Nothing is decoded."""

    packets: int
    payload_bytes: int  # size of the packets that ``seconds`` covers
    seconds: float  # time covered by those packets
    from_timestamps: bool  # False: timestamps were unusable, so the packet durations were added up

    @property
    def bitrate_bps(self) -> int:
        return round(self.payload_bytes * 8 / self.seconds)


def measure_stream_packets(path: Path, stream_index: int) -> PacketMeasurement | None:
    """Read every packet header of one stream: how many bytes there are and how much time they cover.

    Both figures come from the packets that are actually in the file, never from a
    duration the header declares, so a file that is cut short or has a damaged header is
    measured over the audio that is present. Returns ``None`` when there is nothing to
    measure with: no packets, no usable packet times, or FFprobe failed or timed out.
    """
    cmd = [
        find_tool("ffprobe"),
        "-hide_banner",
        "-loglevel", "error",
        "-select_streams", str(stream_index),
        "-show_entries", "packet=pts_time,duration_time,size",
        "-of", "compact=p=0:nk=0",
        *safe_input_args(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=PACKET_SCAN_TIMEOUT_SECONDS, check=False)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    rows: list[tuple[float | None, float | None, int]] = []
    for line in proc.stdout.decode("ascii", "replace").splitlines():
        fields = dict(part.split("=", 1) for part in line.split("|") if "=" in part)
        size = _int(fields.get("size"))
        if size is None or size < 0:
            continue
        length = _float(fields.get("duration_time"))
        rows.append((_float(fields.get("pts_time")), length if length is not None and length >= 0 else None, size))
    return _measure_packets(rows)


def _measure_packets(rows: Sequence[tuple[float | None, float | None, int]]) -> PacketMeasurement | None:
    """Reduce (start time, duration, size) rows to a measurement; ``None`` when no time can be trusted."""
    if not rows:
        return None
    total = sum(size for _, _, size in rows)
    summed = sum(length for _, length, _ in rows if length is not None) if all(r[1] is not None for r in rows) else None
    span = span_bytes = None
    if all(start is not None for start, _, _ in rows):
        first = min(start for start, _, _ in rows)  # type: ignore[type-var]
        last_start, last_length, last_size = max(rows, key=lambda r: r[0])  # type: ignore[arg-type,return-value]
        if last_length is None:
            # The container does not say how long the last packet is: measure up to where it starts.
            span, span_bytes = last_start - first, total - last_size
        else:
            span = max(start + (length or 0.0) for start, length, _ in rows) - first  # type: ignore[operator]
            span_bytes = total
    # Timestamps do not accumulate rounding, so they are preferred. When they are far from
    # what the durations add up to they are not a measure of the audio present: some demuxers
    # give every packet the same timestamp, and timestamps can jump. The durations are used then.
    if span is not None and span > 0 and (summed is None or abs(span - summed) <= 0.1 * summed):
        seconds, payload, from_timestamps = span, span_bytes, True
    elif summed is not None and summed > 0:
        seconds, payload, from_timestamps = summed, total, False
    else:
        return None
    if not payload or payload <= 0 or not math.isfinite(seconds):
        return None
    return PacketMeasurement(packets=len(rows), payload_bytes=payload, seconds=seconds, from_timestamps=from_timestamps)


def measure_stream_bitrate(path: Path, stream_index: int) -> int | None:
    """Average bitrate of one stream over the packets present (see :func:`measure_stream_packets`).

    ``None``, never 0, when it cannot be measured.
    """
    measured = measure_stream_packets(path, stream_index)
    return measured.bitrate_bps if measured is not None and measured.bitrate_bps > 0 else None


# --------------------------------------------------------------------------- #
# Parsing helpers
# --------------------------------------------------------------------------- #


def _int(value: Any) -> int | None:
    try:
        result = int(value)
    except (TypeError, ValueError):
        return None
    return result


def _positive_int(value: Any) -> int | None:
    """FFprobe prints 0 for a sample rate or channel count it could not determine."""
    result = _int(value)
    return result if result is not None and result > 0 else None


def _float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def sanitize_text(value: Any) -> str:
    """Make untrusted metadata safe to store and display (no control characters, bounded length)."""
    text = _CONTROL_CHARS.sub("", display_text(str(value)))
    if len(text) > MAX_TAG_VALUE_CHARS:
        text = text[:MAX_TAG_VALUE_CHARS] + "…"
    return text


def _tags(raw: dict[str, Any] | None) -> dict[str, str]:
    if not raw:
        return {}
    return {sanitize_text(k).lower(): sanitize_text(v) for k, v in raw.items()}


_TAG_DURATION = re.compile(r"^(\d+):([0-5]?\d):([0-5]?\d(?:\.\d+)?)$")


def parse_tag_duration(value: str | None) -> float | None:
    """Parse a Matroska/WebM ``DURATION`` stream tag (``HH:MM:SS.nnnnnnnnn``) into seconds."""
    match = _TAG_DURATION.match((value or "").strip())
    if not match:
        return None
    return int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])


def classify_compression(codec_name: str | None) -> str:
    if not codec_name:
        return "unknown"
    if codec_name in COMPANDED_PCM_CODECS:
        return "lossy"
    if codec_name in DUAL_MODE_CODECS:
        return "unknown"  # one name, a lossless and a lossy mode
    if codec_name.startswith(("pcm_", "dsd_")) or codec_name in LOSSLESS_CODECS:
        return "lossless"
    if codec_name in LOSSY_CODECS or codec_name.startswith("adpcm_"):
        return "lossy"
    return "unknown"


_PCM_RE = re.compile(r"^pcm_([suf])(\d+)")


def _sample_type_from_format(sample_fmt: str | None) -> str | None:
    fmt = (sample_fmt or "").lower()
    if fmt.startswith(("flt", "dbl")):
        return "float"
    if fmt.startswith(("u8", "s16", "s32", "s64")):
        return "integer"
    return None


def _bit_depth(stream: dict[str, Any], compression: str) -> tuple[int | None, str | None, str | None]:
    """Return (stored_bit_depth, stored_sample_type, note)."""
    codec = stream.get("codec_name") or ""
    sample_fmt = stream.get("sample_fmt")
    if codec in COMPANDED_PCM_CODECS:
        return (
            None,
            None,
            f"{COMPANDED_PCM_CODECS[codec]}: each sample is stored as an 8-bit non-linear code, not as linear "
            f"8-bit PCM, and the original samples cannot be recovered exactly. The decoder expands it to "
            f"'{sample_fmt}'. There is no linear stored bit depth.",
        )
    if codec.startswith("dsd_"):
        rate = _positive_int(stream.get("sample_rate"))
        detail = (
            f" FFmpeg reports DSD as one byte per eight 1-bit samples, so the reported sample rate ({rate} Hz) "
            f"is the byte rate; the 1-bit sample rate is {rate * 8} Hz."
            if rate
            else ""
        )
        return 1, None, "DSD: 1-bit delta-sigma samples, not multi-bit PCM." + detail + " Decoding converts it to PCM."
    if compression == "lossy":
        return (
            None,
            None,
            f"Lossy codec: there is no stored PCM bit depth. The decoder outputs '{sample_fmt}', "
            "which says nothing about the original recording precision.",
        )
    declared = _positive_int(stream.get("bits_per_raw_sample")) or _positive_int(stream.get("bits_per_sample"))
    if compression != "lossless":
        if codec in DUAL_MODE_CODECS:
            return (
                None,
                None,
                f"The codec '{codec}' has a lossless and a lossy mode, and FFprobe does not say which one this "
                "stream uses, so no stored bit depth is stated.",
            )
        if declared:
            return (
                None,
                None,
                f"FFprobe reports {declared} bits per sample for this codec, but Audio Workbench does not know "
                "whether the codec is lossless, so no stored bit depth is stated.",
            )
        return None, None, "Bit depth not declared for this codec."
    m = _PCM_RE.match(codec)
    if m:
        kind = "float" if m.group(1) == "f" else "integer"
        return int(m.group(2)), kind, None
    if declared:
        # The decoder's output format is what tells integer from float storage (e.g. WavPack float).
        return declared, _sample_type_from_format(sample_fmt), None
    return None, None, "Lossless codec, but the container/codec did not declare a bit depth."


def _expected_wave_codec(wave: WaveFormat) -> str | None:
    """FFmpeg decoder that matches the sample size a WAVE_FORMAT_EXTENSIBLE header declares."""
    suffix = "be" if wave.big_endian else "le"
    bits = wave.bits_per_sample
    if wave.sub_format == "pcm":
        if bits == 8:
            return "pcm_u8"
        return f"pcm_s{bits}{suffix}" if bits in (16, 24, 32, 64) else None
    if wave.sub_format == "float":
        return f"pcm_f{bits}{suffix}" if bits in (32, 64) else None
    return None


_PCM_DECODER_FORMATS = {"u8": "u8", "s16": "s16", "s24": "s32", "s32": "s32", "s64": "s64", "f32": "flt", "f64": "dbl"}


def _pcm_long_name(codec: str) -> str:
    m = re.match(r"^pcm_([suf])(\d+)(le|be)?$", codec)
    if not m:
        return codec
    kind = {"s": "signed", "u": "unsigned", "f": "floating point"}[m[1]]
    order = {"le": " little-endian", "be": " big-endian", None: ""}[m[3]]
    return f"PCM {m[2]}-bit {kind}{order}" if m[1] == "f" else f"PCM {kind} {m[2]}-bit{order}"


def file_extension(name: str) -> str:
    """Lower-case extension including the dot; a name such as ``.wav`` counts as extension ``.wav``."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    head, dot, tail = base.rpartition(".")
    return f".{tail.lower()}" if dot and tail else ""


def _expected_extensions(format_name: str | None) -> set[str] | None:
    if not format_name:
        return None
    if format_name in FORMAT_EXTENSIONS:
        return FORMAT_EXTENSIONS[format_name]
    return None


def check_extension(path: Path | str, format_name: str | None) -> ExtensionCheck:
    ext = file_extension(str(path))
    expected = _expected_extensions(format_name)
    if expected is None:
        return ExtensionCheck(extension=ext, expected_extensions=[], status="unknown")
    return ExtensionCheck(
        extension=ext,
        expected_extensions=sorted(expected),
        status="match" if ext in expected else "mismatch",
    )


def _plural(count: int, noun: str) -> str:
    return f"{count:,} {noun}" + ("" if count == 1 else "s")


def _data_size_check(extent: DataExtent | None) -> tuple[DataSizeCheck | None, list[Issue]]:
    """Turn the header's declared data size into a report field plus any issue."""
    if extent is None:
        return None, []
    check = DataSizeCheck(
        container=extent.container,
        declared_bytes=extent.declared_bytes,
        present_bytes=extent.present_bytes if extent.declared_bytes is None
        else min(extent.present_bytes, extent.declared_bytes),
        missing_bytes=extent.missing_bytes,
        missing_frames=extent.missing_frames,
        missing_seconds=extent.missing_seconds,
    )
    if extent.declared_bytes is None:
        return check, [
            Issue(
                code="data_size_undeclared",
                message=(
                    "The header does not declare the size of the audio data (typical of a file that was "
                    "streamed or written to a pipe), so truncation cannot be detected from the header."
                ),
                severity="info",
            )
        ]
    if extent.unchunked_bytes:
        stray = extent.unchunked_bytes
        if extent.bytes_per_frame and extent.sample_rate_hz:
            frames = stray // extent.bytes_per_frame
            as_audio = f" If they are audio, that is {_plural(frames, 'sample frame')} ({frames / extent.sample_rate_hz:.3f} s)."
        else:
            as_audio = ""
        declared = extent.declared_bytes or 0
        length = (
            f" ({declared // extent.bytes_per_frame / extent.sample_rate_hz:.3f} s)"
            if extent.bytes_per_frame and extent.sample_rate_hz else ""
        )
        return check, [
            Issue(
                code="undeclared_data",
                message=(
                    f"{_plural(stray, 'byte')} inside the file's RIFF chunk follow the declared audio data without "
                    f"forming valid chunks.{as_audio} Players, and this tool, read only the "
                    f"{_plural(declared, 'declared byte')}{length}; the header's data size may be wrong."
                ),
            )
        ]
    if not extent.missing_bytes:
        return check, []
    if extent.missing_frames is not None and extent.missing_seconds is not None:
        seconds = extent.missing_seconds
        amount = f"{_plural(extent.missing_frames, 'sample frame')}, {seconds:.3f} s" if seconds >= 0.001 else (
            f"{_plural(extent.missing_frames, 'sample frame')}, {seconds * 1000:.3f} ms"
        )
    else:
        share = 100.0 * extent.missing_bytes / extent.declared_bytes
        amount = f"{share:.1f} % of the declared data; the missing duration is not computed for compressed audio"
    return check, [
        Issue(
            code="truncated_data",
            message=(
                f"The header declares {_plural(extent.declared_bytes, 'byte')} of audio data but only "
                f"{extent.present_bytes:,} are present: {_plural(extent.missing_bytes, 'byte')} missing "
                f"({amount}). The file is truncated or its header is wrong."
            ),
            severity="error",
        )
    ]


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


def build_technical_report(
    path: Path,
    data: dict[str, Any],
    *,
    display_name: str | None = None,
    probe_messages: Sequence[str] = (),
    headers: HeaderFacts | None = None,
    measure_bitrate: bool = True,
) -> tuple[TechnicalReport, list[Issue]]:
    """Convert raw FFprobe JSON into a :class:`TechnicalReport` plus warnings."""
    path = Path(path)
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    issues: list[Issue] = []
    if headers is None:
        headers = inspect_headers(path)
    size_bytes = path.stat().st_size
    duration_is_estimate = any(_ESTIMATED_DURATION in m for m in probe_messages)

    container = ContainerInfo(
        format_name=fmt.get("format_name"),
        format_long_name=fmt.get("format_long_name"),
        probe_score=_int(fmt.get("probe_score")),
        duration_seconds=_float(fmt.get("duration")),
        start_time_seconds=_float(fmt.get("start_time")),
        overall_bitrate_bps=_positive_int(fmt.get("bit_rate")),
        stream_count=len(streams),
        duration_is_estimate=duration_is_estimate,
    )

    work = _Work(path=path, streams=streams, container=container, headers=headers, issues=issues, measure=measure_bitrate)
    audio: list[AudioStreamInfo] = []
    artwork: list[ArtworkInfo] = []
    other: list[str] = []
    for s in streams:
        ctype = s.get("codec_type")
        if ctype == "audio":
            audio.append(_audio_stream(work, s, is_first_audio=not audio))
        elif ctype == "video" and (s.get("disposition") or {}).get("attached_pic") == 1:
            artwork.append(
                ArtworkInfo(
                    stream_index=_int(s.get("index")) or 0,
                    codec_name=s.get("codec_name"),
                    width=_int(s.get("width")),
                    height=_int(s.get("height")),
                )
            )
        else:
            other.append(str(ctype or "unknown"))

    raw_name = display_name or path.name
    name = sanitize_text(raw_name)
    size_check, size_issues = _data_size_check(headers.data_extent)
    report = TechnicalReport(
        file_name=name,
        size_bytes=size_bytes,
        container=container,
        audio_streams=audio,
        other_stream_types=other,
        artwork=artwork,
        tags=_tags(fmt.get("tags")),
        extension_check=check_extension(name, container.format_name),
        data_size_check=size_check,
    )
    issues.extend(size_issues)

    if has_undecodable_bytes(raw_name):
        issues.append(
            Issue(
                code="file_name_not_utf8",
                message=(
                    "The file name is not valid UTF-8. Bytes that could not be decoded are shown as \\xNN "
                    f"in '{name}'."
                ),
                severity="info",
            )
        )
    if not audio:
        issues.append(Issue(code="no_audio_stream", message="No audio stream was found in this file.", severity="error"))
    if len(audio) > 1:
        issues.append(
            Issue(
                code="multiple_audio_streams",
                message=f"{len(audio)} audio streams found; waveform and analysis use the first one (index {audio[0].index}).",
                severity="info",
            )
        )
    ext = report.extension_check
    if ext.status == "mismatch":
        issues.append(
            Issue(
                code="extension_mismatch",
                message=(
                    f"The file extension '{ext.extension or '(none)'}' does not match the detected container "
                    f"'{container.format_name}' (expected one of {', '.join(ext.expected_extensions)})."
                ),
            )
        )
    elif ext.status == "unknown":
        issues.append(
            Issue(
                code="extension_check_unavailable",
                message=f"No extension rule for container '{container.format_name}'; extension not checked.",
                severity="info",
            )
        )
    if container.probe_score is not None and container.probe_score <= LOW_PROBE_SCORE:
        issues.append(
            Issue(
                code="low_probe_score",
                message=f"FFprobe's container detection score is low ({container.probe_score}/100); the format may be guessed.",
            )
        )
    if container.format_name in HEADERLESS_FORMATS:
        first = audio[0] if audio else None
        assumed = (
            f"{first.sample_rate_hz} Hz, {first.channels} channel(s), codec {first.codec_name}"
            if first is not None else "its defaults"
        )
        issues.append(
            Issue(
                code="headerless_format_assumed",
                message=(
                    f"'{container.format_name}' is a headerless format: the file holds only sample data and stores "
                    "no sample rate, channel count or sample format. FFmpeg chose this format from the file "
                    f"extension alone and assumed {assumed}. The sample rate, channel count, duration, bitrate and "
                    "everything measured on the timeline are right only if that assumption is; any file at all, "
                    "audio or not, is accepted under this extension."
                ),
            )
        )
    if container.duration_seconds is None:
        issues.append(
            Issue(code="duration_unavailable", message="The container does not report a duration (possibly truncated or a raw stream).")
        )
    elif container.duration_is_estimate:
        issues.append(
            Issue(
                code="duration_estimated",
                message=(
                    f"FFprobe derived the duration ({container.duration_seconds:.3f} s) from the bitrate and the "
                    "file size, not from a length stored in the file. It is an estimate and may be inaccurate."
                    f"{work.estimate_detail} A deep decode check measures the real length."
                ),
            )
        )
    if headers.ogg_ends_with_eos is False:
        issues.append(
            Issue(
                code="ogg_no_end_of_stream",
                message=(
                    "The last Ogg page is incomplete or does not carry the end-of-stream flag. The file may be "
                    "truncated; Ogg has no total-length field, so the amount missing cannot be known. Some "
                    "recordings of live streams also end this way."
                ),
            )
        )
    if other:
        issues.append(
            Issue(
                code="non_audio_streams",
                message=f"Non-audio streams present: {', '.join(other)}. Only audio is inspected.",
                severity="info",
            )
        )
    notes = [m for m in probe_messages if _ESTIMATED_DURATION not in m]
    if notes:
        more = f" (+{len(notes) - MAX_PROBE_MESSAGES} more)" if len(notes) > MAX_PROBE_MESSAGES else ""
        issues.append(
            Issue(
                code="probe_messages",
                message=f"FFprobe reported while reading the header: {'; '.join(notes[:MAX_PROBE_MESSAGES])}{more}",
                severity="info",
            )
        )
    return report, issues


@dataclass
class _Work:
    """State shared while one report is built."""

    path: Path
    streams: list[dict[str, Any]]
    container: ContainerInfo
    headers: HeaderFacts
    issues: list[Issue]
    measure: bool  # may the demux-only packet scan be run?
    estimate_detail: str = ""  # appended to the "duration_estimated" message
    _packets: dict[int, PacketMeasurement | None] | None = None

    def packets(self, index: int) -> PacketMeasurement | None:
        """Packet measurement of one stream, made at most once; ``None`` when not allowed or not possible."""
        if not self.measure:
            return None
        if self._packets is None:
            self._packets = {}
        if index not in self._packets:
            self._packets[index] = measure_stream_packets(self.path, index)
        return self._packets[index]


def _is_fixed_rate(codec: str | None) -> bool:
    """Uncompressed PCM (linear or companded) and DSD: the bitrate is exact by definition."""
    return bool(codec) and (codec or "").startswith(("pcm_", "dsd_"))


def _audio_stream(work: _Work, s: dict[str, Any], *, is_first_audio: bool) -> AudioStreamInfo:
    container, headers, issues = work.container, work.headers, work.issues
    index = _int(s.get("index")) or 0
    codec = s.get("codec_name")
    long_name = s.get("codec_long_name")
    sample_fmt = s.get("sample_fmt")
    sample_rate = _positive_int(s.get("sample_rate"))
    channels = _positive_int(s.get("channels"))
    declared_bitrate = _positive_int(s.get("bit_rate"))
    tags = _tags(s.get("tags"))

    duration = _float(s.get("duration"))
    duration_source: str | None = "stream" if duration is not None else None
    if duration is None:
        duration = parse_tag_duration(tags.get("duration"))
        duration_source = "stream_tag" if duration is not None else None
    stream_duration_is_estimate = container.duration_is_estimate and duration_source == "stream"

    # ---- WAVE header facts (a WAVE file has exactly one audio stream) ----
    wave = headers.wave_format if is_first_audio and container.format_name in ("wav", "w64") else None
    valid_bits: int | None = None
    override: str | None = None
    extra_note: str | None = None
    if wave is not None and wave.extensible and wave.sub_format in ("pcm", "float"):
        if wave.valid_bits_per_sample and 0 < wave.valid_bits_per_sample <= wave.bits_per_sample:
            valid_bits = wave.valid_bits_per_sample
        expected = _expected_wave_codec(wave)
        if expected and codec and codec.startswith("pcm_") and codec != expected:
            override = expected
            kind = "integer" if wave.sub_format == "pcm" else "floating-point"
            issues.append(
                Issue(
                    code="decoder_corrected",
                    message=(
                        f"FFprobe identified this stream as '{codec}', but the WAVE header declares {kind} PCM "
                        f"in {wave.bits_per_sample}-bit samples"
                        + (f" with {valid_bits} valid bits" if valid_bits else "")
                        + f". It is reported, and must be decoded, as '{expected}'. Duration and bitrate are "
                        "computed from the header instead of FFprobe's values."
                    ),
                )
            )
            codec, long_name = expected, _pcm_long_name(expected)
            sample_fmt = _PCM_DECODER_FORMATS.get(expected.removeprefix("pcm_").removesuffix("le").removesuffix("be"))
            if wave.is_linear:
                declared_bitrate = wave.sample_rate_hz * wave.block_align * 8
        if valid_bits is not None and valid_bits < wave.bits_per_sample:
            extra_note = (
                f"{valid_bits} valid bits in a {wave.bits_per_sample}-bit container (WAVE_FORMAT_EXTENSIBLE): each "
                f"sample is stored in {wave.bits_per_sample} bits, of which the header declares {valid_bits} as "
                "meaningful."
            )

    # ---- Duration of uncompressed PCM in a WAVE file: the header is exact where FFprobe guesses ----
    # FFprobe does not use the Wave64 data size, and for a WAVE file that is cut short, streamed
    # or mis-identified it derives the duration from the bitrate. The frames that are present,
    # counted from the header, are exact.
    extent = headers.data_extent if wave is not None else None
    if (
        wave is not None and wave.is_linear and extent is not None and extent.present_frames is not None
        and codec and codec.startswith("pcm_") and codec not in COMPANDED_PCM_CODECS
        and (override is not None or stream_duration_is_estimate)
    ):
        duration = extent.present_frames / wave.sample_rate_hz
        duration_source = "header"
        stream_duration_is_estimate = False
        container.duration_seconds = duration
        container.duration_is_estimate = False
        if override is not None and duration > 0:
            container.overall_bitrate_bps = round(work.path.stat().st_size * 8 / duration)

    # ---- Other constant-rate audio whose duration FFprobe derived from the bitrate ----
    # (file size - header) / byte rate is exact when everything after the header is audio.
    # The packets say whether it is: when they cover the same time, nothing was estimated.
    if stream_duration_is_estimate and _is_fixed_rate(codec) and duration is not None:
        packets = work.packets(index)
        if packets is not None and packets.from_timestamps:
            if abs(packets.seconds - duration) <= FIXED_RATE_DURATION_TOLERANCE_SECONDS:
                stream_duration_is_estimate = False
                if len(work.streams) == 1:
                    container.duration_is_estimate = False
            else:
                work.estimate_detail = f" The audio packets present cover {packets.seconds:.3f} s."

    compression = classify_compression(codec)
    mode_note: str | None = None
    if codec == "wavpack" and is_first_audio and container.format_name == "wv" and headers.wavpack_hybrid is not None:
        # The block header settles what the codec name leaves open.
        compression = "lossy" if headers.wavpack_hybrid else "lossless"
        if headers.wavpack_hybrid:
            mode_note = (
                "WavPack hybrid mode: this file on its own is lossy. A correction file (.wvc), if one exists, "
                "is not read."
            )
    depth, depth_type, depth_note = _bit_depth({**s, "codec_name": codec, "sample_fmt": sample_fmt}, compression)
    depth_note = " ".join(note for note in (mode_note, depth_note, extra_note) if note) or None

    if sample_rate is None or channels is None:
        missing = " and ".join(
            label for label, value in (("sample rate", sample_rate), ("channel count", channels)) if value is None
        )
        issues.append(
            Issue(
                code="stream_parameters_unavailable",
                message=(
                    f"FFprobe could not determine the {missing} of audio stream {index}. The stream cannot be "
                    "decoded reliably; the file may be damaged or cut off inside its header."
                ),
                # The first audio stream is the one every analysis uses: without these it cannot be analysed.
                severity="error" if is_first_audio else "warning",
            )
        )

    # A Matroska/WebM track DURATION tag is the track's end time, which includes its start offset;
    # the packets present are compared with the track's own length.
    start = _float(s.get("start_time")) or 0.0
    track_start = 0.0
    if (
        duration is not None and duration_source == "stream_tag" and start > 0
        and set((container.format_name or "").split(",")) & {"matroska", "webm"}
    ):
        track_start = start
    bitrate, bitrate_source, bitrate_note = _bitrate(
        work, index, codec, declared_bitrate, duration, stream_duration_is_estimate, track_start=track_start,
        measure=override is None and not (headers.data_extent and headers.data_extent.missing_bytes),
    )

    return AudioStreamInfo(
        index=index,
        codec_name=codec,
        codec_long_name=long_name,
        codec_profile=s.get("profile"),
        compression=compression,  # type: ignore[arg-type]
        sample_rate_hz=sample_rate,
        channels=channels,
        channel_layout=s.get("channel_layout") or None,
        decoder_sample_format=sample_fmt,
        stored_bit_depth=depth,
        stored_sample_type=depth_type,  # type: ignore[arg-type]
        bit_depth_note=depth_note,
        bitrate_bps=bitrate,
        bitrate_source=bitrate_source,  # type: ignore[arg-type]
        duration_seconds=duration,
        start_time_seconds=_float(s.get("start_time")),
        tags=tags,
        valid_bits_per_sample=valid_bits,
        decoder_override=override,
        nominal_bitrate_bps=declared_bitrate,
        bitrate_note=bitrate_note,
        duration_source=duration_source,  # type: ignore[arg-type]
        duration_is_estimate=stream_duration_is_estimate,
    )


def _close(a: int, b: int, tolerance: float = BITRATE_TOLERANCE) -> bool:
    return abs(a - b) <= tolerance * b


def _declared_text(declared: float, track_start: float) -> str:
    """The declared duration as the header gives it, with the track's own length when it starts late."""
    if track_start > 0:
        return (f"{declared:.3f} s (the track's end time; its audio starts at {track_start:.3f} s, so the track "
                f"is {declared - track_start:.3f} s long)")
    return f"{declared:.3f} s"


def _duration_disagrees(
    work: _Work, index: int, packets: PacketMeasurement, declared: float | None, track_start: float = 0.0
) -> bool:
    """Report when the packets present do not cover the declared duration. True when they do not.

    ``track_start`` is taken off a declared figure that is the track's end time (Matroska/WebM), so
    the packets are compared with the track's own length.
    """
    if declared is None or declared - track_start <= 0:
        return False
    length = declared - track_start
    ratio = SPAN_TOLERANCE_RATIO if packets.from_timestamps else SUMMED_SPAN_TOLERANCE_RATIO
    if abs(packets.seconds - length) <= max(SPAN_TOLERANCE_SECONDS, ratio * length):
        return False
    if packets.seconds < length:
        reading = "The file may be truncated, or its header may be wrong."
    else:
        reading = "The header or the packet timestamps may be wrong."
    work.issues.append(
        Issue(
            code="declared_duration_mismatch",
            message=(
                f"The header declares a duration of {_declared_text(declared, track_start)} for audio stream {index}, but the audio "
                f"packets present cover {packets.seconds:.3f} s. {reading} A deep decode check measures the "
                "decoded length."
            ),
        )
    )
    return True


def _bitrate(
    work: _Work,
    index: int,
    codec: str | None,
    declared: int | None,
    duration: float | None,
    duration_is_estimate: bool,
    *,
    measure: bool,
    track_start: float = 0.0,
) -> tuple[int | None, str, str | None]:
    """Choose the bitrate to show for one audio stream: (value, source, note).

    A declared stream bitrate is only shown as *the* bitrate when it is exact by
    definition (PCM, DSD) or agrees with the file; otherwise the average is measured from
    the packets present: their sizes over the time they cover, never over a declared
    duration. The whole-file bitrate stands in only when this stream is the whole file.
    """
    overall = work.container.overall_bitrate_bps
    only_stream = len(work.streams) == 1
    if declared and _is_fixed_rate(codec):
        return declared, "stream", None
    if declared and overall and _close(declared, overall):
        note = (
            "FFprobe's figure for a file that declares neither a length nor an average bitrate; like the "
            "duration, it is an estimate."
            if duration_is_estimate
            else None
        )
        return declared, "stream", note
    if declared is None and only_stream and overall:
        return (
            overall,
            "container",
            "FFprobe's whole-file bitrate: the file size divided by the container duration. It includes "
            "container and tag overhead; this is the file's only stream.",
        )

    packets = work.packets(index) if measure and not duration_is_estimate else None
    if packets is not None and packets.bitrate_bps > 0:
        disagrees = _duration_disagrees(work, index, packets, duration, track_start)
        measured = packets.bitrate_bps
        if declared and _close(declared, measured, BITRATE_CONFIRM_TOLERANCE):
            return declared, "stream", None
        note = "Measured average: the total size of this stream's packets divided by the time they cover"
        note += (
            f" ({packets.seconds:.3f} s of audio is present; the header declares {_declared_text(duration, track_start)})."
            if disagrees and duration is not None
            else "."
        )
        if declared:
            note += (
                f" The stream header declares {declared} bps, which is a nominal or declared figure and "
                "not the average of this file."
            )
        return measured, "measured", note
    if declared:
        return (
            declared,
            "stream",
            "Declared by the stream header; it does not match the whole-file bitrate and could not be "
            "checked against the packet sizes.",
        )
    return None, "unavailable", None


LIMITATIONS = [
    "Bitrate mode (constant/variable) is not reported by FFprobe and is not inferred.",
    "Container duration can be an estimate for some formats (e.g. MP3 without a Xing/VBRI header, raw ADTS AAC). "
    "When FFprobe derived it from the bitrate, the result is flagged (duration_is_estimate); run a deep decode "
    "check to measure the decoded length. The flag is not set where the value is exact: uncompressed PCM in "
    "WAVE/Wave64 (counted from the header) and other constant-rate audio whose packets cover the same time.",
    "A measured bitrate is the size of the packets present divided by the time they cover. The declared "
    "duration is compared with that time only when the bitrate has to be measured (warning "
    "'declared_duration_mismatch'); a file whose declared bitrate matches its size is not scanned.",
    "Lossless or lossy is not stated for codecs that have both modes under one name (DTS, Bonk, RKA, and "
    "WavPack outside a .wv file, where the block header cannot be read).",
    "Truncation is detected from the header only where the header declares the audio data size: RIFF/WAVE, "
    "RF64/BW64, Wave64 and AIFF/AIFF-C (error 'truncated_data'). A WAVE file whose header leaves the size open "
    "(streamed) cannot be checked. Ogg has no length field: a missing end-of-stream page is reported as a "
    "warning only. MP3, raw AAC (ADTS), AC-3 and other raw streams declare no length at all, so a cut that "
    "falls between frames cannot be detected by any check. FLAC, MP4/M4A, Matroska/WebM, CAF and similar "
    "formats declare a duration; missing audio shows up in the deep decode check, not in this report.",
    "Header inspection alone cannot detect every corruption; the deep decode check reports decoder errors.",
    "Only self-contained media files are opened. Playlists, scripts, image sequences and similar container "
    "types that refer to other files are refused.",
]


def describe_missing(path: Path) -> None:
    """Raise with a reason when ``path`` is not a regular file. The name is left to the caller."""
    if path.is_file():
        return
    if path.is_symlink() and not path.exists():
        raise FileNotFoundError("broken symbolic link (its target does not exist)")
    if not path.exists():
        raise FileNotFoundError("file not found")
    if path.is_dir():
        raise ProbeError("this is a folder, not a file")
    raise ProbeError("not a regular file (pipe, socket or device)")


def probe_file(
    path: Path,
    *,
    compute_hash: bool = True,
    display_name: str | None = None,
    measure_bitrate: bool = True,
) -> ResultEnvelope[TechnicalReport]:
    """Probe one file and return a technical-report envelope. Read-only.

    ``measure_bitrate=False`` skips the demux-only packet scan that is otherwise run when
    the declared stream bitrate does not match the file.
    """
    path = Path(path)
    describe_missing(path)
    data, messages = _ffprobe(path, display_name)
    report, issues = build_technical_report(
        path, data, display_name=display_name, probe_messages=messages, measure_bitrate=measure_bitrate
    )
    digest = sha256_file(path) if compute_hash else None
    first = report.audio_streams[0] if report.audio_streams else None

    source = SourceRef(
        file_id=(digest[:16] if digest else _fallback_id(path)),
        file_name=report.file_name,
        size_bytes=report.size_bytes,
        sha256=digest,
        duration_seconds=report.container.duration_seconds,
        sample_rate_hz=first.sample_rate_hz if first else None,
        channels=first.channels if first else None,
    )
    analysis = Analysis[TechnicalReport](
        type="technical_probe",
        engine="ffprobe",
        engine_version=tool_version("ffprobe"),
        method=(
            "FFprobe content detection (-show_format -show_streams, JSON output); extension compared, never "
            "trusted. Audio Workbench also reads the container header itself to compare the declared audio "
            "data size with the bytes present (WAVE, RF64, Wave64, AIFF), to read the WAVE fmt chunk, and to "
            "check the last Ogg page and the WavPack mode flag. Where a declared stream bitrate does not match "
            "the file, the average is measured from the sizes and times of the packets present (demux only, "
            "no decoding)."
        ),
        parameters={"sha256": compute_hash, "measure_bitrate": measure_bitrate},
        results=report,
        warnings=[i for i in issues if i.severity != "error"],
        errors=[i for i in issues if i.severity == "error"],
        limitations=list(LIMITATIONS),
    )
    return ResultEnvelope[TechnicalReport](source=source, analysis=analysis)


def _fallback_id(path: Path) -> str:
    st = Path(path).stat()
    name = display_text(Path(path).name)
    return hashlib.sha256(f"{name}:{st.st_size}:{st.st_mtime_ns}".encode()).hexdigest()[:16]
