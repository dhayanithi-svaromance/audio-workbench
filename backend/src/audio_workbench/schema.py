"""Versioned result schema shared by every analysis engine.

Rules (see docs/result-schema.md):
* Units are part of field names (``_hz``, ``_seconds``, ``_bytes``, ``_bps``, ``_dbfs``).
* Times refer to the original source timeline (``time_reference``).
* ``confidence`` is ``None`` when an engine does not provide one; it is never invented.
* Warnings (result is usable, read with care) and errors (result is missing or
  incomplete) are separate lists.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from . import __version__

SCHEMA_VERSION = "1.0"

TimeReference = Literal["original_source_seconds"]

T = TypeVar("T")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Issue(_Model):
    """A warning or error attached to a result."""

    code: str = Field(description="Stable machine-readable identifier, e.g. 'extension_mismatch'.")
    message: str = Field(description="Human-readable explanation.")
    severity: Literal["info", "warning", "error"] = "warning"


class Generator(_Model):
    name: str = "audio-workbench"
    version: str = __version__


class SourceRef(_Model):
    """Identifies the source file. Never contains an absolute local path."""

    file_id: str
    file_name: str = Field(description="Base name or path relative to a scan root; never absolute.")
    size_bytes: int
    sha256: str | None = None
    duration_seconds: float | None = None
    sample_rate_hz: int | None = None
    channels: int | None = None


class Analysis(_Model, Generic[T]):
    type: str = Field(description="Analysis type, e.g. 'technical_probe' or 'waveform_peaks'.")
    engine: str
    engine_version: str
    model_version: str | None = None
    method: str = Field(description="Plain-language description of how the result was obtained.")
    parameters: dict[str, Any] = Field(default_factory=dict)
    preprocessing: list[str] = Field(default_factory=list)
    time_reference: TimeReference = "original_source_seconds"
    confidence: float | None = Field(
        default=None, description="Overall confidence if the engine provides one; otherwise null."
    )
    results: T
    warnings: list[Issue] = Field(default_factory=list)
    errors: list[Issue] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ResultEnvelope(_Model, Generic[T]):
    schema_version: str = SCHEMA_VERSION
    generator: Generator = Field(default_factory=Generator)
    source: SourceRef
    analysis: Analysis[T]


# --------------------------------------------------------------------------- #
# Technical probe results
# --------------------------------------------------------------------------- #


class AudioStreamInfo(_Model):
    index: int
    codec_name: str | None
    codec_long_name: str | None = None
    codec_profile: str | None = None
    compression: Literal["lossless", "lossy", "unknown"]
    sample_rate_hz: int | None
    channels: int | None
    channel_layout: str | None = Field(description="FFmpeg channel layout name, or null if not declared.")
    decoder_sample_format: str | None = Field(
        description="Sample format FFmpeg's decoder outputs (e.g. s16, s32, fltp). Not the source recording precision."
    )
    stored_bit_depth: int | None = Field(
        description="Bit depth stored by a lossless/PCM codec. Null for lossy codecs, where it has no meaning."
    )
    stored_sample_type: Literal["integer", "float"] | None = None
    bit_depth_note: str | None = None
    bitrate_bps: int | None = None
    bitrate_source: Literal["stream", "container", "unavailable"] = "unavailable"
    duration_seconds: float | None = None
    start_time_seconds: float | None = None
    tags: dict[str, str] = Field(default_factory=dict)


class ArtworkInfo(_Model):
    stream_index: int
    codec_name: str | None
    width: int | None = None
    height: int | None = None


class ContainerInfo(_Model):
    format_name: str | None
    format_long_name: str | None = None
    probe_score: int | None = Field(
        default=None, description="FFprobe confidence (0-100) in the detected container; low values mean a guess."
    )
    duration_seconds: float | None = None
    start_time_seconds: float | None = None
    overall_bitrate_bps: int | None = None
    stream_count: int = 0


class ExtensionCheck(_Model):
    extension: str
    expected_extensions: list[str]
    status: Literal["match", "mismatch", "unknown"]


class TechnicalReport(_Model):
    file_name: str
    size_bytes: int
    container: ContainerInfo
    audio_streams: list[AudioStreamInfo]
    other_stream_types: list[str] = Field(default_factory=list)
    artwork: list[ArtworkInfo] = Field(default_factory=list)
    tags: dict[str, str] = Field(default_factory=dict)
    extension_check: ExtensionCheck


# --------------------------------------------------------------------------- #
# Decode / waveform results
# --------------------------------------------------------------------------- #


class ChannelPeaks(_Model):
    min: list[float]
    max: list[float]


class WaveformPeaks(_Model):
    sample_rate_hz: int
    channels: int
    samples_per_bucket: int = Field(description="Bucket i covers frames [i*N, (i+1)*N); the last bucket may be shorter.")
    bucket_count: int
    decoded_frames: int
    decoded_duration_seconds: float
    container_duration_seconds: float | None
    peaks: list[ChannelPeaks]
