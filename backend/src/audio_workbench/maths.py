"""Small, exact signal-maths helpers shared by all analysis modules.

Timebase convention (see docs/adr/0003-timebase.md): the canonical position of
an event is a sample (frame) index into the stream as decoded by FFmpeg at its
native sample rate. Seconds are always derived as ``frame / sample_rate``.
"""

from __future__ import annotations

import math


def frequency_ratio(f1_hz: float, f2_hz: float) -> float:
    """Return ``f2 / f1`` for two positive frequencies."""
    _require_positive(f1_hz, "f1_hz")
    _require_positive(f2_hz, "f2_hz")
    return f2_hz / f1_hz


def interval_cents(f1_hz: float, f2_hz: float) -> float:
    """Return the interval from ``f1`` to ``f2`` in cents: ``1200 * log2(f2 / f1)``."""
    return 1200.0 * math.log2(frequency_ratio(f1_hz, f2_hz))


def frames_to_seconds(frame: int, sample_rate_hz: int) -> float:
    """Convert a frame (sample) index to seconds on the source timeline."""
    _require_positive(sample_rate_hz, "sample_rate_hz")
    if frame < 0:
        raise ValueError("frame must be >= 0")
    return frame / sample_rate_hz


def seconds_to_frame(seconds: float, sample_rate_hz: int) -> int:
    """Convert seconds to the index of the frame that *contains* that instant.

    Uses floor so that ``seconds_to_frame(frames_to_seconds(n, sr), sr) == n``
    for every integer ``n`` (a small epsilon absorbs float rounding).
    """
    _require_positive(sample_rate_hz, "sample_rate_hz")
    if seconds < 0:
        raise ValueError("seconds must be >= 0")
    return int(math.floor(seconds * sample_rate_hz + 1e-9))


def amplitude_to_dbfs(amplitude: float) -> float:
    """Convert a linear full-scale amplitude (1.0 == 0 dBFS) to dBFS.

    Returns ``-inf`` for silence rather than inventing a floor value.
    """
    amplitude = abs(amplitude)
    if amplitude == 0.0:
        return float("-inf")
    return 20.0 * math.log10(amplitude)


def _require_positive(value: float, name: str) -> None:
    if not (value > 0) or math.isinf(value) or math.isnan(value):
        raise ValueError(f"{name} must be a positive finite number, got {value!r}")
