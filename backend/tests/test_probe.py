import json
import os

import pytest

from audio_workbench.hashing import sha256_file
from audio_workbench.probe import ProbeError, classify_compression, probe_file, sanitize_text
from audio_workbench.schema import SCHEMA_VERSION


def test_mono_s16_wav(media):
    env = probe_file(media["mono_s16"])
    rep = env.analysis.results
    s = rep.audio_streams[0]
    assert env.schema_version == SCHEMA_VERSION
    assert rep.container.format_name == "wav"
    assert s.codec_name == "pcm_s16le"
    assert s.compression == "lossless"
    assert s.sample_rate_hz == 44100
    assert s.channels == 1
    assert s.stored_bit_depth == 16 and s.stored_sample_type == "integer"
    assert rep.container.duration_seconds == pytest.approx(2.0, abs=1e-6)
    assert s.bitrate_bps == 44100 * 16
    assert rep.extension_check.status == "match"
    assert env.source.sha256 == sha256_file(media["mono_s16"])
    assert env.analysis.engine == "ffprobe" and env.analysis.engine_version
    assert env.analysis.confidence is None  # never fabricated


def test_stereo_s24_and_float(media):
    s = probe_file(media["stereo_s24"]).analysis.results.audio_streams[0]
    assert (s.sample_rate_hz, s.channels, s.channel_layout, s.stored_bit_depth) == (48000, 2, "stereo", 24)
    f = probe_file(media["float32"]).analysis.results.audio_streams[0]
    assert f.stored_bit_depth == 32 and f.stored_sample_type == "float"


def test_flac_bit_depth_is_stored_depth(media):
    s = probe_file(media["flac"]).analysis.results.audio_streams[0]
    assert s.codec_name == "flac" and s.compression == "lossless"
    assert s.stored_bit_depth == 24


def test_lossy_has_no_bit_depth(media):
    s = probe_file(media["mp3"]).analysis.results.audio_streams[0]
    assert s.compression == "lossy"
    assert s.stored_bit_depth is None
    assert "Lossy codec" in (s.bit_depth_note or "")
    assert s.decoder_sample_format  # decoder format is still reported, separately


def test_extension_mismatch_detected_from_content(media):
    env = probe_file(media["mp3_named_wav"])
    rep = env.analysis.results
    assert rep.container.format_name == "mp3"
    assert rep.audio_streams[0].codec_name == "mp3"
    assert rep.extension_check.status == "mismatch"
    assert "extension_mismatch" in {w.code for w in env.analysis.warnings}


@pytest.mark.parametrize("key", ["garbage", "empty"])
def test_unreadable_files_raise_probe_error_without_paths(media, key):
    with pytest.raises(ProbeError) as exc:
        probe_file(media[key])
    assert str(media[key].parent) not in str(exc.value)


def test_missing_file():
    with pytest.raises(FileNotFoundError):
        probe_file("/nonexistent/definitely/missing.wav")


def test_probe_is_read_only(media):
    p = media["stereo_s24"]
    before = (sha256_file(p), os.stat(p).st_mtime_ns, os.stat(p).st_size)
    probe_file(p)
    assert (sha256_file(p), os.stat(p).st_mtime_ns, os.stat(p).st_size) == before


def test_report_contains_no_absolute_paths(media):
    text = json.dumps(probe_file(media["mono_s16"]).model_dump(mode="json"))
    assert str(media["mono_s16"].parent) not in text


def test_hostile_file_name_is_not_an_option(tmp_path, media):
    # A name that looks like an FFmpeg option or protocol must be treated as a plain file.
    weird = tmp_path / "-i http:evil;rm -rf ~ $(x).wav"
    weird.write_bytes(media["mono_s16"].read_bytes())
    env = probe_file(weird)
    assert env.analysis.results.audio_streams[0].codec_name == "pcm_s16le"


def test_classify_compression():
    assert classify_compression("pcm_s24be") == "lossless"
    assert classify_compression("alac") == "lossless"
    assert classify_compression("opus") == "lossy"
    assert classify_compression("adpcm_ima_wav") == "lossy"
    assert classify_compression("dts") == "unknown"
    assert classify_compression(None) == "unknown"


def test_sanitize_text_strips_control_chars_and_bounds_length():
    assert sanitize_text("a\x00b\x1bc\td\ne") == "abc\td\ne"
    assert len(sanitize_text("x" * 5000)) <= 2001
    assert sanitize_text("தமிழ் பண்") == "தமிழ் பண்"
