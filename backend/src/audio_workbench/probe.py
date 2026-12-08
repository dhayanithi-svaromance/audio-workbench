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
    is_refused_format,
    safe_input_args,
    scrub_paths,
    tool_version,
    REFUSED_FORMAT_MESSAGE,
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

LOSSLESS_CODECS = {
    "flac", "alac", "wavpack", "ape", "tta", "mlp", "truehd", "shorten", "tak", "s302m",
    "wmalossless", "ralf", "mp4als", "dst", "osq", "rka", "bonk", "wavarc",
}
LOSSY_CODECS = {
    "mp3", "mp2", "mp1", "mp3float", "mp3adu", "mp3on4", "aac", "aac_latm", "vorbis", "opus", "ac3", "eac3",
    "ac4", "wmav1", "wmav2", "wmapro", "wmavoice", "amr_nb", "amr_wb", "speex", "gsm", "gsm_ms",
    "cook", "ra_144", "ra_288", "sipr", "atrac1", "atrac3", "atrac3p", "atrac3al", "atrac3pal", "atrac9",
    "qdm2", "qdmc", "qcelp", "evrc", "nellymoser", "g723_1", "g729", "ilbc", "aptx", "aptx_hd", "sbc",
    "codec2", "roq_dpcm", "dfpwm", "comfortnoise", "musepack7", "musepack8", "twinvq", "metasound",
    "truespeech", "dsicinaudio", "imc", "iac", "mace3", "mace6", "bmv_audio", "binkaudio_dct",
    "binkaudio_rdft", "smackaudio", "vmdaudio", "paf_audio", "on2avc", "siren", "g728", "lc3",
    "interplay_dpcm", "xan_dpcm", "sol_dpcm", "sdx2_dpcm", "gremlin_dpcm", "derf_dpcm", "cbd2_dpcm", "wady_dpcm",
}
# Note: DTS is deliberately absent; DTS-HD MA is lossless while core DTS is lossy,
# and the profile alone is not always reliable, so it is reported as "unknown".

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
        ".f4a", ".f4b", ".f4v", ".mj2", ".isma", ".ismv",
    },
    "aac": {".aac", ".adts"},
    "matroska,webm": {".mka", ".mkv", ".mks", ".mk3d", ".webm", ".weba"},
    "caf": {".caf"},
    "wv": {".wv"},
    "ape": {".ape", ".apl", ".mac"},
    "asf": {".wma", ".wmv", ".asf"},
    "ac3": {".ac3"},
    "eac3": {".eac3", ".ec3"},
    "amr": {".amr"},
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


def _tool_lines(raw: bytes, path: Path, label: str | None) -> tuple[list[str], list[str]]:
    """Split FFprobe's log into (errors, warnings); paths scrubbed, pointer values removed."""
    # surrogateescape keeps the bytes of a non-UTF-8 path intact so that it can be scrubbed.
    text = scrub_paths(raw.decode("utf-8", "surrogateescape"), path, label)
    errors: list[str] = []
    warnings: list[str] = []
    for line in text.splitlines():
        match = _LOG_LINE.match(line.strip())
        if not match:
            continue  # banner noise or "Last message repeated N times"
        context = match["context"]
        message = match["text"].strip()
        if context:
            message = f"[{context}] {message}"
        message = sanitize_text(clean_tool_message(message))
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
    if is_refused_format(proc.stderr.decode("utf-8", "replace")):
        raise ProbeError(REFUSED_FORMAT_MESSAGE)
    errors, warnings = _tool_lines(proc.stderr, path, label)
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


