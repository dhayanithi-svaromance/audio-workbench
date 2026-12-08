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

SCHEMA_VERSION = "1.1"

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
    sample_rate_hz: int | None = Field(description="Null when FFprobe could not determine it (never 0).")
    channels: int | None = Field(description="Null when FFprobe could not determine it (never 0).")
    channel_layout: str | None = Field(description="FFmpeg channel layout name, or null if not declared.")
    decoder_sample_format: str | None = Field(
        description="Sample format FFmpeg's decoder outputs (e.g. s16, s32, fltp). Not the source recording precision."
    )
    stored_bit_depth: int | None = Field(
        description=(
            "Bits stored per sample by a lossless/PCM codec (the container size of one sample). "
            "Null for lossy codecs, where it has no meaning, and for codecs whose compression is unknown."
        )
    )
    stored_sample_type: Literal["integer", "float"] | None = None
    bit_depth_note: str | None = None
    bitrate_bps: int | None = None
    bitrate_source: Literal["stream", "container", "measured", "unavailable"] = Field(
        default="unavailable",
        description=(
            "'stream': declared by the stream header and consistent with the file (exact for PCM and DSD, "
            "otherwise within 2 % of the whole-file bitrate or 5 % of the measured bitrate, or uncheckable; "
            "see bitrate_note). "
            "'container': FFprobe's whole-file bitrate (file size over container duration) of a file whose only "
            "stream is this one; it includes header overhead. 'measured': total size of this stream's packets "
            "divided by the time those packets cover, never by a declared duration."
        ),
    )
    duration_seconds: float | None = None
    start_time_seconds: float | None = None
    tags: dict[str, str] = Field(default_factory=dict)
    # ---- Added after schema 1.0 was first published; all optional (additive). ----
    valid_bits_per_sample: int | None = Field(
        default=None,
        description=(
            "WAVE_FORMAT_EXTENSIBLE only: bits of each stored sample that the header declares as meaningful "
            "(e.g. 20 in a 24-bit container). Null when the file does not declare it."
        ),
    )
    decoder_override: str | None = Field(
        default=None,
        description=(
            "Set when FFprobe chose a decoder that contradicts the file's own header. The value is the FFmpeg "
            "decoder that must be forced when decoding (passed as '-c:a <value>' before the input)."
        ),
    )
    nominal_bitrate_bps: int | None = Field(
        default=None,
        description=(
            "Bitrate declared by the stream header as FFprobe reports it. A declared or nominal value "
            "(for Vorbis the encoder's target), not a measurement; compare with bitrate_bps."
        ),
    )
    bitrate_note: str | None = Field(default=None, description="Plain-language note on how bitrate_bps was obtained.")
    duration_source: Literal["stream", "stream_tag", "header"] | None = Field(
        default=None,
        description=(
            "Where duration_seconds comes from: the stream's own duration field, a stream tag "
            "(Matroska/WebM DURATION), or Audio Workbench's reading of the container header."
        ),
    )
    duration_is_estimate: bool = Field(
        default=False,
        description=(
            "True when FFprobe derived this duration from the bitrate and the value could not be confirmed. "
            "False for constant-rate audio (PCM, DSD) whose packets cover exactly that time."
        ),
    )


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
    duration_is_estimate: bool = Field(
        default=False,
        description=(
            "True when FFprobe derived the duration from the bitrate and the file size instead of a stored "
            "length (e.g. raw ADTS AAC, MP3 without a Xing/VBRI header) and it could not be confirmed. Treat "
            "duration_seconds as approximate. False where the value is exact: PCM in WAVE/Wave64 counted from "
            "the header, or constant-rate audio whose packets cover exactly that time."
        ),
    )


class ExtensionCheck(_Model):
    extension: str
    expected_extensions: list[str]
    status: Literal["match", "mismatch", "unknown"]


