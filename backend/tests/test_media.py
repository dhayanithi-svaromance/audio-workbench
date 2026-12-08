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
    refused_format_message,
    refused_format_name,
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


def assert_refused(path: Path, detected: str) -> None:
    probed = safe_probe(path)
    assert probed.returncode != 0
    assert "codec_name" not in probed.stdout and "duration" not in probed.stdout
    assert refused_format_name(probed.stderr) == detected
    decoded = safe_decode(path)
    assert decoded.returncode != 0
    assert decoded.stdout == b""  # not one sample of anything was produced
    assert is_refused_format(decoded.stderr.decode("utf-8", "replace"))
    with pytest.raises(ProbeError) as exc:
        probe_file(path)
    # The message names what FFprobe detected and nothing it did not determine.
    assert str(exc.value) == refused_format_message(detected)
    assert f"identified this file as '{detected}'" in str(exc.value)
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
    assert_refused(playlist, "hls")


@pytest.mark.parametrize("name", ["concat.wav", "list.ffconcat", "innocent.mp3"])
def test_concat_script_is_refused_whatever_it_is_called(lair, name):
    script = lair / name
    script.write_text("ffconcat version 1.0\nfile private/secret.wav\nfile good.wav\n")
    before = unsafe_probe(script)
    if before.returncode == 0:
        assert "format_name=concat" in before.stdout and "codec_name=pcm_s16le" in before.stdout
    assert_refused(script, "concat")


def test_self_referencing_concat_script_is_refused_without_crashing(lair):
    script = lair / "selfref.wav"
    script.write_text("ffconcat version 1.0\nfile selfref.wav\n")
    assert_refused(script, "concat")  # unrestricted FFprobe recurses until it crashes on this file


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
    assert str(exc.value) == refused_format_message("image2")
    # An ordinary single image is still opened (and reported as having no audio).
    env = probe_file(lair / "frame000.png")
    assert [e.code for e in env.analysis.errors] == ["no_audio_stream"]


def test_script_that_synthesises_audio_is_refused_even_when_named_wav(lair):
    script = lair / "tone.wav"
    script.write_text("-SE\n\na: 200+10/20\noff: -\n\nNOW a\n+00:00:05 off\n")  # SBaGen binaural-beat script
    before = unsafe_probe(script)
    if before.returncode == 0:
        assert "format_name=sbg" in before.stdout  # plain FFprobe presents this text file as audio
        assert_refused(script, "sbg")
    else:  # this build does not recognise the script; it must still not be reported as audio
        with pytest.raises(ProbeError):
            probe_file(script)


def test_text_rendered_as_video_is_refused(lair):
    note = lair / "readme.nfo"
    note.write_text("plain text \x1b[31mwith colour\n")
    before = unsafe_probe(note)
    if "format_name=tty" not in before.stdout:
        pytest.skip("this FFmpeg build has no tty demuxer")
    assert_refused(note, "tty")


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


def test_refusal_wording_states_only_what_was_determined():
    generic = refused_format_message()
    assert generic == REFUSED_FORMAT_MESSAGE
    for text in (generic, refused_format_message("image2")):
        # It says what FFprobe detected and that the type is not opened; it does not claim to
        # know that the file *is* a playlist or a script.
        assert "this is a playlist" not in text and "identified this file as" in text
        assert "No other file was opened." in text
    assert "'image2'" in refused_format_message("image2")


def test_refusal_is_recognised_only_as_a_log_line():
    assert refused_format_name("[hls @ 0x55d0] [error] Format not on whitelist 'aac,wav'") == "hls"
    assert refused_format_name("[concat @ 0x55d0] Format not on whitelist 'aac,wav'") == "concat"
    assert refused_format_name("noise\n[image2 @ 0x1] [error] Format not on whitelist 'wav'\nmore") == "image2"
    # The same words as part of a file name that FFprobe prints are not a refusal.
    assert refused_format_name("[error] file:/x/Format not on whitelist 'a'.wav: Invalid data found") is None
    assert not is_refused_format("Format not on whitelist.wav: Invalid data found when processing input")


