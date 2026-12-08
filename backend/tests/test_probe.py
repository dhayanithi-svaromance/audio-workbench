import json
import os
import shutil
import struct
import subprocess

import numpy as np
import pytest

from audio_workbench.hashing import sha256_file
from audio_workbench.media import safe_input_args
from audio_workbench.probe import (
    COMPANDED_PCM_CODECS,
    DUAL_MODE_CODECS,
    FORMAT_EXTENSIONS,
    LIMITATIONS,
    LOSSLESS_CODECS,
    LOSSY_CODECS,
    PacketMeasurement,
    ProbeError,
    _bit_depth,
    _measure_packets,
    build_technical_report,
    check_extension,
    classify_compression,
    file_extension,
    measure_stream_bitrate,
    measure_stream_packets,
    parse_tag_duration,
    probe_file,
    sanitize_text,
)
from audio_workbench.schema import SCHEMA_VERSION

from conftest import FFMPEG, ffmpeg, sine
from wavefiles import FLOAT_GUID, fmt_extensible, fmt_pcm, riff_wave, wave64


def codes(env) -> set[str]:
    return {i.code for i in env.analysis.warnings + env.analysis.errors}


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
    with pytest.raises(FileNotFoundError) as exc:
        probe_file("/nonexistent/definitely/missing.wav")
    assert str(exc.value) == "file not found"  # a reason, and no path or repeated name


def test_non_regular_files_say_what_they_are(tmp_path, media):
    with pytest.raises(ProbeError, match="folder"):
        probe_file(tmp_path)
    link = tmp_path / "dangling.wav"
    link.symlink_to(tmp_path / "gone.wav")
    with pytest.raises(FileNotFoundError, match="broken symbolic link"):
        probe_file(link)
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "pipe.wav"
        os.mkfifo(fifo)
        with pytest.raises(ProbeError, match="not a regular file"):
            probe_file(fifo)  # and it does not block trying to read it
    good = tmp_path / "link.wav"
    good.symlink_to(media["mono_s16"])
    assert probe_file(good).analysis.results.audio_streams[0].codec_name == "pcm_s16le"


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


@pytest.mark.parametrize("codec", ["pcm_alaw", "pcm_mulaw", "pcm_vidc"])
def test_companded_pcm_is_lossy_despite_the_name(codec):
    assert classify_compression(codec) == "lossy"
    depth, kind, note = _bit_depth({"codec_name": codec, "bits_per_sample": 8, "sample_fmt": "s16"}, "lossy")
    assert depth is None and kind is None
    assert "logarithmic companding" in note and "no linear stored bit depth" in note


@pytest.mark.parametrize(
    "codec", ["aptx", "aptx_hd", "sbc", "codec2", "roq_dpcm", "dfpwm", "comfortnoise", "ilbc", "evrc", "qcelp", "sipr"]
)
def test_more_lossy_codecs_are_recognised(codec):
    assert classify_compression(codec) == "lossy"


def test_more_lossless_codecs_are_recognised():
    assert classify_compression("wmalossless") == "lossless"
    assert classify_compression("ralf") == "lossless"


def ffmpeg_codec_flags() -> dict[str, tuple[bool, bool]]:
    """{codec name: (lossy, lossless)} for every audio codec the installed FFmpeg knows."""
    out = subprocess.run([FFMPEG, "-hide_banner", "-codecs"], capture_output=True, text=True, check=True).stdout
    flags: dict[str, tuple[bool, bool]] = {}
    for line in out.splitlines():
        parts = line.split()
        # " DEAILS name  description": column 3 is the media type, 5 lossy, 6 lossless.
        if len(parts) >= 2 and len(parts[0]) == 6 and parts[0][2] == "A" and set(parts[0]) <= set("DEAVSTIL."):
            flags[parts[1]] = (parts[0][4] == "L", parts[0][5] == "S")
    return flags


def test_codec_tables_do_not_contradict_ffmpeg():
    flags = ffmpeg_codec_flags()
    assert len(flags) > 100 and flags["flac"] == (False, True) and flags["mp3"] == (True, False)  # parsed correctly
    # DSD is uncompressed 1-bit audio. FFmpeg marks it lossy because it can only hand it on
    # after converting it to PCM; the stored data loses nothing.
    stored_losslessly_despite_the_flag = {name for name in flags if name.startswith("dsd_")}
    wrong = []
    for name, (lossy, lossless) in sorted(flags.items()):
        ours = classify_compression(name)
        if lossy and lossless:
            if ours != "unknown":  # one name, both modes: neither may be stated from the name alone
                wrong.append(f"{name}: FFmpeg lists both modes, table says {ours}")
        elif lossy and ours == "lossless" and name not in stored_losslessly_despite_the_flag:
            wrong.append(f"{name}: FFmpeg says lossy, table says lossless")
        elif lossless and ours == "lossy":
            wrong.append(f"{name}: FFmpeg says lossless, table says lossy")
    assert not wrong, wrong
    # Every FFmpeg codec with both flags is treated as dual-mode, and the tables do not overlap.
    assert {n for n, (lossy, lossless) in flags.items() if lossy and lossless} <= DUAL_MODE_CODECS
    assert not (LOSSY_CODECS & LOSSLESS_CODECS) and not ((LOSSY_CODECS | LOSSLESS_CODECS) & DUAL_MODE_CODECS)
    # Table entries are codec names. Names of this FFmpeg's decoders that are not codec names
    # (mp3float, on2avc, ...) could never match what FFprobe prints.
    decoders = subprocess.run([FFMPEG, "-hide_banner", "-decoders"], capture_output=True, text=True, check=True).stdout
    decoder_only = {line.split()[1] for line in decoders.splitlines() if len(line.split()) >= 2} - set(flags)
    assert not ((LOSSY_CODECS | LOSSLESS_CODECS | set(COMPANDED_PCM_CODECS)) & decoder_only)


def test_codecs_ffmpeg_marks_one_way_are_classified_that_way():
    assert classify_compression("atrac3al") == "lossless" and classify_compression("atrac3pal") == "lossless"
    assert classify_compression("atrac3") == "lossy" and classify_compression("avc") == "lossy"
    assert "mp3float" not in LOSSY_CODECS and "on2avc" not in LOSSY_CODECS


@pytest.mark.parametrize("codec", ["dts", "bonk", "rka", "wavpack"])
def test_codecs_with_a_lossless_and_a_lossy_mode_are_unknown_from_the_name_alone(codec):
    assert classify_compression(codec) == "unknown"
    depth, kind, note = _bit_depth({"codec_name": codec, "bits_per_raw_sample": "16", "sample_fmt": "s16p"}, "unknown")
    assert depth is None and kind is None
    assert "lossless and a lossy mode" in note and "no stored bit depth" in note


def test_bit_depth_is_only_stated_for_lossless_codecs():
    # A codec whose compression is unknown: the raw FFprobe figure goes into the note, not the field.
    depth, kind, note = _bit_depth({"codec_name": "brand_new", "bits_per_raw_sample": "24", "sample_fmt": "fltp"}, "unknown")
    assert depth is None and kind is None and "24 bits per sample" in note
    # A lossy codec that sets bits_per_raw_sample (DFPWM is 1-bit, FFprobe says 8) gets nothing.
    depth, kind, note = _bit_depth({"codec_name": "dfpwm", "bits_per_raw_sample": "8", "sample_fmt": "u8"}, "lossy")
    assert depth is None and "Lossy codec" in note