class DataSizeCheck(_Model):
    """Audio data size declared by the container header compared with the bytes present."""

    container: Literal["wav", "rf64", "w64", "aiff"]
    declared_bytes: int | None = Field(
        description="Audio data size the header declares; null when the header leaves it open (streamed file)."
    )
    present_bytes: int = Field(description="Bytes present in the file from the start of the audio data.")
    missing_bytes: int = Field(description="Declared bytes that are not in the file; 0 when complete.")
    missing_frames: int | None = Field(
        default=None, description="Missing sample frames; only for uncompressed PCM, where it is exact."
    )
    missing_seconds: float | None = Field(
        default=None, description="Missing duration; only for uncompressed PCM, where it is exact."
    )


class TechnicalReport(_Model):
    file_name: str
    size_bytes: int
    container: ContainerInfo
    audio_streams: list[AudioStreamInfo]
    other_stream_types: list[str] = Field(default_factory=list)
    artwork: list[ArtworkInfo] = Field(default_factory=list)
    tags: dict[str, str] = Field(default_factory=dict)
    extension_check: ExtensionCheck
    data_size_check: DataSizeCheck | None = Field(
        default=None,
        description="Present for RIFF/WAVE, RF64/BW64, Wave64 and AIFF files whose header could be read.",
    )


# --------------------------------------------------------------------------- #
# Decode / waveform results
# --------------------------------------------------------------------------- #


class ChannelPeaks(_Model):
    min: list[float]
    max: list[float]


class WaveformPeaks(_Model):
    sample_rate_hz: int = Field(description="Sample rate the decoder produced; the timeline uses this rate.")
    channels: int = Field(description="Channel count the decoder produced, in the decoder's channel order.")
    first_frame: int = Field(default=0, description="Frame index where bucket 0 starts.")
    samples_per_bucket: int = Field(
        description="Bucket i covers frames [first_frame + i*N, first_frame + (i+1)*N), limited to the decoded length."
    )
    bucket_count: int
    decoded_frames: int
    decoded_duration_seconds: float
    container_duration_seconds: float | None
    reference_duration_seconds: float | None = Field(
        default=None, description="Declared duration the decoded length was compared with, if the file gives one."
    )
    reference_duration_source: Literal["stream", "container"] | None = None
    sample_peak: list[float] = Field(
        default_factory=list,
        description="Largest absolute sample value per channel over the whole stream (1.0 = full scale). Not a true peak.",
    )
    non_finite_samples: list[int] = Field(
        default_factory=list, description="NaN/Inf samples per channel that were replaced by 0.0."
    )
    peaks: list[ChannelPeaks]


# --------------------------------------------------------------------------- #
# Spectrogram
# --------------------------------------------------------------------------- #


class SpectrogramInfo(_Model):
    """Describes a computed spectrogram. Pixel data is fetched as tiles (see docs/result-schema.md)."""

    sample_rate_hz: int
    channels: int = Field(description="Channels in the decoded stream.")
    channel: str = Field(description="'max' (loudest channel per cell) or a zero-based channel index as text.")
    channels_used: list[int]
    n_fft: int = Field(description="Transform size in samples (window length).")
    hop: int = Field(description="Samples between frames. Column k stands for samples [k*hop, (k+1)*hop).")
    window: str
    frames: int = Field(description="Number of frames (columns at full resolution) = ceil(decoded_frames / hop).")
    bins: int = Field(description="Frequency bins per frame = n_fft/2 + 1; bin b is centred on b*bin_spacing_hz.")
    decoded_frames: int
    bin_spacing_hz: float
    enbw_hz: float = Field(description="Equivalent noise bandwidth of the window.")
    window_seconds: float
    hop_seconds: float
    frames_per_column_levels: list[int] = Field(description="Stored zoom levels, as frames per column.")
    code_zero_dbfs: int = Field(description="Level code that means 0 dBFS.")
    db_per_code: float = Field(description="dBFS = (code - code_zero_dbfs) * db_per_code, for codes 1 to 254.")
    floor_dbfs: float = Field(description="Level of code 1. Code 0 means 'below this', including digital silence.")
    ceiling_dbfs: float = Field(
        description="Nominal level of code 255 (its centre). Code 255 also stands for anything louder, so it "
        "covers every level from half a step below this value upward."
    )
    partial_frames_start: int = Field(description="Leading frames whose window starts before the file.")
    partial_frames_end: int = Field(description="Trailing frames whose window runs past the end of the file.")
    max_tile_columns: int
    max_tile_rows: int
