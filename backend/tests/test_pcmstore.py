import numpy as np
import pytest

from audio_workbench.decode import BASE_BUCKET_FRAMES, PeakAccumulator
from audio_workbench.pcmstore import DiskGuard, PcmWriter, StoreError

GUARD = DiskGuard(min_free_bytes=0, max_file_bytes=1 << 40)


def build(tmp_path, data: np.ndarray, guard: DiskGuard = GUARD):
    writer = PcmWriter(tmp_path, "job1", guard)
    writer.begin(48000, data.shape[1])
    acc = PeakAccumulator(data.shape[1], BASE_BUCKET_FRAMES)
    for pos in range(0, len(data), 10_000):
        chunk = data[pos:pos + 10_000]
        writer.write_chunk(chunk)
        lo, hi = acc.add(chunk)
        if lo.shape[0]:
            writer.write_peaks(lo, hi)
    lo, hi = acc.finish()
    if lo.shape[0]:
        writer.write_peaks(lo, hi)
    return writer.commit()


def test_round_trip_and_exact_waveform_at_every_zoom(tmp_path):
    rng = np.random.default_rng(0)
    data = rng.uniform(-1, 1, size=(123_457, 3)).astype(np.float32)
    store = build(tmp_path, data)
    assert store.frames == len(data) and store.channels == 3
    assert store.base_buckets == -(-len(data) // BASE_BUCKET_FRAMES)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["pcm.f32", "peaks.f32"]
    assert (tmp_path / "pcm.f32").stat().st_size + (tmp_path / "peaks.f32").stat().st_size == store.byte_size
    np.testing.assert_array_equal(store.read_frames(0, len(data)), data)
    np.testing.assert_array_equal(store.read_frames(1000, 1010), data[1000:1010])
    assert store.read_frames(len(data) + 5, len(data) + 9).shape == (0, 3)
    assert store.read_frames(-10, 3).shape == (3, 3)

    for _ in range(300):
        a = int(rng.integers(0, len(data)))
        b = int(rng.integers(a + 1, len(data) + 1))
        limit = int(rng.integers(1, 5000))
        first, spb, mins, maxs, level = store.waveform(a, b, limit)
        assert mins.shape[0] <= limit and first <= a and first + mins.shape[0] * spb >= b
        assert level == ("base_peaks" if spb >= BASE_BUCKET_FRAMES else "samples")
        for i in {0, mins.shape[0] // 2, mins.shape[0] - 1}:
            block = data[first + i * spb: first + (i + 1) * spb]
            np.testing.assert_array_equal(mins[i], block.min(axis=0))
            np.testing.assert_array_equal(maxs[i], block.max(axis=0))
    first, spb, mins, maxs, level = store.waveform(500, 500, 100)
    assert mins.shape == (0, 3) and level == "none"
    # One sample per bucket when zoomed all the way in.
    first, spb, mins, maxs, _ = store.waveform(1000, 1100, 4000)
    assert (first, spb) == (1000, 1)
    np.testing.assert_array_equal(mins, data[1000:1100])
    np.testing.assert_array_equal(maxs, data[1000:1100])
    store.delete()
    assert not list(tmp_path.iterdir())


def test_limits_and_cleanup(tmp_path):
    data = np.zeros((50_000, 2), dtype=np.float32)
    writer = PcmWriter(tmp_path, "j", DiskGuard(min_free_bytes=0, max_file_bytes=100_000))
    writer.begin(48000, 2)
    writer.write_chunk(data[:10_000])
    with pytest.raises(StoreError) as err:
        writer.write_chunk(data[:10_000])
    assert err.value.code == "pcm_too_large"
    writer.abort()
    assert not list(tmp_path.iterdir())

    writer = PcmWriter(tmp_path, "j", DiskGuard(min_free_bytes=1 << 60, max_file_bytes=1 << 40))
    with pytest.raises(StoreError) as err:
        writer.begin(48000, 2)
    assert err.value.code == "workspace_full" and str(tmp_path) not in str(err.value)
    writer.abort()
    assert not list(tmp_path.iterdir())


def test_empty_stream_publishes_an_empty_cache(tmp_path):
    store = PcmWriter(tmp_path, "j", GUARD).commit()
    assert store.frames == 0 and store.base_buckets == 0
    assert store.waveform(0, 0, 100)[2].shape[0] == 0


def test_truncated_cache_is_detected(tmp_path):
    data = np.ones((5000, 1), dtype=np.float32)
    store = build(tmp_path, data)
    with open(store.pcm_path, "r+b") as f:
        f.truncate(100)
    with pytest.raises(StoreError) as err:
        store.read_frames(0, 5000)
    assert err.value.code == "cache_unreadable"


def test_fine_waveform_is_read_in_bounded_blocks_with_identical_results(tmp_path, monkeypatch):
    import audio_workbench.pcmstore as pcmstore

    rng = np.random.default_rng(3)
    x = rng.standard_normal((50_000, 3)).astype(np.float32)
    store = build(tmp_path, x)
    whole = store.waveform(1_234, 48_765, 20_000)
    reads = []
    real_read = store.read_frames

    def counting(start, stop):
        reads.append(stop - start)
        return real_read(start, stop)

    monkeypatch.setattr(pcmstore, "DIRECT_BLOCK_BYTES", 4 * 3 * 1000)  # 1,000 frames of 3 channels
    monkeypatch.setattr(type(store), "read_frames", lambda self, start, stop: counting(start, stop))
    blocked = store.waveform(1_234, 48_765, 20_000)
    assert blocked[0] == whole[0] and blocked[1] == whole[1] and blocked[4] == "samples"
    assert np.array_equal(blocked[2], whole[2]) and np.array_equal(blocked[3], whole[3])
    assert len(reads) > 40 and max(reads) <= 1000