@pytest.mark.parametrize(
    "name",
    ["Format not on whitelist.wav", "x\n[hls @ 0x1] [error] Format not on whitelist 'y.wav", "[hls] Format not on whitelist '.wav"],
)
def test_file_name_cannot_fake_a_refusal(lair, media, name):
    fake = lair / name
    shutil.copy(media["garbage"], fake)  # not media at all
    with pytest.raises(ProbeError) as exc:
        probe_file(fake)
    assert "Refused" not in str(exc.value) and "Invalid data" in str(exc.value)
    # And a real, readable file with such a name is simply read.
    shutil.copy(lair / "good.wav", fake)
    assert probe_file(fake).analysis.results.container.format_name == "wav"


def test_headerless_data_with_an_image_extension_is_not_called_a_playlist(lair):
    raw = lair / "x.raw"  # FFmpeg guesses "image2" for this from the extension alone
    raw.write_bytes(bytes(range(256)) * 64)
    with pytest.raises(ProbeError) as exc:
        probe_file(raw)
    message = str(exc.value)
    if "Refused" not in message:
        pytest.skip("this FFmpeg build does not guess an image sequence for .raw")
    assert message == refused_format_message("image2")
    assert "this is a playlist" not in message


def test_scrub_paths_removes_every_spelling_of_the_path(tmp_path):
    folder = tmp_path / "ctl\x01dir"
    path = folder / "esc\x1bbad.wav"
    resolved = str(path.resolve())
    as_ffmpeg_prints_it = resolved.replace("\x01", "?").replace("\x1b", "?")  # av_log masks control bytes
    for text in (f"file:{resolved}: Invalid data", f"file:{as_ffmpeg_prints_it}: Invalid data",
                 f"{as_ffmpeg_prints_it}: Invalid data"):
        assert scrub_paths(text, path, "shown.wav") == "shown.wav: Invalid data"
    # Non-UTF-8 bytes that a caller decoded lossily.
    odd = Path(os.fsdecode(os.fsencode(tmp_path) + b"/caf\xe9.wav"))
    lossy = os.fsencode(odd.resolve()).decode("utf-8", "replace")
    assert scrub_paths(f"file:{lossy}: bad", odd, "shown.wav") == "shown.wav: bad"
    # The folder on its own, and a path spelt some other way that still ends in the file's name.
    plain = tmp_path / "a.wav"
    assert scrub_paths(f"cannot open {tmp_path.resolve()}/other.bin", plain) == "cannot open other.bin"
    assert scrub_paths("file:/somewhere/else/a.wav: bad", plain) == "a.wav: bad"
    assert scrub_paths("error at /mnt/x y/a.wav!", plain, "label/a.wav") == "error at label/a.wav!"
    # Ordinary text and a label that looks like a path are left alone.
    assert scrub_paths("input/output error, ratio 1/2", plain) == "input/output error, ratio 1/2"
    assert scrub_paths(f"file:{plain.resolve()}: bad", plain, "odd!/sub/a.wav") == "odd!/sub/a.wav: bad"
    relative = "Album (2019)/CD 1/a.wav: Invalid data found"  # a name relative to a scanned folder
    assert scrub_paths(relative, plain) == relative


@pytest.mark.parametrize("name", ["esc\x1bbad.wav", "bell\x07.wav", "ctl\x01\x1f.wav"])
def test_unreadable_file_with_control_characters_in_its_name_does_not_leak_its_path(tmp_path, media, name):
    path = tmp_path / name
    shutil.copy(media["garbage"], path)
    with pytest.raises(ProbeError) as exc:
        probe_file(path)
    message = str(exc.value)
    assert str(tmp_path) not in message and "file:" not in message and "/" not in message
    assert "Invalid data" in message


def test_display_text_shows_undecodable_bytes():
    name = os.fsdecode(b"caf\xe9 \xff.wav")
    assert has_undecodable_bytes(name)
    shown = display_text(name)
    assert shown == "caf\\xe9 \\xff.wav"
    shown.encode("utf-8")  # always encodable
    assert display_text("தமிழ் பண்.wav") == "தமிழ் பண்.wav" and not has_undecodable_bytes("தமிழ் பண்.wav")
    assert display_text("lone \ud83d high") == "lone \\ud83d high"