def measure_stream_bitrate(path: Path, stream_index: int, duration_seconds: float | None) -> int | None:
    """Average bitrate of one stream: the sum of its packet sizes over its duration.

    Demux-only (nothing is decoded). Returns ``None`` when it cannot be measured: no
    duration, no packets, or FFprobe failed or timed out.
    """
    if not duration_seconds or duration_seconds <= 0:
        return None
    cmd = [
        find_tool("ffprobe"),
        "-hide_banner",
        "-loglevel", "error",
        "-select_streams", str(stream_index),
        "-show_entries", "packet=size",
        "-of", "csv=p=0",
        *safe_input_args(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=PACKET_SCAN_TIMEOUT_SECONDS, check=False)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    total = 0
    for line in proc.stdout.split():
        size = line.split(b",", 1)[0]
        if size.isdigit():
            total += int(size)
    return round(total * 8 / duration_seconds) if total > 0 else None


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

    audio: list[AudioStreamInfo] = []
    artwork: list[ArtworkInfo] = []
    other: list[str] = []
    for s in streams:
        ctype = s.get("codec_type")
        if ctype == "audio":
            audio.append(_audio_stream(path, s, streams, container, headers, issues, measure_bitrate, not audio))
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
                    f"FFprobe estimated the duration ({container.duration_seconds:.3f} s) from the bitrate, "
                    "because the file does not declare a usable length. It is an estimate and may be "
                    "inaccurate; a deep decode check measures the real length."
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


def _audio_stream(
    path: Path,
    s: dict[str, Any],
    streams: list[dict[str, Any]],
    container: ContainerInfo,
    headers: HeaderFacts,
    issues: list[Issue],
    measure_bitrate: bool,
    is_first_audio: bool,
) -> AudioStreamInfo:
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
            extent = headers.data_extent
            if wave.is_linear:
                declared_bitrate = wave.sample_rate_hz * wave.block_align * 8
                if extent is not None and extent.present_frames is not None:
                    duration = extent.present_frames / wave.sample_rate_hz
                    duration_source = "header"
                    stream_duration_is_estimate = False
                    container.duration_seconds = duration
                    if duration > 0:
                        container.overall_bitrate_bps = round(path.stat().st_size * 8 / duration)
        if valid_bits is not None and valid_bits < wave.bits_per_sample:
            extra_note = (
                f"{valid_bits} valid bits in a {wave.bits_per_sample}-bit container (WAVE_FORMAT_EXTENSIBLE): each "
                f"sample is stored in {wave.bits_per_sample} bits, of which the header declares {valid_bits} as "
                "meaningful."
            )

    compression = classify_compression(codec)
    depth, depth_type, depth_note = _bit_depth({**s, "codec_name": codec, "sample_fmt": sample_fmt}, compression)
    if extra_note:
        depth_note = f"{depth_note} {extra_note}" if depth_note else extra_note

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
            )
        )

    bitrate, bitrate_source, bitrate_note = _bitrate(
        path, index, codec, declared_bitrate, duration, stream_duration_is_estimate, container, streams,
        measure=measure_bitrate and override is None and not (headers.data_extent and headers.data_extent.missing_bytes),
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


def _bitrate(
    path: Path,
    index: int,
    codec: str | None,
    declared: int | None,
    duration: float | None,
    duration_is_estimate: bool,
    container: ContainerInfo,
    streams: list[dict[str, Any]],
    *,
    measure: bool,
) -> tuple[int | None, str, str | None]:
    """Choose the bitrate to show for one audio stream: (value, source, note).

    A declared stream bitrate is only shown as *the* bitrate when it is exact by
    definition (PCM) or agrees with the file; otherwise the average is measured from
    packet sizes. The whole-file bitrate stands in only when this stream is the whole file.
    """
    overall = container.overall_bitrate_bps
    only_stream = len(streams) == 1
    fixed_rate = bool(codec) and (codec or "").startswith("pcm_")
    if declared and (fixed_rate or (overall and _close(declared, overall))):
        note = (
            "FFprobe's figure for a file that declares neither a length nor an average bitrate; like the "
            "duration, it is an estimate."
            if duration_is_estimate and not fixed_rate
            else None
        )
        return declared, "stream", note
    if declared is None and only_stream and overall:
        return overall, "container", "Whole-file bitrate (includes container and tag overhead); this is the file's only stream."

    measured = None
    if measure and not duration_is_estimate:
        measured = measure_stream_bitrate(path, index, duration)
    if measured is not None:
        if declared and _close(declared, measured, BITRATE_CONFIRM_TOLERANCE):
            return declared, "stream", None
        note = "Measured average: the total size of this stream's packets divided by its duration."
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
    "When FFprobe says so, the result is flagged (duration_is_estimate); run a deep decode check to measure "
    "the decoded length.",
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
            "check the last Ogg page. Where a declared stream bitrate does not match the file, the average is "
            "measured from packet sizes (demux only, no decoding)."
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
