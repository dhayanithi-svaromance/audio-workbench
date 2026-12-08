"""The shared safe-input rules: FFmpeg and FFprobe may open the named file and nothing else.

Each attack below is a real file built in a temporary folder. For every one the test
first shows that plain ``ffprobe file:<path>`` really does follow it on this FFmpeg
build (otherwise that part is skipped), then that the safe-input fragment stops it for
both ``ffprobe`` and an ``ffmpeg`` decode, and that ``probe_file`` reports a refusal.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from audio_workbench.media import (
    ALLOWED_DEMUXERS,
    REFUSED_DEMUXERS,
    REFUSED_FORMAT_MESSAGE,
    display_text,
    has_undecodable_bytes,
    is_refused_format,
    media_url,
    safe_input_args,
    scrub_paths,
)
from audio_workbench.probe import ProbeError, probe_file

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
pytestmark = pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="FFmpeg is required for media tests")

SECRET_SECONDS = 2.0


def unsafe_probe(path: Path) -> subprocess.CompletedProcess[str]:
    """What the code did before the fix: a bare file: URL with no restrictions."""
    return subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries", "format=format_name,duration:stream=codec_name", "-of",
         "default=nw=1", media_url(path)],
        capture_output=True, text=True, timeout=60,
    )


def safe_probe(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries", "format=format_name,duration:stream=codec_name", "-of",
         "default=nw=1", *safe_input_args(path)],
        capture_output=True, text=True, timeout=60,
    )


def safe_decode(path: Path) -> subprocess.CompletedProcess[bytes]:
    """The decode command shape used elsewhere, built on the shared fragment."""
    return subprocess.run(
        [FFMPEG, "-nostdin", "-hide_banner", "-v", "error", *safe_input_args(path), "-vn", "-f", "f32le", "pipe:1"],
        capture_output=True, timeout=60,
    )


@pytest.fixture
def lair(tmp_path, media):
    """A folder with one private file that no attack file may cause to be read."""
    (tmp_path / "private").mkdir()
    secret = tmp_path / "private" / "secret.wav"
    shutil.copy(media["mono_s16"], secret)  # 2.0 s, 44.1 kHz mono
    shutil.copy(media["mono_s16"], tmp_path / "good.wav")
    return tmp_path


def assert_refused(path: Path) -> None:
    probed = safe_probe(path)
    assert probed.returncode != 0
    assert "codec_name" not in probed.stdout and "duration" not in probed.stdout
    assert is_refused_format(probed.stderr)
    decoded = safe_decode(path)
    assert decoded.returncode != 0
    assert decoded.stdout == b""  # not one sample of anything was produced
    assert is_refused_format(decoded.stderr.decode("utf-8", "replace"))
    with pytest.raises(ProbeError) as exc:
        probe_file(path)
    assert str(exc.value) == REFUSED_FORMAT_MESSAGE
    assert str(path.parent) not in str(exc.value)


def test_hls_playlist_pointing_at_another_local_file_is_refused(lair):
    playlist = lair / "notes.m3u8"
    playlist.write_text(
        "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:3\n#EXT-X-MEDIA-SEQUENCE:0\n"
        f"#EXTINF:{SECRET_SECONDS},\n{lair / 'private' / 'secret.wav'}\n#EXT-X-ENDLIST\n"
    )
    before = unsafe_probe(playlist)
    if "format_name=hls" in before.stdout:  # the attack is real on this build
        assert "codec_name=pcm_s16le" in before.stdout
    assert_refused(playlist)


@pytest.mark.parametrize("name", ["concat.wav", "list.ffconcat", "innocent.mp3"])
def test_concat_script_is_refused_whatever_it_is_called(lair, name):
    script = lair / name
    script.write_text("ffconcat version 1.0\nfile private/secret.wav\nfile good.wav\n")
    before = unsafe_probe(script)
    if before.returncode == 0:
        assert "format_name=concat" in before.stdout and "codec_name=pcm_s16le" in before.stdout
    assert_refused(script)


def test_self_referencing_concat_script_is_refused_without_crashing(lair):
    script = lair / "selfref.wav"
    script.write_text("ffconcat version 1.0\nfile selfref.wav\n")
    assert_refused(script)  # unrestricted FFprobe recurses until it crashes on this file


def test_image_sequence_pattern_is_refused(lair):
    for i in range(3):
        subprocess.run(
            [FFMPEG, "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=16x16:d=1", "-frames:v", "1",
             str(lair / f"frame{i:03d}.png")],
            check=True,
        )
    pattern = lair / "frame%03d.png"  # a real file whose *name* is an image2 pattern
    shutil.copy(lair / "frame000.png", pattern)
    before = unsafe_probe(pattern)
    if before.returncode == 0:
        assert "format_name=image2" in before.stdout  # it opened frame000.png, frame001.png, ...
    probed = safe_probe(pattern)
    assert probed.returncode != 0 and is_refused_format(probed.stderr)
    with pytest.raises(ProbeError) as exc:
        probe_file(pattern)
    assert str(exc.value) == REFUSED_FORMAT_MESSAGE
    # An ordinary single image is still opened (and reported as having no audio).
    env = probe_file(lair / "frame000.png")
    assert [e.code for e in env.analysis.errors] == ["no_audio_stream"]


def test_script_that_synthesises_audio_is_refused_even_when_named_wav(lair):
    script = lair / "tone.wav"
    script.write_text("-SE\n\na: 200+10/20\noff: -\n\nNOW a\n+00:00:05 off\n")  # SBaGen binaural-beat script
    before = unsafe_probe(script)
    if before.returncode == 0:
        assert "format_name=sbg" in before.stdout  # plain FFprobe presents this text file as audio
        assert_refused(script)
    else:  # this build does not recognise the script; it must still not be reported as audio
        with pytest.raises(ProbeError):
            probe_file(script)


def test_text_rendered_as_video_is_refused(lair):
    note = lair / "readme.nfo"
    note.write_text("plain text \x1b[31mwith colour\n")
    before = unsafe_probe(note)
    if "format_name=tty" not in before.stdout:
        pytest.skip("this FFmpeg build has no tty demuxer")
    assert_refused(note)


@pytest.mark.parametrize(
    "name",
    [
        "subfile,,start,0,end,1000,,:good.wav",
        "data:audio%2Fwav;base64,AAAA.wav",
        "tee:good.wav",
        "concat:good.wav|private%2Fsecret.wav",
        "pipe:0",
        "lavfi:anullsrc",
        "hls+file:x.m3u8",
        "-protocol_whitelist all -i x.wav",
    ],
)
def test_names_that_look_like_protocols_or_options_are_plain_files(lair, name):
    odd = lair / name
    shutil.copy(lair / "good.wav", odd)
    env = probe_file(odd)
    stream = env.analysis.results.audio_streams[0]
    assert env.analysis.results.container.format_name == "wav"
    assert stream.codec_name == "pcm_s16le"
    assert env.analysis.results.container.duration_seconds == pytest.approx(2.0)
    decoded = safe_decode(odd)
    assert decoded.returncode == 0
    assert len(decoded.stdout) == 2 * 44100 * 4  # exactly this one file, mono float32


def test_fragment_shape_and_lists():
    args = safe_input_args(Path("x.wav"))
    assert args[:2] == ["-protocol_whitelist", "file"]
    assert args[2] == "-format_whitelist"
    allowed = set(args[3].split(","))
    assert allowed == set(ALLOWED_DEMUXERS)
    assert args[4] == "-i" and args[5] == "file:" + str(Path("x.wav").resolve())
    assert len(args) == 6
    assert not (ALLOWED_DEMUXERS & REFUSED_DEMUXERS)
    for name in ("hls", "applehttp", "concat", "dash", "imf", "lavfi", "tty", "image2", "sdp", "rtsp", "vobsub", "sbg"):
        assert name in REFUSED_DEMUXERS and name not in allowed
    for name in ("wav", "w64", "aiff", "flac", "mp3", "ogg", "mov", "mp4", "m4a", "matroska", "webm", "caf", "aac", "wv"):
        assert name in allowed


def test_scrub_paths_and_refusal_text_carry_no_local_path(lair):
    playlist = lair / "x.m3u8"
    playlist.write_text("#EXTM3U\n#EXTINF:1,\ngood.wav\n#EXT-X-ENDLIST\n")
    with pytest.raises(ProbeError) as exc:
        probe_file(playlist)
    assert str(lair) not in str(exc.value)
    assert "3dostr" not in str(exc.value)  # the allow-list itself is not dumped into the message
    assert scrub_paths(f"file:{playlist.resolve()}: bad", playlist, "shown.m3u8") == "shown.m3u8: bad"


def test_display_text_shows_undecodable_bytes():
    name = os.fsdecode(b"caf\xe9 \xff.wav")
    assert has_undecodable_bytes(name)
    shown = display_text(name)
    assert shown == "caf\\xe9 \\xff.wav"
    shown.encode("utf-8")  # always encodable
    assert display_text("தமிழ் பண்.wav") == "தமிழ் பண்.wav" and not has_undecodable_bytes("தமிழ் பண்.wav")
    assert display_text("lone \ud83d high") == "lone \\ud83d high"
