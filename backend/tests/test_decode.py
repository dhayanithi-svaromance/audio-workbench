import numpy as np
import pytest

from audio_workbench.decode import (
    Cancelled,
    DecodeStats,
    PeakAccumulator,
    compute_waveform,
    iter_decoded_chunks,
    samples_per_bucket_for,
)
from audio_workbench.hashing import sha256_file
from audio_workbench.probe import probe_file


def test_peak_accumulator_matches_reference_across_chunk_boundaries():
    rng = np.random.default_rng(0)
    data = rng.uniform(-1, 1, size=(10_007, 2)).astype(np.float32)
    spb = 97
    acc = PeakAccumulator(2, spb)
    pos = 0
    for size in [1, 50, 333, 4096, 13, 5000, 514]:  # irregular chunks
        acc.add(data[pos : pos + size])
        pos += size
    assert pos == len(data)
    mins, maxs = acc.finish()
    n = int(np.ceil(len(data) / spb))
    assert mins.shape == (n, 2)
    for i in range(n):
        block = data[i * spb : (i + 1) * spb]
        np.testing.assert_array_equal(mins[i], block.min(axis=0))
        np.testing.assert_array_equal(maxs[i], block.max(axis=0))


def test_samples_per_bucket():
    assert samples_per_bucket_for(2.0, 44100, 4000) == 23  # ceil(88200 / 4000)
    assert samples_per_bucket_for(None, 44100, 4000) == 1024
    with pytest.raises(ValueError):
        samples_per_bucket_for(1.0, 44100, 0)


def test_wav_decodes_exact_frame_count_and_peaks(media):
    env = probe_file(media["mono_s16"])
    wf = compute_waveform(media["mono_s16"], env, target_buckets=100)
    r = wf.analysis.results
    assert r.decoded_frames == 2 * 44100
    assert r.decoded_duration_seconds == pytest.approx(2.0)
    assert r.bucket_count == int(np.ceil(88200 / r.samples_per_bucket))
    assert max(r.peaks[0].max) == pytest.approx(0.5, abs=1e-3)  # amplitude 0.5 sine
    assert min(r.peaks[0].min) == pytest.approx(-0.5, abs=1e-3)
    assert not wf.analysis.warnings and not wf.analysis.errors
    assert wf.analysis.time_reference == "original_source_seconds"
    assert wf.analysis.preprocessing  # decode settings are disclosed


def test_stereo_has_per_channel_peaks(media):
    env = probe_file(media["stereo_s24"])
    r = compute_waveform(media["stereo_s24"], env, target_buckets=50).analysis.results
    assert r.channels == 2 and len(r.peaks) == 2
    assert r.decoded_frames == 2 * 48000


def test_mp3_encoder_padding_is_not_flagged(media):
    env = probe_file(media["mp3"])
    wf = compute_waveform(media["mp3"], env, target_buckets=50)
    assert wf.analysis.results.decoded_frames == 2 * 44100  # FFmpeg trims encoder delay/padding
    assert "duration_mismatch" not in {w.code for w in wf.analysis.warnings}


def test_truncated_file_is_reported(media):
    env = probe_file(media["truncated_flac"])
    wf = compute_waveform(media["truncated_flac"], env, target_buckets=50)
    codes = {w.code for w in wf.analysis.warnings} | {e.code for e in wf.analysis.errors}
    assert "duration_mismatch" in codes
    assert wf.analysis.results.decoded_duration_seconds < 9.0


def test_silence(media):
    env = probe_file(media["silence"])
    r = compute_waveform(media["silence"], env, target_buckets=10).analysis.results
    assert r.decoded_frames == 44100
    assert max(r.peaks[0].max) == 0.0 and min(r.peaks[0].min) == 0.0


def test_decode_does_not_modify_source(media):
    before = sha256_file(media["flac"])
    compute_waveform(media["flac"], probe_file(media["flac"]), target_buckets=10)
    assert sha256_file(media["flac"]) == before


def test_decode_can_be_cancelled(media):
    stats = DecodeStats()
    calls = {"n": 0}

    def cancel_after_first() -> bool:
        calls["n"] += 1
        return calls["n"] > 1

    with pytest.raises(Cancelled):
        for _ in iter_decoded_chunks(
            media["stereo_s24"], sample_rate_hz=48000, channels=2, stats=stats,
            chunk_frames=1024, should_cancel=cancel_after_first,
        ):
            pass
    assert stats.decoded_frames == 1024
