import math
import random
import sys

import pytest

from audio_workbench.maths import (
    MAX_EXACT_FRAMES,
    amplitude_to_dbfs,
    frames_to_seconds,
    frequency_ratio,
    interval_cents,
    seconds_to_frame,
)


@pytest.mark.parametrize(
    ("f1", "f2", "cents"),
    [
        (440.0, 880.0, 1200.0),  # octave
        (440.0, 220.0, -1200.0),  # octave down
        (440.0, 440.0, 0.0),  # unison
        (440.0, 440.0 * 2 ** (1 / 12), 100.0),  # equal-tempered semitone
        (200.0, 300.0, 1200 * math.log2(1.5)),  # just fifth = 701.955 c
        (240.0, 300.0, 1200 * math.log2(1.25)),  # just major third = 386.314 c
    ],
)
def test_interval_cents_known_values(f1, f2, cents):
    assert interval_cents(f1, f2) == pytest.approx(cents, abs=1e-9)


def test_just_fifth_is_701_955_cents():
    assert interval_cents(100.0, 150.0) == pytest.approx(701.955, abs=5e-4)


def test_frequency_ratio():
    assert frequency_ratio(200.0, 300.0) == pytest.approx(1.5)


@pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf")])
def test_ratio_rejects_non_positive(bad):
    with pytest.raises(ValueError):
        frequency_ratio(bad, 440.0)
    with pytest.raises(ValueError):
        interval_cents(440.0, bad)


COMMON_RATES = [8000, 11025, 16000, 22050, 32000, 44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000]


@pytest.mark.parametrize("sr", COMMON_RATES)
def test_frame_second_round_trip(sr):
    for n in [0, 1, 2, 255, 256, 1023, sr - 1, sr, sr + 1, 10 * sr + 7, 3600 * sr + 12345]:
        assert seconds_to_frame(frames_to_seconds(n, sr), sr) == n


@pytest.mark.parametrize(
    ("sr", "n"),
    [
        # First frames at which the old "floor(seconds * sr + 1e-9)" returned n - 1.
        (44100, 22579228),
        (48000, 24576014),
        (96000, 24576014),
        (192000, 24576014),
        (8000, 32768001),
    ],
)
def test_round_trip_at_frames_that_used_to_fail(sr, n):
    assert seconds_to_frame(frames_to_seconds(n, sr), sr) == n


@pytest.mark.parametrize("sr", COMMON_RATES)
def test_frame_second_round_trip_property(sr):
    """Random frame counts up to 2**40 (over 260 days at 48 kHz), plus every power of two."""
    rng = random.Random(sr)
    frames = [rng.randrange(2**bits) for bits in range(1, 41) for _ in range(500)]
    frames += [2**bits + d for bits in range(41) for d in (-1, 0, 1) if 2**bits + d >= 0]
    for n in frames:
        assert seconds_to_frame(frames_to_seconds(n, sr), sr) == n


@pytest.mark.parametrize("sr", [44100, 48000, 96000])
def test_round_trip_holds_for_a_long_contiguous_run(sr):
    start = 2**25  # just past where float rounding of n / sr * sr first drops a frame
    for n in range(start, start + 200_000):
        assert seconds_to_frame(n / sr, sr) == n


@pytest.mark.parametrize("sr", COMMON_RATES)
def test_seconds_to_frame_returns_the_containing_frame(sr):
    rng = random.Random(sr + 1)
    for _ in range(5000):
        seconds = rng.uniform(0, 2**40 / sr)
        n = seconds_to_frame(seconds, sr)
        assert n / sr <= seconds < (n + 1) / sr


def test_seconds_to_frame_floors():
    assert seconds_to_frame(0.99999 / 44100, 44100) == 0
    assert seconds_to_frame(1.0, 44100) == 44100
    # An instant just before a frame boundary belongs to the earlier frame: no epsilon rounds it up.
    assert seconds_to_frame(math.nextafter(1.0, 0.0), 44100) == 44099


@pytest.mark.parametrize("seconds", [1e16, 1e18, 1e300, sys.float_info.max, 2**53 / 48000])
def test_seconds_to_frame_never_hangs_on_a_huge_position(seconds):
    # The correction used to step one frame at a time and never finished for these.
    # Beyond 2**53 frames a float cannot tell frames apart, so there is no index to return.
    with pytest.raises(ValueError, match="beyond the range"):
        seconds_to_frame(seconds, 48000)


def test_seconds_to_frame_is_exact_right_up_to_the_limit():
    assert MAX_EXACT_FRAMES == 2**53
    for sr in (1, 8000, 44100, 48000, 192000):
        rng = random.Random(sr + 2)
        frames = [2**52 - 1, 2**52 - 2] + [rng.randrange(2**40, 2**52) for _ in range(2000)]
        for n in frames:
            assert seconds_to_frame(frames_to_seconds(n, sr), sr) == n
        last = math.nextafter(MAX_EXACT_FRAMES / sr, 0.0)  # the largest position that is still answered
        n = seconds_to_frame(last, sr)
        assert n / sr <= last < (n + 2) / sr


def test_time_conversion_rejects_negative():
    with pytest.raises(ValueError):
        frames_to_seconds(-1, 44100)
    with pytest.raises(ValueError):
        seconds_to_frame(-0.1, 44100)
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValueError):
            seconds_to_frame(bad, 44100)


def test_dbfs():
    assert amplitude_to_dbfs(1.0) == 0.0
    assert amplitude_to_dbfs(0.5) == pytest.approx(-6.0206, abs=1e-4)
    assert amplitude_to_dbfs(-0.5) == pytest.approx(-6.0206, abs=1e-4)
    assert amplitude_to_dbfs(0.0) == float("-inf")