def test_dsd_is_one_bit_not_eight():
    stream = {"codec_name": "dsd_lsbf_planar", "sample_fmt": "fltp", "sample_rate": "352800", "bits_per_sample": 8}
    assert classify_compression("dsd_lsbf_planar") == "lossless"
    depth, kind, note = _bit_depth(stream, "lossless")
    assert depth == 1 and kind is None
    assert "1-bit" in note and "2822400 Hz" in note and "352800 Hz" in note


@pytest.mark.parametrize(
    ("sample_fmt", "expected"),
    [("fltp", "float"), ("flt", "float"), ("dbl", "float"), ("s16p", "integer"), ("s32", "integer"), (None, None)],
)
def test_sample_type_of_non_pcm_lossless_comes_from_the_decoder_format(sample_fmt, expected):
    depth, kind, _ = _bit_depth({"codec_name": "wavpack", "bits_per_raw_sample": "32", "sample_fmt": sample_fmt}, "lossless")
    assert depth == 32 and kind == expected


def test_sanitize_text_strips_control_chars_and_bounds_length():
    assert sanitize_text("a\x00b\x1bc\td\ne") == "abc\td\ne"
    assert sanitize_text("a\x9b31mb\x7fc\x85d") == "a31mbcd"  # C1 controls (8-bit CSI) and DEL as well
    assert sanitize_text(os.fsdecode(b"caf\xe9")) == "caf\\xe9"  # never a lone surrogate
    assert len(sanitize_text("x" * 5000)) <= 2001
    assert sanitize_text("தமிழ் பண்") == "தமிழ் பண்"


# --------------------------------------------------------------------------- #
# Truncation: declared audio data size versus the bytes present
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def pcm(tmp_path_factory):
    """3 s, 44.1 kHz stereo 16-bit in each container whose header declares its data size."""
    d = tmp_path_factory.mktemp("pcm")
    files = {"wav": sine(d / "a.wav", seconds=3.0, channels=2)}
    files["rf64"] = d / "a_rf64.wav"
    ffmpeg("-i", str(files["wav"]), "-c:a", "pcm_s16le", "-rf64", "always", str(files["rf64"]))
    files["w64"] = d / "a.w64"
    ffmpeg("-i", str(files["wav"]), "-c:a", "pcm_s16le", str(files["w64"]))
    files["aiff"] = d / "a.aiff"
    ffmpeg("-i", str(files["wav"]), "-c:a", "pcm_s16be", str(files["aiff"]))
    return files


@pytest.mark.parametrize("kind", ["wav", "rf64", "w64", "aiff"])
def test_intact_pcm_file_has_no_truncation_finding(pcm, kind):
    env = probe_file(pcm[kind])
    check = env.analysis.results.data_size_check
    assert check is not None and check.missing_bytes == 0 and check.missing_frames is None
    assert check.declared_bytes == check.present_bytes == 3 * 44100 * 4
    assert "truncated_data" not in codes(env) and not env.analysis.errors


@pytest.mark.parametrize("kind", ["wav", "rf64", "w64", "aiff"])
def test_file_cut_on_a_frame_boundary_is_reported_as_truncated(pcm, kind, tmp_path):
    # 1 s of 3 s removed, exactly on a sample-frame boundary: FFprobe and the decoder both
    # accept such a file without complaint, so only the header check can see it.
    data = pcm[kind].read_bytes()
    cut = tmp_path / f"cut{pcm[kind].suffix}"
    cut.write_bytes(data[: len(data) - 44100 * 4])
    env = probe_file(cut)
    errors = {e.code: e for e in env.analysis.errors}
    assert "truncated_data" in errors and errors["truncated_data"].severity == "error"
    check = env.analysis.results.data_size_check
    lost = check.missing_frames
    # FFmpeg's own writers may add a few padding bytes after the data, so allow a frame or two.
    assert 44100 - 2 <= lost <= 44100
    assert check.missing_bytes == pytest.approx(44100 * 4, abs=8)
    assert check.missing_seconds == pytest.approx(1.0, abs=1e-4)
    assert check.declared_bytes == 3 * 44100 * 4
    message = errors["truncated_data"].message
    assert f"{check.missing_bytes:,} bytes missing" in message and f"{lost:,} sample frames" in message
    assert str(tmp_path) not in message


def test_hand_written_truncated_wav_gives_exact_numbers(tmp_path):
    fmt = fmt_pcm(channels=2, rate=8000, bits=16)
    path = tmp_path / "cut.wav"
    path.write_bytes(riff_wave(fmt, bytes(4 * 6000), data_size=4 * 8000))  # header says 1 s, 0.75 s present
    env = probe_file(path)
    check = env.analysis.results.data_size_check
    assert (check.declared_bytes, check.present_bytes, check.missing_bytes) == (32000, 24000, 8000)
    assert (check.missing_frames, check.missing_seconds) == (2000, 0.25)
    assert "2,000 sample frames, 0.250 s" in next(e.message for e in env.analysis.errors)


def test_streamed_wav_without_a_declared_size_is_not_called_truncated(tmp_path, media):
    piped = tmp_path / "piped.wav"
    with open(piped, "wb") as out:  # FFmpeg cannot seek back on a pipe, so the size stays 0xFFFFFFFF
        subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-i", str(media["mono_s16"]), "-f", "wav", "-"],
                       stdout=out, check=True)
    assert struct.unpack("<I", piped.read_bytes()[4:8])[0] == 0xFFFFFFFF
    env = probe_file(piped)
    assert "truncated_data" not in codes(env) and not env.analysis.errors
    assert env.analysis.results.data_size_check.declared_bytes is None
    info = next(w for w in env.analysis.warnings if w.code == "data_size_undeclared")
    assert info.severity == "info"
    # Size 0 with audio present (another streaming convention) is treated the same way.
    zero = tmp_path / "zero.wav"
    zero.write_bytes(riff_wave(fmt_pcm(), bytes(1600), data_size=0))
    assert "truncated_data" not in codes(probe_file(zero))


