"""Technical inspection with FFprobe.

The codec and container are always taken from FFprobe's content detection,
never from the file extension; the extension is only *compared* against it.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .hashing import sha256_file
from .media import MediaToolError, find_tool, media_url, scrub_paths, tool_version
from .schema import (
    Analysis,
    ArtworkInfo,
    AudioStreamInfo,
    ContainerInfo,
    ExtensionCheck,
    Issue,
    ResultEnvelope,
    SourceRef,
    TechnicalReport,
)

FFPROBE_TIMEOUT_SECONDS = 60
MAX_TAG_VALUE_CHARS = 2000
LOW_PROBE_SCORE = 25

LOSSLESS_CODECS = {
    "flac", "alac", "wavpack", "ape", "tta", "mlp", "truehd", "shorten", "tak", "s302m",
}
LOSSY_CODECS = {
    "mp3", "mp2", "mp1", "mp3float", "aac", "aac_latm", "vorbis", "opus", "ac3", "eac3",
    "wmav1", "wmav2", "wmapro", "wmavoice", "amr_nb", "amr_wb", "speex", "gsm", "gsm_ms",
    "cook", "ra_144", "ra_288", "atrac3", "atrac3p", "qdm2", "nellymoser", "g723_1", "g729",
}
# Note: DTS is deliberately absent; DTS-HD MA is lossless while core DTS is lossy,
# and the profile alone is not always reliable, so it is reported as "unknown".

# Expected file extensions keyed by FFprobe's format_name.
FORMAT_EXTENSIONS: dict[str, set[str]] = {
    "wav": {".wav", ".wave", ".bwf", ".rf64"},
    "w64": {".w64"},
    "aiff": {".aif", ".aiff", ".aifc"},
    "flac": {".flac"},
    "mp3": {".mp3"},
    "ogg": {".ogg", ".oga", ".opus", ".spx"},
    "mov,mp4,m4a,3gp,3g2,mj2": {".m4a", ".m4b", ".mp4", ".mov", ".3gp", ".3g2", ".m4v", ".aac"},
    "aac": {".aac", ".adts"},
    "matroska,webm": {".mka", ".mkv", ".webm"},
    "caf": {".caf"},
    "wv": {".wv"},
    "ape": {".ape"},
    "asf": {".wma", ".wmv", ".asf"},
    "ac3": {".ac3"},
    "eac3": {".eac3", ".ec3"},
    "amr": {".amr"},
    "au": {".au", ".snd"},
    "dts": {".dts"},
    "tta": {".tta"},
}

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ProbeError(RuntimeError):
    """FFprobe could not read the file as media."""


# --------------------------------------------------------------------------- #
# Low-level
# --------------------------------------------------------------------------- #


def run_ffprobe(path: Path, *, label: str | None = None) -> dict[str, Any]:
    cmd = [
        find_tool("ffprobe"),
        "-v", "error",
        "-hide_banner",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        media_url(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=FFPROBE_TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ProbeError(f"FFprobe timed out after {FFPROBE_TIMEOUT_SECONDS} s") from exc
    except OSError as exc:  # pragma: no cover - environment failure
        raise MediaToolError(f"Could not run ffprobe: {exc}") from exc
    stderr = proc.stderr.decode("utf-8", "replace").strip()
    if proc.returncode != 0:
        raise ProbeError(scrub_paths(stderr, path, label) or f"FFprobe exited with code {proc.returncode}")
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError as exc:
        raise ProbeError("FFprobe returned invalid JSON") from exc
    if not data.get("format"):
        raise ProbeError(scrub_paths(stderr, path, label) or "FFprobe did not recognise a media container")
    return data


# --------------------------------------------------------------------------- #
# Parsing helpers
# --------------------------------------------------------------------------- #


def _int(value: Any) -> int | None:
    try:
        result = int(value)
    except (TypeError, ValueError):
        return None
    return result


def _float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result != result or result in (float("inf"), float("-inf")):  # NaN / inf
        return None
    return result


def sanitize_text(value: Any) -> str:
    """Make untrusted metadata safe to store and display (no control characters, bounded length)."""
    text = _CONTROL_CHARS.sub("", str(value))
    if len(text) > MAX_TAG_VALUE_CHARS:
        text = text[:MAX_TAG_VALUE_CHARS] + "…"
    return text


def _tags(raw: dict[str, Any] | None) -> dict[str, str]:
    if not raw:
        return {}
    return {sanitize_text(k).lower(): sanitize_text(v) for k, v in raw.items()}



def classify_compression(codec_name: str | None) -> str:
    if not codec_name:
        return "unknown"
    if codec_name.startswith("pcm_") or codec_name in LOSSLESS_CODECS:
        return "lossless"
    if codec_name in LOSSY_CODECS or codec_name.startswith("adpcm_"):
        return "lossy"
    return "unknown"


_PCM_RE = re.compile(r"^pcm_([suf])(\d+)")


def _bit_depth(stream: dict[str, Any], compression: str) -> tuple[int | None, str | None, str | None]:
    """Return (stored_bit_depth, stored_sample_type, note)."""
    codec = stream.get("codec_name") or ""
    sample_fmt = stream.get("sample_fmt")
    if compression == "lossy":
        return (
            None,
            None,
            f"Lossy codec: there is no stored PCM bit depth. The decoder outputs '{sample_fmt}', "
            "which says nothing about the original recording precision.",
        )
    m = _PCM_RE.match(codec)
    if m:
        kind = "float" if m.group(1) == "f" else "integer"
        return int(m.group(2)), kind, None
    raw = _int(stream.get("bits_per_raw_sample")) or _int(stream.get("bits_per_sample")) or None
    if raw:
        return raw, "integer", None
    if compression == "lossless":
        return None, None, "Lossless codec, but the container/codec did not declare a bit depth."
    return None, None, "Bit depth not declared for this codec."


def _expected_extensions(format_name: str | None) -> set[str] | None:
    if not format_name:
        return None
    if format_name in FORMAT_EXTENSIONS:
        return FORMAT_EXTENSIONS[format_name]
    return None


def check_extension(path: Path, format_name: str | None) -> ExtensionCheck:
    ext = Path(path).suffix.lower()
    expected = _expected_extensions(format_name)
    if expected is None:
        return ExtensionCheck(extension=ext, expected_extensions=[], status="unknown")
    return ExtensionCheck(
        extension=ext,
        expected_extensions=sorted(expected),
        status="match" if ext in expected else "mismatch",
    )


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


def build_technical_report(path: Path, data: dict[str, Any], *, display_name: str | None = None) -> tuple[TechnicalReport, list[Issue]]:
    """Convert raw FFprobe JSON into a :class:`TechnicalReport` plus warnings."""
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    issues: list[Issue] = []

    container = ContainerInfo(
        format_name=fmt.get("format_name"),
        format_long_name=fmt.get("format_long_name"),
        probe_score=_int(fmt.get("probe_score")),
        duration_seconds=_float(fmt.get("duration")),
        start_time_seconds=_float(fmt.get("start_time")),
        overall_bitrate_bps=_int(fmt.get("bit_rate")),
        stream_count=len(streams),
    )

    audio: list[AudioStreamInfo] = []
    artwork: list[ArtworkInfo] = []
    other: list[str] = []
    for s in streams:
        ctype = s.get("codec_type")
        if ctype == "audio":
            compression = classify_compression(s.get("codec_name"))
            depth, depth_type, depth_note = _bit_depth(s, compression)
            stream_br = _int(s.get("bit_rate"))
            if stream_br:
                br, br_src = stream_br, "stream"
            elif len([x for x in streams if x.get("codec_type") == "audio"]) == 1 and container.overall_bitrate_bps:
                br, br_src = container.overall_bitrate_bps, "container"
            else:
                br, br_src = None, "unavailable"
            audio.append(
                AudioStreamInfo(
                    index=_int(s.get("index")) or 0,
                    codec_name=s.get("codec_name"),
                    codec_long_name=s.get("codec_long_name"),
                    codec_profile=s.get("profile"),
                    compression=compression,  # type: ignore[arg-type]
                    sample_rate_hz=_int(s.get("sample_rate")),
                    channels=_int(s.get("channels")),
                    channel_layout=s.get("channel_layout") or None,
                    decoder_sample_format=s.get("sample_fmt"),
                    stored_bit_depth=depth,
                    stored_sample_type=depth_type,  # type: ignore[arg-type]
                    bit_depth_note=depth_note,
                    bitrate_bps=br,
                    bitrate_source=br_src,  # type: ignore[arg-type]
                    duration_seconds=_float(s.get("duration")),
                    start_time_seconds=_float(s.get("start_time")),
                    tags=_tags(s.get("tags")),
                )
            )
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

    name = display_name or Path(path).name
    report = TechnicalReport(
        file_name=sanitize_text(name),
        size_bytes=Path(path).stat().st_size,
        container=container,
        audio_streams=audio,
        other_stream_types=other,
        artwork=artwork,
        tags=_tags(fmt.get("tags")),
        extension_check=check_extension(Path(name), container.format_name),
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
    if container.duration_seconds is None:
        issues.append(
            Issue(code="duration_unavailable", message="The container does not report a duration (possibly truncated or a raw stream).")
        )
    if other:
        issues.append(
            Issue(
                code="non_audio_streams",
                message=f"Non-audio streams present: {', '.join(other)}. Only audio is inspected.",
                severity="info",
            )
        )
    return report, issues


def probe_file(path: Path, *, compute_hash: bool = True, display_name: str | None = None) -> ResultEnvelope[TechnicalReport]:
    """Probe one file and return a technical-report envelope. Read-only."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path.name)
    data = run_ffprobe(path, label=display_name)
    report, issues = build_technical_report(path, data, display_name=display_name)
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
        method="FFprobe content detection (-show_format -show_streams, JSON output); extension compared, never trusted.",
        parameters={"sha256": compute_hash},
        results=report,
        warnings=[i for i in issues if i.severity != "error"],
        errors=[i for i in issues if i.severity == "error"],
        limitations=[
            "Bitrate mode (constant/variable) is not reported by FFprobe and is not inferred.",
            "Container duration can be an estimate for some formats (e.g. MP3 without a Xing/VBRI header). "
            "Run a deep decode check to compare against decoded length.",
            "Header inspection alone cannot detect every corruption; the deep decode check reports decoder errors.",
        ],
    )
    return ResultEnvelope[TechnicalReport](source=source, analysis=analysis)


def _fallback_id(path: Path) -> str:
    st = Path(path).stat()
    return hashlib.sha256(f"{Path(path).name}:{st.st_size}:{st.st_mtime_ns}".encode()).hexdigest()[:16]
