"""Test fixtures generated with FFmpeg at test time (no audio is committed).

Every fixture is synthetic: sine tones, silence, and deliberately damaged or
mislabelled copies. See TEST_PLAN.md for what is and is not covered.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

FFMPEG = shutil.which("ffmpeg")

pytestmark = pytest.mark.skipif(FFMPEG is None, reason="FFmpeg is required for media tests")


def ffmpeg(*args: str) -> None:
    assert FFMPEG, "FFmpeg not installed"
    subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", *args], check=True)


def sine(out: Path, *, freq: float = 440.0, amp: float = 0.5, seconds: float = 2.0, sr: int = 44100,
         channels: int = 1, codec: str = "pcm_s16le", extra: tuple[str, ...] = ()) -> Path:
    expr = f"{amp}*sin(2*PI*{freq}*t)"
    ffmpeg(
        "-f", "lavfi", "-i", f"aevalsrc={'|'.join([expr] * channels)}:s={sr}:d={seconds}",
        "-c:a", codec, *extra, str(out),
    )
    return out


@pytest.fixture(scope="session")
def media(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    if FFMPEG is None:
        pytest.skip("FFmpeg is required")
    d = tmp_path_factory.mktemp("media")
    files: dict[str, Path] = {}
    files["mono_s16"] = sine(d / "mono_s16_44k.wav")
    files["stereo_s24"] = sine(d / "stereo_s24_48k.wav", sr=48000, channels=2, codec="pcm_s24le")
    files["float32"] = sine(d / "float32_48k.wav", sr=48000, codec="pcm_f32le")
    files["flac"] = sine(d / "tone.flac", channels=2, codec="flac", extra=("-sample_fmt", "s32"))
    files["mp3"] = sine(d / "tone.mp3", channels=2, codec="libmp3lame", extra=("-b:a", "192k"))
    files["silence"] = d / "silence.wav"
    ffmpeg("-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "1", "-c:a", "pcm_s16le", str(files["silence"]))

    files["mp3_named_wav"] = d / "really_mp3.wav"
    shutil.copy(files["mp3"], files["mp3_named_wav"])

    # A 10 s FLAC cut to 40% of its bytes: STREAMINFO still declares 10 s.
    long_flac = sine(d / "long.flac", seconds=10.0, codec="flac")
    data = long_flac.read_bytes()
    files["truncated_flac"] = d / "truncated.flac"
    files["truncated_flac"].write_bytes(data[: int(len(data) * 0.4)])
    long_flac.unlink()

    files["garbage"] = d / "garbage.wav"
    files["garbage"].write_bytes(bytes(range(256)) * 40)
    files["empty"] = d / "empty.wav"
    files["empty"].write_bytes(b"")
    return files
