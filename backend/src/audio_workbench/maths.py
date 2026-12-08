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


# Above 2**53 frames a float can no longer tell neighbouring frames apart (at 48 kHz that
# is about 5,900 years), so no frame index can be given for such a position.
MAX_EXACT_FRAMES = 2**53


def seconds_to_frame(seconds: float, sample_rate_hz: int) -> int:
    """Convert seconds to the index of the frame that *contains* that instant.

    Returns the frame ``n`` with ``frames_to_seconds(n) <= seconds < frames_to_seconds(n + 1)``,
    so ``seconds_to_frame(frames_to_seconds(n, sr), sr) == n`` for every frame index
    ``n`` below 2**52 (from 2**52 to 2**53 a position is still answered, but the seconds value
    may no longer name a single frame). The first guess ``floor(seconds * sr)`` can be one frame off because of
    floating-point rounding (from about 8.5 minutes at 44.1 kHz), so it is corrected
    against the exact definition instead of being nudged by a fixed epsilon.

    Raises ``ValueError`` for a position at or beyond ``MAX_EXACT_FRAMES`` frames, where
    frames are no longer distinguishable; the function always returns at once.
    """
    _require_positive(sample_rate_hz, "sample_rate_hz")
    if not (seconds >= 0) or math.isinf(seconds):
        raise ValueError("seconds must be a finite number >= 0")
    product = seconds * sample_rate_hz
    if product >= MAX_EXACT_FRAMES:
        raise ValueError(f"position is beyond the range in which frames can be told apart ({MAX_EXACT_FRAMES} frames)")
    frame = int(math.floor(product))
    # Below the limit the first guess is at most one frame off; the bound keeps the
    # correction from ever running away.
    for _ in range(4):
        if (frame + 1) / sample_rate_hz <= seconds:
            frame += 1
        elif frame > 0 and frame / sample_rate_hz > seconds:
            frame -= 1
        else:
            break
    return frame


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