def test_truncated_compressed_wav_reports_bytes_without_inventing_a_duration(tmp_path, media):
    adpcm = tmp_path / "adpcm.wav"
    ffmpeg("-i", str(media["mono_s16"]), "-c:a", "adpcm_ms", str(adpcm))
    data = adpcm.read_bytes()
    cut = tmp_path / "cut_adpcm.wav"
    cut.write_bytes(data[: len(data) // 2])
    env = probe_file(cut)
    check = env.analysis.results.data_size_check
    assert check.missing_bytes > 0 and check.missing_frames is None and check.missing_seconds is None
    message = next(e.message for e in env.analysis.errors if e.code == "truncated_data")
    assert "% of the declared data" in message and "not computed for compressed audio" in message


def test_ogg_without_end_of_stream_page_is_a_warning(tmp_path, media):
    whole = tmp_path / "a.ogg"
    ffmpeg("-i", str(media["mono_s16"]), "-c:a", "libvorbis", str(whole))
    assert "ogg_no_end_of_stream" not in codes(probe_file(whole))
    opus = tmp_path / "a.opus"
    ffmpeg("-i", str(media["mono_s16"]), "-c:a", "libopus", str(opus))
    assert "ogg_no_end_of_stream" not in codes(probe_file(opus))
    cut = tmp_path / "cut.opus"
    cut.write_bytes(opus.read_bytes()[: opus.stat().st_size * 2 // 3])
    env = probe_file(cut)
    warning = next(w for w in env.analysis.warnings if w.code == "ogg_no_end_of_stream")
    assert warning.severity == "warning" and "may be truncated" in warning.message
    assert not env.analysis.errors  # a hint, not a measurement


def test_limitations_say_which_formats_cannot_reveal_truncation(media):
    text = " ".join(probe_file(media["mono_s16"]).analysis.limitations)
    assert text == " ".join(LIMITATIONS)
    for word in ("RIFF/WAVE", "RF64", "Wave64", "AIFF", "Ogg has no length field", "MP3", "ADTS", "streamed"):
        assert word in text


# --------------------------------------------------------------------------- #
# WAVE_FORMAT_EXTENSIBLE: container bits, valid bits and the decoder FFprobe picks
# --------------------------------------------------------------------------- #


def ext_wav(path, container_bits, valid_bits, samples: np.ndarray, **kw):
    """samples: int array (frames, channels) already in the container's integer type."""
    fmt = fmt_extensible(samples.shape[1], 48000, container_bits, valid_bits, mask=3, **kw)
    path.write_bytes(riff_wave(fmt, samples.tobytes()))
    return path


def decode_with(path, stream) -> np.ndarray:
    """Decode the way the decoder is expected to: the override goes before the shared input fragment."""
    override = ["-c:a", stream.decoder_override] if stream.decoder_override else []
    out = subprocess.run(
        [FFMPEG, "-nostdin", "-v", "error", *override, *safe_input_args(path), "-f", "f64le", "-c:a", "pcm_f64le", "pipe:1"],
        capture_output=True, check=True,
    ).stdout
    return np.frombuffer(out, dtype="<f8").reshape(-1, stream.channels)


def test_24_valid_bits_in_32_bit_integer_samples(tmp_path):
    rng = np.random.default_rng(7)
    samples = (rng.integers(-(2**23), 2**23, size=(4800, 2), dtype=np.int64) << 8).astype("<i4")
    path = ext_wav(tmp_path / "ext24in32.wav", 32, 24, samples)
    env = probe_file(path)
    rep = env.analysis.results
    s = rep.audio_streams[0]
    # FFprobe 6.x calls this pcm_f24le ("24-bit float") and decodes garbage; the header says otherwise.
    assert s.codec_name == "pcm_s32le" and s.decoder_override == "pcm_s32le"
    assert (s.stored_bit_depth, s.stored_sample_type, s.valid_bits_per_sample) == (32, "integer", 24)
    assert s.compression == "lossless" and s.decoder_sample_format == "s32"
    assert "24 valid bits in a 32-bit container" in s.bit_depth_note
    assert s.duration_seconds == pytest.approx(0.1) and s.duration_source == "header"
    assert rep.container.duration_seconds == pytest.approx(0.1)  # FFprobe said 0.1333
    assert env.source.duration_seconds == pytest.approx(0.1)
    assert s.bitrate_bps == 48000 * 2 * 32 and s.bitrate_source == "stream"
    assert "decoder_corrected" in codes(env)
    decoded = decode_with(path, s)
    assert decoded.shape == (4800, 2)
    assert np.array_equal(decoded, samples.astype(np.float64) / 2**31)  # bit-exact with the override


@pytest.mark.parametrize(
    ("container_bits", "valid_bits", "dtype", "expected"),
    [(32, 16, "<i4", "pcm_s32le"), (32, 20, "<i4", "pcm_s32le"), (16, 8, "<i2", "pcm_s16le")],
)
def test_other_valid_bit_sizes_that_mislead_ffprobe(tmp_path, container_bits, valid_bits, dtype, expected):
    rng = np.random.default_rng(valid_bits)
    samples = rng.integers(-(2 ** (container_bits - 1)), 2 ** (container_bits - 1), size=(960, 2), dtype=np.int64).astype(dtype)
    path = ext_wav(tmp_path / "ext.wav", container_bits, valid_bits, samples)
    s = probe_file(path).analysis.results.audio_streams[0]
    assert (s.codec_name, s.decoder_override) == (expected, expected)
    assert (s.stored_bit_depth, s.valid_bits_per_sample) == (container_bits, valid_bits)
    assert s.duration_seconds == pytest.approx(960 / 48000)
    decoded = decode_with(path, s)
    assert np.array_equal(decoded, samples.astype(np.float64) / 2 ** (container_bits - 1))


@pytest.mark.parametrize(("container_bits", "valid_bits", "dtype"), [(24, 20, None), (16, 12, "<i2"), (16, 16, "<i2")])
def test_valid_bits_are_reported_separately_when_ffprobe_is_right(tmp_path, container_bits, valid_bits, dtype):
    if dtype:
        samples = np.arange(960 * 2, dtype=dtype).reshape(-1, 2)
        path = ext_wav(tmp_path / "ext.wav", container_bits, valid_bits, samples)
    else:
        path = tmp_path / "ext.wav"
        path.write_bytes(riff_wave(fmt_extensible(2, 48000, 24, 20, mask=3), bytes(range(240)) * 24))
    env = probe_file(path)
    s = env.analysis.results.audio_streams[0]
    assert s.decoder_override is None and "decoder_corrected" not in codes(env)
    assert (s.stored_bit_depth, s.stored_sample_type, s.valid_bits_per_sample) == (container_bits, "integer", valid_bits)
    if valid_bits < container_bits:
        assert f"{valid_bits} valid bits in a {container_bits}-bit container" in s.bit_depth_note
    else:
        assert s.bit_depth_note is None


def test_extensible_float_and_plain_wav_need_no_override(tmp_path, media):
    path = tmp_path / "f32.wav"
    path.write_bytes(riff_wave(fmt_extensible(2, 48000, 32, 32, guid=FLOAT_GUID, mask=3),
                               np.linspace(-1, 1, 1920, dtype="<f4").tobytes()))
    s = probe_file(path).analysis.results.audio_streams[0]
    assert (s.codec_name, s.decoder_override, s.stored_bit_depth, s.stored_sample_type) == ("pcm_f32le", None, 32, "float")
    assert s.valid_bits_per_sample == 32
    plain = probe_file(media["stereo_s24"]).analysis.results.audio_streams[0]
    assert plain.decoder_override is None
    w64 = tmp_path / "x.w64"
    w64.write_bytes(wave64(fmt_extensible(2, 48000, 32, 24, mask=3), bytes(8 * 480)))
    s = probe_file(w64).analysis.results.audio_streams[0]
    assert s.valid_bits_per_sample == 24 and s.stored_bit_depth == 32 and s.stored_sample_type == "integer"


# --------------------------------------------------------------------------- #
# Sample type, companding, unknown parameters
# --------------------------------------------------------------------------- #


def test_wavpack_float_is_float_not_integer(tmp_path, media):
    path = tmp_path / "float.wv"
    ffmpeg("-i", str(media["float32"]), "-c:a", "wavpack", str(path))
    s = probe_file(path).analysis.results.audio_streams[0]
    assert s.codec_name == "wavpack" and s.compression == "lossless"
    assert (s.stored_bit_depth, s.stored_sample_type) == (32, "float")
    integer = tmp_path / "int.wv"
    ffmpeg("-i", str(media["mono_s16"]), "-c:a", "wavpack", str(integer))
    s = probe_file(integer).analysis.results.audio_streams[0]
    assert (s.stored_bit_depth, s.stored_sample_type) == (16, "integer")


def test_wavpack_hybrid_mode_is_lossy_and_wavpack_elsewhere_is_not_called_lossless(tmp_path, media):
    lossless = tmp_path / "int.wv"
    ffmpeg("-i", str(media["mono_s16"]), "-c:a", "wavpack", str(lossless))
    data = bytearray(lossless.read_bytes())
    assert data[:4] == b"wvpk" and not data[24] & 0x08  # FFmpeg's encoder writes the lossless mode
    data[24] |= 0x08  # the hybrid-mode flag of the first block
    hybrid = tmp_path / "hybrid.wv"
    hybrid.write_bytes(data)
    s = probe_file(hybrid).analysis.results.audio_streams[0]
    assert s.codec_name == "wavpack" and s.compression == "lossy"
    assert s.stored_bit_depth is None and "hybrid mode" in s.bit_depth_note and ".wvc" in s.bit_depth_note
    # In another container the block header is not read, so the mode is not known.
    mka = tmp_path / "wv.mka"
    ffmpeg("-i", str(media["mono_s16"]), "-c:a", "wavpack", str(mka))
    s = probe_file(mka).analysis.results.audio_streams[0]
    assert s.codec_name == "wavpack" and s.compression == "unknown" and s.stored_bit_depth is None


@pytest.mark.parametrize("codec", ["pcm_mulaw", "pcm_alaw"])
def test_g711_file_is_lossy_with_no_linear_bit_depth(tmp_path, media, codec):
    path = tmp_path / f"{codec}.wav"
    ffmpeg("-i", str(media["mono_s16"]), "-ar", "8000", "-c:a", codec, str(path))
    s = probe_file(path).analysis.results.audio_streams[0]
    assert s.codec_name == codec and s.compression == "lossy"
    assert s.stored_bit_depth is None and s.stored_sample_type is None
    assert "G.711" in s.bit_depth_note
    assert s.bitrate_bps == 64000 and s.bitrate_source == "stream"


def test_unknown_sample_rate_and_channels_are_null_not_zero(tmp_path, media):
    stub = tmp_path / "stub.flac"
    stub.write_bytes(media["flac"].read_bytes()[:3])  # FFprobe prints sample_rate "0", channels 0
    env = probe_file(stub)
    s = env.analysis.results.audio_streams[0]
    assert s.sample_rate_hz is None and s.channels is None
    assert env.source.sample_rate_hz is None and env.source.channels is None
    # A first audio stream without these cannot be analysed at all: an error, not a remark.
    assert [e.code for e in env.analysis.errors] == ["stream_parameters_unavailable"]
    assert '"sample_rate_hz": 0' not in json.dumps(env.model_dump(mode="json"))


def test_zero_rate_from_ffprobe_json_becomes_null(media):
    data = {
        "format": {"format_name": "flac", "duration": "1.0", "bit_rate": "0"},
        "streams": [{"index": 0, "codec_type": "audio", "codec_name": "flac", "sample_rate": "0", "channels": 0}],
    }
    report, issues = build_technical_report(media["flac"], data)
    s = report.audio_streams[0]
    assert s.sample_rate_hz is None and s.channels is None and report.container.overall_bitrate_bps is None
    issue = next(i for i in issues if i.code == "stream_parameters_unavailable")
    assert "sample rate and channel count" in issue.message and issue.severity == "error"
    # The same on a further audio stream leaves the first one usable: a warning.
    data["streams"] = [
        {"index": 0, "codec_type": "audio", "codec_name": "flac", "sample_rate": "44100", "channels": 2},
        {"index": 1, "codec_type": "audio", "codec_name": "flac", "sample_rate": "0", "channels": 0},
    ]
    _, issues = build_technical_report(media["flac"], data, measure_bitrate=False)
    assert [i.severity for i in issues if i.code == "stream_parameters_unavailable"] == ["warning"]


# --------------------------------------------------------------------------- #
# Bitrate: declared, whole-file, or measured from packet sizes
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def rates(tmp_path_factory):
    d = tmp_path_factory.mktemp("rates")
    src = d / "src.wav"
    ffmpeg("-f", "lavfi", "-i", "anoisesrc=d=10:c=pink:r=44100:a=0.3,pan=stereo|c0=c0|c1=c0", str(src))
    cover = d / "cover.png"
    ffmpeg("-f", "lavfi", "-i", "testsrc=s=640x640:d=1,noise=alls=80", "-frames:v", "1", str(cover))
    files = {"src": src}

    def make(name, *args):
        files[name.split(".")[0]] = d / name
        ffmpeg(*args, str(d / name))

    make("vorbis.ogg", "-i", str(src), "-c:a", "libvorbis", "-q:a", "3")
    make("alac.caf", "-i", str(src), "-c:a", "alac")
    make("alac.m4a", "-i", str(src), "-c:a", "alac")
    make("plain.flac", "-i", str(src), "-c:a", "flac")
    make("art.flac", "-i", str(src), "-i", str(cover), "-map", "0:a", "-map", "1:v", "-c:a", "flac", "-c:v", "copy",
         "-disposition:v", "attached_pic")
    make("art.mp3", "-i", str(src), "-i", str(cover), "-map", "0:a", "-map", "1:v", "-c:a", "libmp3lame", "-b:a", "128k",
         "-c:v", "copy", "-disposition:v", "attached_pic", "-id3v2_version", "3")
    make("video.mkv", "-f", "lavfi", "-i", "testsrc=s=320x240:r=25:d=4", "-i", str(src), "-t", "4", "-c:v", "mpeg4",
         "-b:v", "2M", "-c:a", "libopus", "-b:a", "64k")
    make("adts.aac", "-i", str(src), "-c:a", "aac", "-b:a", "128k", "-f", "adts")
    return files


def packet_average(path, index) -> float:
    """Independent reference: the stream's packet sizes over the time from the first packet to the end of the last."""
    out = subprocess.run(
        [shutil.which("ffprobe"), "-v", "error", "-select_streams", str(index), "-show_entries",
         "packet=pts_time,duration_time,size", "-of", "json", f"file:{path}"], capture_output=True, text=True, check=True,
    ).stdout
    packets = json.loads(out)["packets"]
    start = min(float(p["pts_time"]) for p in packets)
    end = max(float(p["pts_time"]) + float(p["duration_time"]) for p in packets)
    return sum(int(p["size"]) for p in packets) * 8 / (end - start)


def test_vorbis_nominal_bitrate_is_not_shown_as_the_bitrate(rates):
    env = probe_file(rates["vorbis"])
    s = env.analysis.results.audio_streams[0]
    overall = env.analysis.results.container.overall_bitrate_bps
    assert s.nominal_bitrate_bps == 112000  # what the Vorbis header declares for -q:a 3
    assert s.bitrate_source == "measured"
    assert s.bitrate_bps == pytest.approx(packet_average(rates["vorbis"], s.index), abs=1)  # whole bits per second
    assert s.bitrate_bps <= overall < s.nominal_bitrate_bps  # an average cannot exceed the whole file
    assert "112000 bps" in s.bitrate_note and "nominal" in s.bitrate_note


def test_alac_in_caf_synthesised_bitrate_is_replaced_by_the_measured_one(rates):
    caf = probe_file(rates["alac"].with_suffix(".caf")).analysis.results.audio_streams[0]
    m4a = probe_file(rates["alac"].with_suffix(".m4a")).analysis.results.audio_streams[0]
    assert m4a.bitrate_source == "stream" and m4a.bitrate_bps == m4a.nominal_bitrate_bps
    assert caf.bitrate_source == "measured" and caf.nominal_bitrate_bps != caf.bitrate_bps
    assert caf.bitrate_bps == pytest.approx(m4a.bitrate_bps, rel=0.01)  # the same audio packets


def test_container_bitrate_is_only_used_when_audio_is_the_only_stream(rates):
    plain_env = probe_file(rates["plain"])
    plain = plain_env.analysis.results.audio_streams[0]
    assert plain.bitrate_source == "container" and plain.nominal_bitrate_bps is None
    assert plain.bitrate_bps == plain_env.analysis.results.container.overall_bitrate_bps
    art_env = probe_file(rates["art"].with_suffix(".flac"))
    art = art_env.analysis.results.audio_streams[0]
    assert art_env.analysis.results.artwork  # the cover is really there
    assert art.bitrate_source == "measured"
    assert art.bitrate_bps == pytest.approx(plain.bitrate_bps, rel=0.03)  # same audio; the cover is not counted
    assert art.bitrate_bps < art_env.analysis.results.container.overall_bitrate_bps * 0.8


def test_declared_bitrate_survives_cover_art_when_the_packets_agree(rates):
    env = probe_file(rates["art"].with_suffix(".mp3"))
    s = env.analysis.results.audio_streams[0]
    assert env.analysis.results.container.overall_bitrate_bps > 2 * s.bitrate_bps
    assert (s.bitrate_bps, s.bitrate_source, s.nominal_bitrate_bps) == (128000, "stream", 128000)


def test_audio_bitrate_beside_video_is_measured_not_the_container_total(rates):
    env = probe_file(rates["video"])
    s = env.analysis.results.audio_streams[0]
    assert env.analysis.results.other_stream_types == ["video"]
    assert s.bitrate_source == "measured"
    assert 40_000 < s.bitrate_bps < 100_000  # 64 kb/s Opus, not the megabits of the whole file
    assert env.analysis.results.container.overall_bitrate_bps > 5 * s.bitrate_bps


def test_measurement_can_be_switched_off_and_then_nothing_is_invented(rates):
    vorbis = probe_file(rates["vorbis"], measure_bitrate=False).analysis.results.audio_streams[0]
    assert (vorbis.bitrate_bps, vorbis.bitrate_source) == (112000, "stream")
    assert "could not be checked" in vorbis.bitrate_note
    art = probe_file(rates["art"].with_suffix(".flac"), measure_bitrate=False).analysis.results.audio_streams[0]
    assert (art.bitrate_bps, art.bitrate_source) == (None, "unavailable")
    video = probe_file(rates["video"], measure_bitrate=False).analysis.results.audio_streams[0]
    assert (video.bitrate_bps, video.bitrate_source) == (None, "unavailable")


def test_measure_stream_bitrate_refuses_to_guess(rates, media):
    assert measure_stream_bitrate(rates["plain"], 7) is None  # no such stream: no packets
    assert measure_stream_bitrate(media["garbage"], 0) is None
    assert measure_stream_packets(media["empty"], 0) is None
    measured = measure_stream_packets(rates["plain"], 0)
    assert measured.from_timestamps and measured.packets > 10
    assert measured.seconds == pytest.approx(10.0, abs=0.01)  # the time the packets cover, not a header value
    assert measure_stream_bitrate(rates["plain"], 0) == measured.bitrate_bps > 0


def test_packet_measurement_uses_only_times_it_can_trust():
    # Start times and durations: the span from the first packet to the end of the last.
    assert _measure_packets([(0.0, 0.5, 100), (0.5, 0.5, 100), (1.0, 0.5, 100)]) == PacketMeasurement(3, 300, 1.5, True)
    # The last packet has no duration (ALAC in CAF, NUT): measured up to where it starts, without its bytes.
    assert _measure_packets([(0.0, None, 100), (0.5, None, 100), (1.0, None, 60)]) == PacketMeasurement(3, 200, 1.0, True)
    # Every packet carries the same start time (RealAudio): the durations are added up instead.
    assert _measure_packets([(0.0, 0.02, 20)] * 100) == PacketMeasurement(100, 2000, pytest.approx(2.0), False)
    # Timestamps that jump (a discontinuity) are not the time the audio covers either.
    jump = [(0.0, 0.5, 100), (0.5, 0.5, 100), (9000.0, 0.5, 100)]
    assert _measure_packets(jump) == PacketMeasurement(3, 300, pytest.approx(1.5), False)
    # A start time before zero (encoder priming) is part of the span.
    assert _measure_packets([(-0.02, 0.02, 10), (0.0, 0.02, 10)]).seconds == pytest.approx(0.04)
    # Nothing usable: no number at all, and never a bitrate of 0.
    for rows in ([], [(None, None, 100)], [(0.0, None, 100)], [(0.0, 0.0, 100)], [(None, 0.5, 0)], [(0.0, 0.5, 0)]):
        assert _measure_packets(rows) is None


@pytest.fixture(scope="module")
def cut(tmp_path_factory, rates):
    """Files whose header declares more audio, or another length, than the packets present."""
    d = tmp_path_factory.mktemp("cut")
    files = {}
    mp3 = d / "cbr.mp3"  # constant 128 kb/s with a Xing/Info header that declares the length
    ffmpeg("-i", str(rates["src"]), "-ac", "1", "-c:a", "libmp3lame", "-b:a", "128k", str(mp3))
    data = mp3.read_bytes()
    files["mp3"] = mp3
    files["half_mp3"] = d / "half.mp3"
    files["half_mp3"].write_bytes(data[: len(data) // 2])
    # The same intact audio with a frame count in the Xing/Info header that is far too large.
    tag = max(data.find(b"Info", 0, 2000), data.find(b"Xing", 0, 2000))
    assert tag > 0 and struct.unpack(">I", data[tag + 4 : tag + 8])[0] & 1  # the "frames" field is present
    frames = struct.unpack(">I", data[tag + 8 : tag + 12])[0]
    files["bogus_mp3"] = d / "bogus.mp3"
    files["bogus_mp3"].write_bytes(data[: tag + 8] + struct.pack(">I", frames * 1000) + data[tag + 12 :])
    art = rates["art"].with_suffix(".flac").read_bytes()
    audio_bytes = rates["plain"].stat().st_size  # the cover comes first; cut away half of the audio after it
    files["half_flac"] = d / "half_art.flac"
    files["half_flac"].write_bytes(art[: len(art) - audio_bytes // 2])
    return files


def mismatch(env):
    return [w.message for w in env.analysis.warnings if w.code == "declared_duration_mismatch"]


def test_half_of_a_constant_bitrate_mp3_still_has_its_real_bitrate(cut):
    whole = probe_file(cut["mp3"])
    assert (whole.analysis.results.audio_streams[0].bitrate_bps, mismatch(whole)) == (128000, [])
    env = probe_file(cut["half_mp3"])
    s = env.analysis.results.audio_streams[0]
    # Every frame present is 128 kb/s. Dividing the bytes left by the declared 10 s gave 64 kb/s "measured".
    assert (s.bitrate_bps, s.bitrate_source, s.bitrate_note) == (128000, "stream", None)
    assert s.duration_seconds == pytest.approx(10.0, abs=0.1)  # still what the header declares
    (message,) = mismatch(env)
    assert f"{s.duration_seconds:.3f} s" in message and "may be truncated" in message
    present = float(message.split("packets present cover ")[1].split(" s")[0])
    assert present == pytest.approx(5.0, abs=0.1)


def test_wrong_frame_count_in_the_mp3_header_does_not_turn_into_a_bitrate_of_zero(cut):
    env = probe_file(cut["bogus_mp3"])
    s = env.analysis.results.audio_streams[0]
    assert s.duration_seconds > 10_000  # the header's claim, reported as declared
    assert (s.bitrate_bps, s.bitrate_source) == (128000, "stream")  # was: 0 bps "measured"
    (message,) = mismatch(env)
    assert "packets present cover 10.0" in message


def test_half_of_a_flac_with_cover_art_is_measured_over_the_audio_present(cut, rates):
    intact = probe_file(rates["art"].with_suffix(".flac"))
    whole = intact.analysis.results.audio_streams[0]
    assert whole.bitrate_source == "measured" and mismatch(intact) == []
    env = probe_file(cut["half_flac"])
    s = env.analysis.results.audio_streams[0]
    assert s.bitrate_source == "measured"
    assert s.bitrate_bps == pytest.approx(whole.bitrate_bps, rel=0.05)  # was: about half of it
    assert "of audio is present; the header declares 10.000 s" in s.bitrate_note
    (message,) = mismatch(env)
    assert "10.000 s" in message and "may be truncated" in message


def test_intact_files_have_no_duration_mismatch(rates, media):
    for path in [*rates.values(), rates["alac"].with_suffix(".caf"), rates["art"].with_suffix(".mp3"),
                 rates["art"].with_suffix(".flac"), media["mp3"], media["flac"]]:
        env = probe_file(path)
        assert mismatch(env) == [], path.name
        assert env.analysis.results.audio_streams[0].bitrate_bps != 0


# --------------------------------------------------------------------------- #
# Durations: per stream, and estimates labelled as estimates
# --------------------------------------------------------------------------- #


def test_parse_tag_duration():
    assert parse_tag_duration("00:00:04.008000000") == pytest.approx(4.008)
    assert parse_tag_duration("01:02:03.5") == pytest.approx(3723.5)
    assert parse_tag_duration("123:00:00") == 442800
    for bad in (None, "", "4.008", "00:61:00.0", "abc", "-00:00:01.0"):
        assert parse_tag_duration(bad) is None


@pytest.mark.parametrize("suffix", [".mkv", ".webm"])
def test_matroska_audio_stream_gets_its_own_duration(tmp_path, suffix):
    path = tmp_path / f"av{suffix}"
    video = ["-c:v", "mpeg4"] if suffix == ".mkv" else ["-c:v", "libvpx", "-b:v", "200k"]
    audio = ["-c:a", "flac"] if suffix == ".mkv" else ["-c:a", "libopus"]
    ffmpeg("-f", "lavfi", "-i", "color=c=blue:s=64x64:r=5:d=4", "-f", "lavfi", "-i", "sine=f=440:d=2", *video, *audio,
           str(path))
    rep = probe_file(path).analysis.results
    s = rep.audio_streams[0]
    assert rep.container.duration_seconds == pytest.approx(4.0, abs=0.25)  # the longer video stream
    assert s.duration_seconds == pytest.approx(2.0, abs=0.05) and s.duration_source == "stream_tag"


def test_mp4_audio_stream_duration_comes_from_the_stream(tmp_path):
    path = tmp_path / "av.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=c=blue:s=64x64:r=5:d=4", "-f", "lavfi", "-i", "sine=f=440:d=2", "-c:v", "mpeg4",
           "-c:a", "aac", str(path))
    rep = probe_file(path).analysis.results
    s = rep.audio_streams[0]
    assert rep.container.duration_seconds == pytest.approx(4.0, abs=0.25)
    assert s.duration_seconds == pytest.approx(2.0, abs=0.05) and s.duration_source == "stream"


def test_duration_estimated_from_bitrate_is_flagged(rates, media):
    env = probe_file(rates["adts"])  # raw ADTS AAC declares no length
    rep = env.analysis.results
    assert rep.container.duration_is_estimate is True
    assert rep.audio_streams[0].duration_is_estimate is True
    warning = next(w for w in env.analysis.warnings if w.code == "duration_estimated")
    assert "estimate" in warning.message and f"{rep.container.duration_seconds:.3f} s" in warning.message
    assert "from the bitrate" in warning.message and "does not declare" not in warning.message
    assert "estimate" in rep.audio_streams[0].bitrate_note
    for key in ("mp3", "flac", "mono_s16"):  # MP3 with a Xing header, FLAC and WAV declare their length
        rep = probe_file(media[key]).analysis.results
        assert rep.container.duration_is_estimate is False and rep.audio_streams[0].duration_is_estimate is False
        assert "duration_estimated" not in codes(probe_file(media[key]))


def estimate_flags(env):
    rep = env.analysis.results
    return rep.container.duration_is_estimate, rep.audio_streams[0].duration_is_estimate, "duration_estimated" in codes(env)


def test_intact_wave64_duration_is_counted_from_the_header_not_estimated(pcm):
    # FFprobe ignores the Wave64 data size and says "Estimating duration from bitrate" for every such file.
    env = probe_file(pcm["w64"])
    assert estimate_flags(env) == (False, False, False)
    s = env.analysis.results.audio_streams[0]
    assert s.duration_seconds == 3.0 and s.duration_source == "header"
    assert env.analysis.results.container.duration_seconds == 3.0
    assert env.analysis.results.data_size_check.missing_bytes == 0


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("pcm.caf", ("-c:a", "pcm_s16be")),
        ("pcm24.caf", ("-c:a", "pcm_s24le")),
        ("pcm.sox", ("-c:a", "pcm_s32le")),
        ("pcm.sf", ("-c:a", "pcm_s16le", "-f", "ircam")),
        ("mulaw.au", ("-c:a", "pcm_mulaw", "-ar", "8000")),
    ],
)
def test_intact_constant_rate_audio_is_not_called_an_estimate(tmp_path, media, name, args):
    path = tmp_path / name
    ffmpeg("-i", str(media["mono_s16"]), *args, str(path))
    env = probe_file(path)
    s = env.analysis.results.audio_streams[0]
    # Whatever FFprobe said about estimating, the packets cover exactly this time: it is exact.
    assert estimate_flags(env) == (False, False, False)
    assert s.duration_seconds == pytest.approx(2.0, abs=1e-6) and s.bitrate_note is None
    # Without the packet scan nothing is asserted that was not checked.
    unchecked = probe_file(path, measure_bitrate=False)
    raw = subprocess.run([shutil.which("ffprobe"), "-v", "warning", f"file:{path}"], capture_output=True, text=True).stderr
    assert estimate_flags(unchecked)[0] is ("Estimating duration from bitrate" in raw)


def test_constant_rate_audio_with_other_data_between_the_samples_stays_an_estimate(tmp_path, media):
    voc = tmp_path / "blocks.voc"  # Creative Voice: block headers between the samples
    ffmpeg("-i", str(media["mono_s16"]), "-c:a", "pcm_s16le", str(voc))
    env = probe_file(voc)
    rep = env.analysis.results
    if rep.container.duration_seconds == pytest.approx(2.0, abs=0.002):
        pytest.skip("this FFmpeg build reports the exact duration for VOC")
    assert estimate_flags(env) == (True, True, True)
    message = next(w.message for w in env.analysis.warnings if w.code == "duration_estimated")
    assert "The audio packets present cover 2.000 s." in message and "does not declare" not in message
    assert rep.audio_streams[0].bitrate_note is None  # the PCM bitrate itself is exact


def test_streamed_and_cut_wav_durations_come_from_the_frames_present(tmp_path, media):
    piped = tmp_path / "piped.wav"
    with open(piped, "wb") as out:
        subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-i", str(media["mono_s16"]), "-f", "wav", "-"],
                       stdout=out, check=True)
    env = probe_file(piped)
    assert estimate_flags(env) == (False, False, False)
    assert env.analysis.results.audio_streams[0].duration_seconds == 2.0
    assert env.analysis.results.audio_streams[0].duration_source == "header"

    cut = tmp_path / "cut.wav"
    data = media["mono_s16"].read_bytes()
    cut.write_bytes(data[: data.index(b"data") + 8 + 44100 * 2])  # exactly 1 s of 2 s left
    env = probe_file(cut)
    assert estimate_flags(env) == (False, False, False)  # the shortfall is the error, not a vague estimate
    assert env.analysis.results.container.duration_seconds == 1.0
    assert [e.code for e in env.analysis.errors] == ["truncated_data"]


def test_corrected_decoder_and_estimate_do_not_contradict_each_other(tmp_path):
    samples = (np.arange(4800 * 2, dtype=np.int64).reshape(4800, 2) << 8).astype("<i4")
    whole = ext_wav(tmp_path / "ext24in32.wav", 32, 24, samples)
    cut = tmp_path / "ext24in32_cut.wav"
    cut.write_bytes(whole.read_bytes()[:-4000])
    env = probe_file(cut)
    # "Duration ... computed from the header" and "FFprobe estimated the duration" used to appear together.
    assert {"decoder_corrected", "truncated_data"} <= codes(env)
    assert estimate_flags(env) == (False, False, False)
    s = env.analysis.results.audio_streams[0]
    assert s.duration_source == "header" and s.duration_seconds == pytest.approx((4800 - 500) / 48000)
    assert env.analysis.results.container.duration_seconds == s.duration_seconds


def dsf(samples_per_channel: int, channels: int = 2, rate: int = 2822400) -> bytes:
    """A hand-written DSD Stream File (1-bit samples in 4096-byte blocks per channel)."""
    block = 4096
    blocks = -(-samples_per_channel // 8 // block)
    data = bytes([0x69]) * (blocks * block * channels)
    fmt = b"fmt " + struct.pack("<QIIIIIIQII", 52, 1, 0, 2, channels, rate, 1, samples_per_channel, block, 0)
    body = fmt + b"data" + struct.pack("<Q", len(data) + 12) + data
    return b"DSD " + struct.pack("<QQQ", 28, 28 + len(body), 0) + body


def test_dsd_bitrate_is_exact_and_is_not_called_an_estimate(tmp_path):
    path = tmp_path / "x.dsf"
    path.write_bytes(dsf(samples_per_channel=282240))  # 0.1 s; the last block is padded
    env = probe_file(path)
    s = env.analysis.results.audio_streams[0]
    assert s.codec_name.startswith("dsd_") and s.compression == "lossless" and s.stored_bit_depth == 1
    assert (s.bitrate_bps, s.bitrate_source) == (2 * 2822400, "stream")
    assert s.bitrate_note is None  # was: "like the duration, it is an estimate"
    if "duration_estimated" in codes(env):  # FFprobe counts the padding of the last block as audio
        message = next(w.message for w in env.analysis.warnings if w.code == "duration_estimated")
        assert "The audio packets present cover 0.100 s." in message


# --------------------------------------------------------------------------- #
# Extensions
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "format_name"),
    [
        ("a.mp2", "mp3"), ("a.mp1", "mp3"), ("a.m2a", "mp3"), ("a.mpa", "mp3"), ("a.mpga", "mp3"),
        ("a.m4r", "mov,mp4,m4a,3gp,3g2,mj2"), ("a.m4p", "mov,mp4,m4a,3gp,3g2,mj2"), ("a.f4a", "mov,mp4,m4a,3gp,3g2,mj2"),
        ("a.qt", "mov,mp4,m4a,3gp,3g2,mj2"), ("a.3gpp", "mov,mp4,m4a,3gp,3g2,mj2"),
        ("a.weba", "matroska,webm"), ("a.mk3d", "matroska,webm"), ("a.ogx", "ogg"), ("a.amb", "wav"),
        ("a.afc", "aiff"), ("a.dtshd", "dts"), ("a.dtshd", "dtshd"), ("A.MP2", "mp3"), ("a.thd", "truehd"),
        ("a.awb", "amr"), ("a.amr", "amr"), ("a.3ga", "mov,mp4,m4a,3gp,3g2,mj2"),
    ],
)
def test_legitimate_extensions_match(name, format_name):
    assert check_extension(name, format_name).status == "match"


def test_real_mismatches_are_still_reported():
    assert check_extension("a.aac", "mov,mp4,m4a,3gp,3g2,mj2").status == "mismatch"  # an MP4 named .aac
    assert check_extension("a.aac", "aac").status == "match"  # raw ADTS
    assert check_extension("a.wav", "mp3").status == "mismatch"
    assert check_extension("a.xyz", "some_new_format").status == "unknown"
    assert check_extension("noextension", "wav").status == "mismatch"


def test_file_extension_edge_cases():
    assert file_extension(".wav") == ".wav"  # pathlib calls this a file with no suffix
    assert file_extension("a.tar.FLAC") == ".flac"
    assert file_extension("name.") == "" and file_extension("name") == ""
    assert file_extension("dir.d/name") == "" and file_extension("sub/dir/x.Mp3") == ".mp3"
    assert all(ext == ext.lower() and ext.startswith(".") for exts in FORMAT_EXTENSIONS.values() for ext in exts)


def test_mpeg_layer_2_and_webm_audio_files_are_not_flagged(tmp_path, media):
    mp2 = tmp_path / "broadcast.mp2"
    ffmpeg("-i", str(media["mono_s16"]), "-c:a", "mp2", str(mp2))
    env = probe_file(mp2)
    assert env.analysis.results.container.format_name == "mp3"  # FFprobe's name for all MPEG audio layers
    assert env.analysis.results.extension_check.status == "match" and "extension_mismatch" not in codes(env)
    weba = tmp_path / "clip.weba"
    ffmpeg("-i", str(media["mono_s16"]), "-c:a", "libopus", "-f", "webm", str(weba))
    assert probe_file(weba).analysis.results.extension_check.status == "match"


# --------------------------------------------------------------------------- #
# File names that are not valid UTF-8
# --------------------------------------------------------------------------- #


@pytest.fixture
def latin1_name(tmp_path, media):
    path = os.fsdecode(os.fsencode(tmp_path) + b"/caf\xe9 \xfcber.wav")
    try:
        shutil.copy(media["mono_s16"], path)
    except OSError:
        pytest.skip("this file system does not accept file names that are not valid UTF-8")
    return path


def test_non_utf8_file_name_is_probed_and_shown_visibly(latin1_name):
    env = probe_file(latin1_name)
    rep = env.analysis.results
    assert rep.file_name == "caf\\xe9 \\xfcber.wav" == env.source.file_name
    assert rep.audio_streams[0].codec_name == "pcm_s16le"
    assert rep.extension_check.status == "match"
    note = next(w for w in env.analysis.warnings if w.code == "file_name_not_utf8")
    assert "\\xe9" in note.message
    text = json.dumps(env.model_dump(mode="json"), ensure_ascii=False)
    text.encode("utf-8")  # the whole envelope can be written out
    assert env.model_dump_json().encode("utf-8")
    assert probe_file(latin1_name, compute_hash=False).source.file_id  # the fallback id works too


def test_non_utf8_name_of_an_unreadable_file_does_not_leak_its_path(tmp_path, media):
    path = os.fsdecode(os.fsencode(tmp_path) + b"/br\xf6ken.wav")
    try:
        shutil.copy(media["garbage"], path)
    except OSError:
        pytest.skip("this file system does not accept file names that are not valid UTF-8")
    with pytest.raises(ProbeError) as exc:
        probe_file(path)
    message = str(exc.value)
    message.encode("utf-8")
    assert str(tmp_path) not in message and "br\\xf6ken.wav" in message


@pytest.mark.parametrize(
    ("ext", "fmt", "codec_args"),
    [("ul", "mulaw", ("-c:a", "pcm_mulaw")), ("al", "alaw", ("-c:a", "pcm_alaw")), ("sw", "s16le", ("-ac", "2", "-ar", "48000"))],
)
def test_headerless_formats_are_reported_as_assumptions_not_facts(tmp_path, ext, fmt, codec_args):
    """A raw file stores no rate or channel count: what FFmpeg shows is its default, chosen from the extension."""
    path = tmp_path / f"raw.{ext}"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=8000:d=2", *codec_args, "-f", fmt, str(path))
    env = probe_file(path)
    issue = next(w for w in env.analysis.warnings if w.code == "headerless_format_assumed")
    assert issue.severity == "warning" and "44100 Hz" in issue.message and "extension" in issue.message
    assert env.analysis.results.audio_streams[0].sample_rate_hz == 44100  # the decode really uses it, so it is shown


def test_any_bytes_under_a_raw_extension_get_the_same_warning(tmp_path):
    path = tmp_path / "notes.ul"
    path.write_text("This is not audio. " * 200)
    assert "headerless_format_assumed" in codes(probe_file(path))


def test_files_with_a_header_do_not_get_the_headerless_warning(media):
    for key in ("mono_s16", "flac", "mp3"):
        assert "headerless_format_assumed" not in codes(probe_file(media[key]))


def test_wav_whose_header_declares_less_audio_than_it_holds_is_reported(tmp_path):
    import struct

    sr = 44100
    x = (np.sin(np.arange(sr) * 2 * np.pi * 440 / sr) * 8000).astype("<i2")
    frames = np.stack([x, x], 1).tobytes()

    def wav(declared, payload, extra=b""):
        fmt = struct.pack("<HHIIHH", 1, 2, sr, sr * 4, 4, 16)
        body = b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", declared) + payload + extra
        return b"RIFF" + struct.pack("<I", len(body)) + body

    lie = tmp_path / "lie.wav"
    lie.write_bytes(wav(len(frames) // 2, frames))
    issue = next(i for i in probe_file(lie).analysis.warnings if i.code == "undeclared_data")
    assert "88,200 bytes" in issue.message and "22,050 sample frames (0.500 s)" in issue.message
    # Ordinary things that follow the audio are not reported.
    healthy = {
        "plain.wav": wav(len(frames), frames),
        "list.wav": wav(len(frames), frames, b"LIST" + struct.pack("<I", 8) + b"INFOabcd"),
        "pad.wav": wav(len(frames), frames, b"\0"),
    }
    for name, data in healthy.items():
        (tmp_path / name).write_bytes(data)
    (tmp_path / "id3.wav").write_bytes(wav(len(frames), frames) + b"TAG" + bytes(125))  # after the RIFF end
    for name in [*healthy, "id3.wav"]:
        env = probe_file(tmp_path / name)
        assert "undeclared_data" not in [i.code for i in env.analysis.warnings + env.analysis.errors], name


@pytest.mark.parametrize("suffix", [".mkv", ".webm"])
def test_matroska_audio_that_starts_late_is_not_called_truncated(tmp_path, suffix):
    path = tmp_path / f"late{suffix}"
    video = ["-c:v", "mpeg4"] if suffix == ".mkv" else ["-c:v", "libvpx", "-b:v", "200k"]
    ffmpeg("-f", "lavfi", "-i", "color=c=blue:s=64x64:r=5:d=6", "-itsoffset", "2", "-f", "lavfi", "-i", "sine=f=440:d=4",
           "-map", "0:v", "-map", "1:a", *video, "-c:a", "libopus", str(path))
    env = probe_file(path)
    s = env.analysis.results.audio_streams[0]
    assert (s.start_time_seconds or 0) > 1.5  # the case under test: the track ends at 6 s, after 4 s of audio
    assert "declared_duration_mismatch" not in codes(env)
    assert "the header declares" not in (s.bitrate_note or "")


def test_a_cut_late_starting_matroska_track_quotes_what_the_header_declares(tmp_path):
    path = tmp_path / "late.mkv"
    ffmpeg("-f", "lavfi", "-i", "color=c=blue:s=64x64:r=5:d=6", "-itsoffset", "2", "-f", "lavfi", "-i", "sine=f=440:d=4",
           "-map", "0:v", "-map", "1:a", "-c:v", "mpeg4", "-c:a", "libopus", str(path))
    cut = tmp_path / "cut.mkv"
    cut.write_bytes(path.read_bytes()[:30000])
    env = probe_file(cut)
    s = env.analysis.results.audio_streams[0]
    issue = next(w for w in env.analysis.warnings if w.code == "declared_duration_mismatch")  # still detected
    assert f"declares a duration of {s.duration_seconds:.3f} s (the track's end time" in issue.message
    assert f"starts at {s.start_time_seconds:.3f} s" in issue.message
    assert f"{s.duration_seconds - s.start_time_seconds:.3f} s long" in issue.message
    assert f"the header declares {s.duration_seconds:.3f} s (the track's end time" in s.bitrate_note
