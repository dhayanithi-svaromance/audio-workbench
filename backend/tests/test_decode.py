import json
import subprocess
import threading
import time

import numpy as np
import pytest

from audio_workbench.decode import (
    BASE_BUCKET_FRAMES,
    Cancelled,
    DecodeError,
    DecodeStats,
    PeakAccumulator,
    compute_waveform,
    decode_audio,
    iter_decoded_chunks,
    plan_buckets,
    reduce_peaks,
)
from audio_workbench.hashing import sha256_file
from audio_workbench.probe import probe_file
from conftest import ffmpeg
from wavefiles import fmt_extensible, riff_wave
from wavutil import as_float, write_wav


def decode_all(path, **kwargs):
    stats = DecodeStats()
    chunks = list(iter_decoded_chunks(path, stats=stats, **kwargs))
    data = np.concatenate(chunks) if chunks else np.empty((0, stats.channels or 1), dtype=np.float32)
    return data, stats


def codes(wf):
    return {w.code for w in wf.analysis.warnings} | {e.code for e in wf.analysis.errors}


# ------------------------------------------------------------------ peak maths
def test_peak_accumulator_matches_reference_across_chunk_boundaries():
    rng = np.random.default_rng(0)
    for channels in (1, 2, 6):
        for spb in (1, 3, 97, 256, 5000, 70_000):
            data = rng.uniform(-1, 1, size=(100_003, channels)).astype(np.float32)
            acc = PeakAccumulator(channels, spb)
            mins, maxs, pos = [], [], 0
            while pos < len(data):
                size = int(rng.integers(1, 30_000))
                lo, hi = acc.add(data[pos:pos + size])
                mins.append(lo)
                maxs.append(hi)
                pos += size
            lo, hi = acc.finish()
            mins, maxs = np.concatenate([*mins, lo]), np.concatenate([*maxs, hi])
            n = -(-len(data) // spb)
            assert mins.shape == (n, channels)
            for i in (0, 1, n // 2, n - 2, n - 1):
                if 0 <= i < n:
                    block = data[i * spb:(i + 1) * spb]
                    np.testing.assert_array_equal(mins[i], block.min(axis=0))
                    np.testing.assert_array_equal(maxs[i], block.max(axis=0))
            assert acc.finish()[0].shape == (0, channels)  # nothing left over


def test_peak_accumulator_cost_does_not_grow_with_bucket_size():
    """A bucket much larger than a chunk used to re-copy the whole open bucket on every call."""
    chunk = np.zeros((65536, 2), dtype=np.float32)
    acc = PeakAccumulator(2, 10**9)
    start = time.perf_counter()
    for _ in range(400):
        acc.add(chunk)
    assert time.perf_counter() - start < 2.0
    lo, hi = acc.finish()
    assert lo.shape == (1, 2)


def test_reduce_peaks_and_plan_buckets():
    rng = np.random.default_rng(1)
    mins = rng.uniform(-1, 0, (1003, 3)).astype(np.float32)
    maxs = rng.uniform(0, 1, (1003, 3)).astype(np.float32)
    lo, hi = reduce_peaks(mins, maxs, 7)
    assert lo.shape == (144, 3)
    np.testing.assert_array_equal(lo[143], mins[1001:].min(axis=0))
    np.testing.assert_array_equal(hi[5], maxs[35:42].max(axis=0))
    assert reduce_peaks(mins, maxs, 1)[0] is mins

    assert plan_buckets(0, 48000, 4000) == (0, 12, 4000)
    assert plan_buckets(5, 5, 10) == (5, 1, 0)
    for _ in range(3000):
        n = int(rng.integers(1, 10**9))
        start = int(rng.integers(0, n))
        end = int(rng.integers(start + 1, n + 1))
        limit = int(rng.integers(1, 20001))
        first, spb, count = plan_buckets(start, end, limit)
        assert count <= limit and first % spb == 0 and first <= start
        assert first + count * spb >= end > first + (count - 1) * spb
        assert spb < BASE_BUCKET_FRAMES or spb % BASE_BUCKET_FRAMES == 0
    with pytest.raises(ValueError):
        plan_buckets(0, 10, 0)


# ---------------------------------------------------------------- basic decode
def test_wav_decodes_exact_frame_count_and_peaks(media):
    env = probe_file(media["mono_s16"])
    wf = compute_waveform(media["mono_s16"], env, target_buckets=100)
    r = wf.analysis.results
    assert r.decoded_frames == 2 * 44100 and r.sample_rate_hz == 44100 and r.channels == 1
    assert r.decoded_duration_seconds == pytest.approx(2.0)
    assert r.first_frame == 0 and r.samples_per_bucket % BASE_BUCKET_FRAMES == 0
    assert r.bucket_count == -(-88200 // r.samples_per_bucket) <= 100
    assert max(r.peaks[0].max) == pytest.approx(0.5, abs=1e-3)
    assert min(r.peaks[0].min) == pytest.approx(-0.5, abs=1e-3)
    assert r.sample_peak[0] == pytest.approx(0.5, abs=1e-4) and r.non_finite_samples == [0]
    assert r.reference_duration_source == "stream"
    assert not wf.analysis.warnings and not wf.analysis.errors
    assert wf.analysis.time_reference == "original_source_seconds"
    assert wf.analysis.preprocessing
    wf.model_dump_json()  # serialises


def test_stereo_has_per_channel_peaks(media):
    env = probe_file(media["stereo_s24"])
    r = compute_waveform(media["stereo_s24"], env, target_buckets=50).analysis.results
    assert r.channels == 2 and len(r.peaks) == 2 and r.decoded_frames == 2 * 48000


def test_mp3_encoder_padding_is_not_flagged(media):
    env = probe_file(media["mp3"])
    wf = compute_waveform(media["mp3"], env, target_buckets=50)
    assert wf.analysis.results.decoded_frames == 2 * 44100
    assert "duration_mismatch" not in codes(wf)


@pytest.mark.parametrize("rate", [8000, 11025, 12000, 16000, 22050])
def test_low_rate_mp3_padding_is_not_flagged(tmp_path, rate):
    """Encoder padding is a fixed number of coding frames, so it lasts longer at low sample rates."""
    path = tmp_path / f"low{rate}.mp3"
    ffmpeg("-f", "lavfi", "-i", f"sine=440:r={rate}:d=5", "-c:a", "libmp3lame", "-b:a", "32k", str(path))
    wf = compute_waveform(path, probe_file(path), target_buckets=50)
    assert wf.analysis.results.decoded_frames == 5 * rate
    assert "duration_mismatch" not in codes(wf), [w.message for w in wf.analysis.warnings]


def test_lossy_file_missing_a_second_is_still_flagged(tmp_path):
    path = tmp_path / "low.mp3"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=8000:d=10", "-c:a", "libmp3lame", "-b:a", "32k", "-write_xing", "1", str(path))
    cut = tmp_path / "cut.mp3"
    data = path.read_bytes()
    cut.write_bytes(data[: len(data) * 8 // 10])
    wf = compute_waveform(cut, probe_file(cut), target_buckets=50)
    assert {"duration_mismatch", "duration_estimate_differs"} & codes(wf)


@pytest.mark.parametrize("frames", [1, 2, 441])
def test_wave64_end_padding_is_a_note_not_a_decoder_warning(tmp_path, frames):
    """24-bit stereo frames are 6 bytes and Wave64 pads the data chunk to 8: FFmpeg reports the pad."""
    path = tmp_path / "pad.w64"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=44100", "-frames:a", str(frames), "-af", f"atrim=end_sample={frames}",
           "-ac", "2", "-c:a", "pcm_s24le", str(path))
    wf = compute_waveform(path, probe_file(path), target_buckets=50)
    assert wf.analysis.results.decoded_frames == frames
    assert "decoder_messages" not in codes(wf) and not wf.analysis.errors
    notes = [w for w in wf.analysis.warnings if w.code == "partial_final_frame"]
    if (frames * 6) % 8:
        assert len(notes) == 1 and notes[0].severity == "info"
    else:
        assert not notes


def test_truncated_file_is_reported(media):
    env = probe_file(media["truncated_flac"])
    wf = compute_waveform(media["truncated_flac"], env, target_buckets=50)
    assert "duration_mismatch" in codes(wf)
    mismatch = next(w for w in wf.analysis.warnings if w.code == "duration_mismatch")
    assert "missing" in mismatch.message
    assert wf.analysis.results.decoded_duration_seconds < 9.0


def test_silence(media):
    env = probe_file(media["silence"])
    r = compute_waveform(media["silence"], env, target_buckets=10).analysis.results
    assert r.decoded_frames == 44100
    assert max(r.peaks[0].max) == 0.0 and min(r.peaks[0].min) == 0.0 and r.sample_peak == [0.0]


def test_decode_does_not_modify_source(media):
    before = sha256_file(media["flac"])
    compute_waveform(media["flac"], probe_file(media["flac"]), target_buckets=10)
    assert sha256_file(media["flac"]) == before


def test_no_audio_stream_is_a_clear_error(tmp_path):
    image = tmp_path / "picture.png"
    ffmpeg("-f", "lavfi", "-i", "color=c=red:s=16x16:d=1", "-frames:v", "1", str(image))
    with pytest.raises(DecodeError) as err:
        compute_waveform(image, probe_file(image))
    assert err.value.code == "no_audio_stream"


# ------------------------------------------------- channel layouts (bit-exact)
LAYOUTS = {
    "mono": (1, 0x4), "stereo": (2, 0x3), "back_pair": (2, 0x30), "side_pair": (2, 0x600),
    "3.0": (3, 0x7), "2.1": (3, 0xB), "quad": (4, 0x33), "quad_side": (4, 0x603), "4.0": (4, 0x107),
    "5.0": (5, 0x37), "5.1": (6, 0x3F), "5.1_side": (6, 0x60F), "hexagonal": (6, 0x137),
    "6.1": (7, 0x70F), "7.0": (7, 0x637), "7.1": (8, 0x63F), "7.1_wide": (8, 0x6CF), "octagonal": (8, 0x737),
}


@pytest.mark.parametrize("name", sorted(LAYOUTS))
def test_declared_channel_layouts_decode_bit_exactly(tmp_path, name):
    """Forcing a channel count used to make FFmpeg remix every layout that is not its default."""
    channels, mask = LAYOUTS[name]
    rng = np.random.default_rng(channels * 1000 + mask)
    data = rng.integers(-32768, 32768, size=(4801, channels)).astype(np.int16)
    path = write_wav(tmp_path / f"{name}.wav", data, 48000, channel_mask=mask)
    decoded, stats = decode_all(path)
    assert stats.channels == channels and stats.sample_rate_hz == 48000 and stats.returncode == 0
    assert not stats.conversions and stats.trailing_bytes == 0
    np.testing.assert_array_equal(decoded, as_float(data))


@pytest.mark.parametrize("channels", [3, 4, 5, 6, 7, 8, 12, 32])
def test_undeclared_layouts_decode_bit_exactly(tmp_path, channels):
    rng = np.random.default_rng(channels)
    data = rng.integers(-32768, 32768, size=(2000, channels)).astype(np.int16)
    path = write_wav(tmp_path / "plain.wav", data, 44100)
    decoded, stats = decode_all(path)
    assert stats.channels == channels
    np.testing.assert_array_equal(decoded, as_float(data))


@pytest.mark.parametrize("layout,codec,ext", [("quad", "flac", "flac"), ("3.0", "flac", "flac"), ("quad", "libvorbis", "ogg")])
def test_multichannel_codecs_keep_every_channel(tmp_path, layout, codec, ext):
    """Each channel carries its own tone; none may come back silent or mixed."""
    n = {"quad": 4, "3.0": 3}[layout]
    inputs: list[str] = []
    for i in range(n):
        inputs += ["-f", "lavfi", "-i", f"sine=frequency={200 * 2**i}:sample_rate=48000:duration=1"]
    path = tmp_path / f"multi.{ext}"
    ffmpeg(*inputs, "-filter_complex", "".join(f"[{i}:a]" for i in range(n)) + f"join=inputs={n}:channel_layout={layout}[a]",
           "-map", "[a]", "-c:a", codec, str(path))
    env = probe_file(path)
    wf = compute_waveform(path, env, target_buckets=16)
    r = wf.analysis.results
    assert r.channels == n
    peaks = r.sample_peak
    assert min(peaks) > 0.05, peaks
    assert max(peaks) / min(peaks) < 1.3, peaks  # the same tone level in every channel
    assert "stream_parameters_changed" not in codes(wf)


def test_more_than_64_channels_is_refused_with_a_reason(tmp_path):
    data = np.zeros((100, 70), dtype=np.int16)
    path = write_wav(tmp_path / "many.wav", data, 48000)
    with pytest.raises(DecodeError) as err:
        compute_waveform(path, probe_file(path))
    assert err.value.code == "too_many_channels" and "70" in str(err.value)


# ------------------------------------------------------------ odd sample data
def test_non_finite_samples_are_counted_and_replaced(tmp_path):
    x = (0.1 * np.sin(2 * np.pi * 440 * np.arange(48000) / 48000)).astype(np.float32)
    stereo = np.stack([x, x], axis=1)
    stereo[5000, 0] = np.nan
    stereo[20000, 1] = np.inf
    stereo[20001, 1] = -np.inf
    path = write_wav(tmp_path / "nan.wav", stereo, 48000)
    env = probe_file(path)
    chunks: list[np.ndarray] = []
    result = decode_audio(path, env, on_chunk=chunks.append)
    assert result.non_finite_samples == [1, 2] and result.first_non_finite_frame == 5000
    data = np.concatenate(chunks)
    assert np.isfinite(data).all() and data[5000, 0] == 0.0 and data[20000, 1] == 0.0
    assert result.sample_peak == pytest.approx([0.1, 0.1], abs=1e-6)

    wf = compute_waveform(path, env, target_buckets=16)
    warning = next(w for w in wf.analysis.warnings if w.code == "non_finite_samples")
    assert "3 sample(s)" in warning.message and "frame 5000" in warning.message
    import json
    json.dumps(wf.model_dump(mode="json"), allow_nan=False)  # no NaN/Inf can reach the JSON
    assert any("replaced by 0.0" in p for p in wf.analysis.preprocessing)


def test_over_full_scale_is_reported_not_hidden(tmp_path):
    x = (2.0 * np.sin(2 * np.pi * 100 * np.arange(48000) / 48000)).astype(np.float32)
    path = write_wav(tmp_path / "hot.wav", x.reshape(-1, 1), 48000)
    wf = compute_waveform(path, probe_file(path), target_buckets=16)
    r = wf.analysis.results
    assert r.sample_peak[0] == pytest.approx(2.0, abs=1e-3)
    assert max(r.peaks[0].max) == pytest.approx(2.0, abs=1e-3)  # not clamped
    note = next(w for w in wf.analysis.warnings if w.code == "over_full_scale")
    assert "+6.02 dBFS" in note.message and note.severity == "info"


def test_negative_zero_never_appears(tmp_path):
    x = np.zeros((1000, 1), dtype=np.float32)
    x[10, 0] = -4e-6
    path = write_wav(tmp_path / "tiny.wav", x, 48000)
    wf = compute_waveform(path, probe_file(path), target_buckets=16)
    assert "-0.0" not in wf.model_dump_json()


# -------------------------------------------------- format changes mid-stream
def test_mid_stream_sample_rate_change_is_disclosed(tmp_path):
    a, b = tmp_path / "a.mp3", tmp_path / "b.mp3"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=44100:d=2", "-ac", "2", "-c:a", "libmp3lame", "-b:a", "128k", str(a))
    ffmpeg("-f", "lavfi", "-i", "sine=880:r=48000:d=2", "-ac", "2", "-c:a", "libmp3lame", "-b:a", "128k", str(b))
    joined = tmp_path / "joined.mp3"
    joined.write_bytes(a.read_bytes() + b.read_bytes())
    wf = compute_waveform(joined, probe_file(joined), target_buckets=16)
    assert "stream_parameters_changed" in codes(wf)
    assert any("48000 Hz" in p and "44100 Hz" in p for p in wf.analysis.preprocessing)
    assert wf.analysis.results.sample_rate_hz == 44100


# ------------------------------------------------------------ bounded results
def test_bucket_count_is_bounded_without_a_container_duration(tmp_path, media):
    """A FLAC written to a pipe has no duration; the requested limit must still hold."""
    piped = tmp_path / "piped.flac"
    with open(piped, "wb") as out:
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=440:r=44100:d=30", "-c:a", "flac", "-f", "flac", "-"],
            stdout=out, check=True,
        )
    env = probe_file(piped)
    for target in (16, 100, 4000):
        r = compute_waveform(piped, env, target_buckets=target).analysis.results
        assert r.decoded_frames == 30 * 44100
        assert 0 < r.bucket_count <= target
        assert r.bucket_count == -(-r.decoded_frames // r.samples_per_bucket)
    with pytest.raises(ValueError):
        compute_waveform(piped, env, target_buckets=0)


def test_decoder_message_count_is_the_real_count(tmp_path, media):
    """Damage many frames; the report must give the true number, not the size of the kept sample."""
    src = tmp_path / "long.mp3"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=44100:d=60", "-c:a", "libmp3lame", "-b:a", "64k", str(src))
    data = bytearray(src.read_bytes())
    for pos in range(2000, len(data) - 100, 1500):
        data[pos:pos + 40] = b"\x00" * 40
    damaged = tmp_path / "damaged.mp3"
    damaged.write_bytes(bytes(data))
    stats = DecodeStats()
    for _ in iter_decoded_chunks(damaged, stats=stats):
        pass
    assert stats.message_count > 50 and len(stats.messages) == 50
    assert all(" @ 0x" not in m and str(tmp_path) not in m for m in stats.messages)
    wf = compute_waveform(damaged, probe_file(damaged), target_buckets=16)
    message = next(w for w in wf.analysis.warnings if w.code == "decoder_messages").message
    assert f"{stats.message_count} error message(s)" in message


# ------------------------------------------------------ cancel, timeout, misc
def test_decode_can_be_cancelled(media):
    stats = DecodeStats()
    calls = {"n": 0}

    def cancel_after_first() -> bool:
        calls["n"] += 1
        return calls["n"] > 1

    with pytest.raises(Cancelled):
        for _ in iter_decoded_chunks(media["stereo_s24"], stats=stats, chunk_frames=1024, should_cancel=cancel_after_first):
            pass
    assert stats.decoded_frames == 1024


def test_killing_the_process_unblocks_the_reader(tmp_path):
    """Cancel must work even when the decoder is busy: the job layer kills the process."""
    src = tmp_path / "long.flac"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=48000:d=600", "-c:a", "flac", str(src))
    stats = DecodeStats()
    procs: list[subprocess.Popen] = []
    seen = 0
    for chunk in iter_decoded_chunks(src, stats=stats, on_process=procs.append):
        seen += 1
        if seen == 2:
            threading.Timer(0.0, procs[0].kill).start()
    assert stats.returncode not in (0, None)
    assert stats.decoded_frames < 600 * 48000


def test_timeout_is_reported_as_a_timeout(tmp_path):
    src = tmp_path / "long.flac"
    ffmpeg("-f", "lavfi", "-i", "anoisesrc=r=96000:d=1200", "-ac", "2", "-c:a", "flac", str(src))
    with pytest.raises(DecodeError) as err:
        compute_waveform(src, probe_file(src), timeout_seconds=0.05)
    assert err.value.code == "decode_timeout" and "time limit" in str(err.value)


def test_decoder_pipes_are_closed(media, recwarn):
    import gc
    import warnings
    warnings.simplefilter("always", ResourceWarning)
    compute_waveform(media["mono_s16"], probe_file(media["mono_s16"]), target_buckets=16)
    gc.collect()
    assert not [w for w in recwarn if issubclass(w.category, ResourceWarning)]


def test_messages_use_the_display_name_not_the_stored_path(tmp_path, media):
    stats = DecodeStats()
    for _ in iter_decoded_chunks(media["truncated_flac"], stats=stats, label="my take.flac"):
        pass
    assert all(str(media["truncated_flac"].parent) not in m for m in stats.messages)


def test_decoder_uses_the_probes_correction_for_misread_wav_headers(tmp_path):
    """24 valid bits in 32-bit integers: FFmpeg 6 takes the header for float and decodes noise."""
    rng = np.random.default_rng(7)
    samples = (rng.integers(-(2**23), 2**23, size=(4800, 2), dtype=np.int64) << 8).astype("<i4")
    path = tmp_path / "ext24in32.wav"
    path.write_bytes(riff_wave(fmt_extensible(2, 48000, 32, 24, mask=3), samples.tobytes()))
    env = probe_file(path)
    stream = env.analysis.results.audio_streams[0]
    assert stream.decoder_override == "pcm_s32le"
    data, stats = decode_all(path, stream_index=stream.index, decoder_override=stream.decoder_override)
    assert np.array_equal(data, (samples.astype(np.float64) / 2**31).astype(np.float32))
    wf = compute_waveform(path, env, target_buckets=50)
    assert wf.analysis.results.decoded_frames == 4800 and "duration_mismatch" not in codes(wf)
    assert max(wf.analysis.results.sample_peak) <= 1.0


@pytest.mark.parametrize("name", ["list.m3u8", "script.ffconcat"])
def test_decoder_refuses_playlists_and_scripts_like_the_probe(tmp_path, media, name):
    """The decoder opens files with the same allow-list as the probe: nothing a file points to is read."""
    target = media["mono_s16"]
    path = tmp_path / name
    if name.endswith("m3u8"):
        path.write_text(f"#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:2,\n{target}\n#EXT-X-ENDLIST\n")
    else:
        path.write_text(f"ffconcat version 1.0\nfile '{target}'\n")
    data, stats = decode_all(path)
    assert data.shape[0] == 0 and stats.returncode != 0
    assert all(str(target) not in m and str(tmp_path) not in m for m in stats.messages)
    assert len(" ".join(stats.messages)) < 2000  # the allow-list itself is not dumped into the message


# ------------------------------------------------ durations that are not declared
@pytest.mark.parametrize("ext,codec", [("mka", "flac"), ("mka", "pcm_s16le"), ("webm", "libopus")])
def test_matroska_audio_starting_late_is_not_called_truncated(tmp_path, ext, codec):
    """Matroska gives a track's end time; a stream that starts at 0.75 s is still complete."""
    path = tmp_path / f"late.{ext}"
    ffmpeg("-itsoffset", "0.75", "-f", "lavfi", "-i", "sine=440:r=48000:d=2", "-c:a", codec, str(path))
    env = probe_file(path)
    wf = compute_waveform(path, env, target_buckets=50)
    assert "duration_mismatch" not in codes(wf), [w.message for w in wf.analysis.warnings]
    assert wf.analysis.results.decoded_duration_seconds == pytest.approx(2.0, abs=0.03)


def test_matroska_file_cut_short_is_still_flagged(tmp_path):
    full = tmp_path / "full.mka"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=48000:d=4", "-c:a", "pcm_s16le", str(full))
    cut = tmp_path / "cut.mka"
    data = full.read_bytes()
    cut.write_bytes(data[: len(data) // 2])
    env = probe_file(cut)
    wf = compute_waveform(cut, env, target_buckets=50)
    if env.analysis.results.audio_streams[0].duration_seconds:  # the length is declared in the header
        assert "duration_mismatch" in codes(wf)


@pytest.mark.parametrize("fmt,ext", [("mpegts", "ts"), ("ogg", "ogg")])
def test_durations_from_timestamps_are_not_treated_as_declared(tmp_path, fmt, ext):
    """MPEG-TS and Ogg have no length field: a difference is an estimate, never a 'header' claim."""
    path = tmp_path / f"a.{ext}"
    codec = "aac" if fmt == "mpegts" else "libvorbis"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=48000:d=3", "-c:a", codec, "-f", fmt, str(path))
    result = decode_audio(path, probe_file(path))
    assert result.reference_is_estimate
    wf = compute_waveform(path, probe_file(path), target_buckets=50)
    assert "duration_mismatch" not in codes(wf)
    for w in wf.analysis.warnings:
        assert "header declares" not in w.message and "from the bitrate" not in w.message


def test_chained_ogg_is_not_said_to_hold_more_than_its_header_declares(tmp_path):
    a, b = tmp_path / "a.ogg", tmp_path / "b.ogg"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=44100:d=2", "-c:a", "libvorbis", str(a))
    ffmpeg("-f", "lavfi", "-i", "sine=660:r=44100:d=3", "-c:a", "libvorbis", str(b))
    chained = tmp_path / "chained.ogg"
    chained.write_bytes(a.read_bytes() + b.read_bytes())
    wf = compute_waveform(chained, probe_file(chained), target_buckets=50)
    assert "duration_mismatch" not in codes(wf)


# --------------------------------------------------- what an odd ending means
def test_wav_cut_inside_a_frame_is_not_told_it_ends_normally(tmp_path):
    full = tmp_path / "full.wav"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=44100:d=1", "-ac", "2", "-c:a", "pcm_s24le", str(full))
    cut = tmp_path / "cut.wav"
    cut.write_bytes(full.read_bytes()[:-1003])  # 1003 is not a multiple of the 6-byte frame
    wf = compute_waveform(cut, probe_file(cut), target_buckets=50)
    for w in wf.analysis.warnings:
        assert "Wave64" not in w.message and "normally end" not in w.message and "carry no audio" not in w.message


def test_64_bit_float_beyond_32_bit_range_is_not_called_nan_or_infinity(tmp_path):
    import struct
    x = np.full(4800, 0.25)
    x[100] = 1e300  # finite in the file, but beyond what 32-bit float can hold
    fmt = struct.pack("<HHIIHH", 3, 1, 48000, 48000 * 8, 8, 64)
    data = x.astype("<f8").tobytes()
    body = b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(data)) + data
    path = tmp_path / "f64.wav"
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    wf = compute_waveform(path, probe_file(path), target_buckets=16)
    warning = next(w for w in wf.analysis.warnings if w.code == "non_finite_samples")
    assert "beyond ±3.4e38" in warning.message and "64-bit" in warning.message
    assert "are not finite numbers (NaN or infinity;" not in warning.message


def _long_flac(tmp_path):
    path = tmp_path / "long.flac"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=48000:d=120", "-ac", "2", "-c:a", "flac", str(path))
    return path


def test_a_decoder_killed_from_outside_is_a_failure_not_a_short_file(tmp_path):
    """A kill that is not a cancel must not turn into a cached, 'truncated' decode."""
    import signal

    def kill_soon(proc):
        threading.Timer(0.05, proc.send_signal, args=(signal.SIGKILL,)).start()

    path = _long_flac(tmp_path)
    with pytest.raises(DecodeError) as err:
        decode_audio(path, probe_file(path), on_process=kill_soon, on_chunk=lambda c: time.sleep(0.02))
    assert err.value.code == "decoder_killed" and "not a fault of the file" in str(err.value)


def test_a_cancel_that_kills_the_decoder_is_still_a_cancel(tmp_path):
    path = _long_flac(tmp_path)
    cancelled = threading.Event()

    def kill_soon(proc):
        def stop():
            cancelled.set()
            proc.kill()
        threading.Timer(0.05, stop).start()

    with pytest.raises(Cancelled):
        decode_audio(path, probe_file(path), on_process=kill_soon, should_cancel=cancelled.is_set,
                     on_chunk=lambda c: time.sleep(0.02))


def test_channel_extremes_matches_axis0_reduction() -> None:
    from audio_workbench.decode import _channel_extremes

    rng = np.random.default_rng(7)
    for channels in (1, 2, 6):
        chunk = rng.standard_normal((4097, channels)).astype(np.float32)
        chunk[5, 0] = -0.0
        lo, hi = _channel_extremes(chunk)
        np.testing.assert_array_equal(lo, chunk.min(axis=0))
        np.testing.assert_array_equal(hi, chunk.max(axis=0))
        assert lo.dtype == hi.dtype == np.float32
    special = np.array([[np.nan, 1.0], [0.5, np.inf], [-np.inf, 2.0]], dtype=np.float32)
    lo, hi = _channel_extremes(special)
    np.testing.assert_array_equal(lo, special.min(axis=0))
    np.testing.assert_array_equal(hi, special.max(axis=0))
    empty_ok = np.zeros((1, 3), dtype=np.float32)
    np.testing.assert_array_equal(_channel_extremes(empty_ok)[0], np.zeros(3, dtype=np.float32))


def test_round_peaks_vectorised_equals_python_round() -> None:
    from audio_workbench.decode import PEAK_DECIMALS, round_peaks

    rng = np.random.default_rng(11)
    bits = rng.integers(0, 2**32, size=400_000, dtype=np.uint64).astype(np.uint32)
    values = bits.view(np.float32)
    values = values[np.isfinite(values)]
    ties = (rng.integers(-400_000, 400_000, size=50_000) + 0.5) / 10**PEAK_DECIMALS
    extra = np.array([0.0, -0.0, 1e-45, -1e-45, 3.4028235e38, -3.4028235e38, 0.000005, -0.000015],
                     dtype=np.float32)
    for column in (values, ties.astype(np.float32), extra, np.linspace(-4, 4, 100_001, dtype=np.float32)):
        expected = [round(float(v), PEAK_DECIMALS) + 0.0 for v in column]
        got = round_peaks(column)
        assert got == expected
        assert json.dumps(got) == json.dumps(expected)
    assert round_peaks(np.array([-0.0], dtype=np.float32)) == [0.0]
    assert str(round_peaks(np.array([-0.0], dtype=np.float32))[0]) == "0.0"


def test_reduce_peaks_matches_reference() -> None:
    from audio_workbench.decode import reduce_peaks

    rng = np.random.default_rng(5)
    for rows, channels, factor in ((1000, 2, 7), (999, 1, 10), (64, 6, 64), (5, 2, 9), (85 * 40 + 3, 2, 85)):
        mins = rng.standard_normal((rows, channels)).astype(np.float32)
        maxs = mins + np.float32(1)
        lo, hi = reduce_peaks(mins, maxs, factor)
        groups = range(0, rows, factor)
        ref_lo = np.stack([mins[g:g + factor].min(axis=0) for g in groups])
        ref_hi = np.stack([maxs[g:g + factor].max(axis=0) for g in groups])
        np.testing.assert_array_equal(lo, ref_lo)
        np.testing.assert_array_equal(hi, ref_hi)
        assert lo.dtype == np.float32 and lo.flags.c_contiguous and hi.flags.c_contiguous
