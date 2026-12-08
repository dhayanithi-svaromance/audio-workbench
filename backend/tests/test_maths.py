import math

import pytest

from audio_workbench.maths import (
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


@pytest.mark.parametrize("sr", [8000, 22050, 44100, 48000, 96000, 192000])
def test_frame_second_round_trip(sr):
    for n in [0, 1, 2, 255, 256, 1023, sr - 1, sr, sr + 1, 10 * sr + 7, 3600 * sr + 12345]:
        assert seconds_to_frame(frames_to_seconds(n, sr), sr) == n


def test_seconds_to_frame_floors():
    assert seconds_to_frame(0.99999 / 44100, 44100) == 0
    assert seconds_to_frame(1.0, 44100) == 44100


def test_time_conversion_rejects_negative():
    with pytest.raises(ValueError):
        frames_to_seconds(-1, 44100)
    with pytest.raises(ValueError):
        seconds_to_frame(-0.1, 44100)


def test_dbfs():
    assert amplitude_to_dbfs(1.0) == 0.0
    assert amplitude_to_dbfs(0.5) == pytest.approx(-6.0206, abs=1e-4)
    assert amplitude_to_dbfs(-0.5) == pytest.approx(-6.0206, abs=1e-4)
    assert amplitude_to_dbfs(0.0) == float("-inf")
