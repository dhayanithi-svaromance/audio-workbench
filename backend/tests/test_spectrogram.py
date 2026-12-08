"""Known-answer tests for the spectrogram engine (pure NumPy; no FFmpeg needed).

Conventions under test: periodic Hann window, hop N/4, frame k centred on hop k with zero
padding, P = c*|X|^2*16/N^2 (c = 1/4 at DC and Nyquist), code = clip(rint(16*log10 P) + 241, 0, 255).
"""

from __future__ import annotations

import warnings

import numpy as np
import pytest

from audio_workbench.pcmstore import DiskGuard, StoreError
from audio_workbench.spectrogram import (
    CODE_ZERO_DBFS,
    DB_PER_CODE,
    SpectrogramCancelled,
    build_spectrogram,
    code_to_dbfs,
    compute_levels,
    default_n_fft,
    frame_start,
    hann_periodic,
    level_columns,
    plan_tile,
    power_to_codes,
    pyramid_bytes,
    row_bins,
    scaled_window,
    stft_power,
)

SR, N, HOP = 48000, 2048, 512
GUARD = DiskGuard(min_free_bytes=0, max_file_bytes=1 << 40)


def reader(x: np.ndarray):
    data = x.astype(np.float32).reshape(len(x), -1)
    return lambda a, b: data[a:b]


def codes_of(x: np.ndarray, n_fft: int = N, channels=(0,)) -> np.ndarray:
    out: list[np.ndarray] = []
    compute_levels(reader(x), total_frames=len(x), n_fft=n_fft, channels=channels, on_columns=out.append)
    return np.concatenate(out)


def power_of(x: np.ndarray, n_fft: int = N) -> np.ndarray:
    """Unquantised float64 reference, written independently of the production path."""
    hop = n_fft // 4
    frames = -(-len(x) // hop)
    w = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n_fft) / n_fft)
    out = np.empty((frames, n_fft // 2 + 1))
    xp = np.concatenate([np.zeros(n_fft), x.astype(np.float32).astype(np.float64), np.zeros(2 * n_fft)])
    for k in range(frames):
        s = k * hop + hop // 2 - n_fft // 2 + n_fft
        spec = np.fft.rfft(xp[s:s + n_fft] * w)
        p = (spec.real**2 + spec.imag**2) * 16 / n_fft**2
        p[0] *= 0.25
        p[-1] *= 0.25
        out[k] = p
    return out


def db(p: np.ndarray | float) -> np.ndarray:
    with np.errstate(divide="ignore"):
        return 10 * np.log10(p)


t48 = np.arange(48000)


def test_frame_geometry():
    assert frame_start(0, N) == -768 and frame_start(2, N) == 256
    assert np.allclose(hann_periodic(8), 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(8) / 8))
    assert hann_periodic(N)[0] == 0.0 and hann_periodic(N)[N // 2] == 1.0


def test_t1_bin_centre_sine_reads_zero_dbfs():
    x = np.cos(2 * np.pi * 3000 * t48 / SR)  # exactly bin 128
    c, p = codes_of(x), power_of(x)
    assert c.shape == (94, 1025)
    assert np.all(c[2:92, 128] == 241)
    assert np.all(c[2:92, 127] == 231) and np.all(c[2:92, 129] == 231)
    assert np.allclose(db(p[2:92, 128]), 0.0, atol=1e-3)
    assert np.allclose(db(p[2:92, 127]), -6.0206, atol=1e-3)
    rest = np.delete(c[2:92], [127, 128, 129], axis=1)
    assert rest.max() == 0
    # Partial windows at the edges read low, by a known amount.
    for frame, level, code in ((0, -2.634, 237), (1, -0.108, 241), (92, -0.361, 240), (93, -4.118, 234)):
        assert abs(db(p[frame, 128]) - level) < 0.01
        assert c[frame, 128] == code


def test_t2_scalloping_between_bins():
    x = np.cos(2 * np.pi * 3011.71875 * t48 / SR)  # bin 128.5
    c, p = codes_of(x), power_of(x)
    assert abs(db(p[50, 128]) + 1.4236) < 1e-3 and abs(db(p[50, 129]) + 1.4236) < 1e-3
    assert c[50, 128] == 239 and c[50, 129] == 239
    assert abs(db(p[50, 127]) + 15.403) < 0.01 and c[50, 127] == 216 and c[50, 130] == 216


def test_t3_dc_is_not_doubled():
    c = codes_of(np.full(48000, 0.5))
    assert c[50, 0] == 231 and c[50, 1] == 231 and c[50, 2] == 0


def test_t4_nyquist_is_not_doubled():
    c = codes_of(0.5 * (-1.0) ** t48)
    assert c[50, 1024] == 231 and c[50, 1023] == 231 and c[50, 1022] == 0


def test_t5_impulse_lands_in_the_right_column():
    x = np.zeros(48000)
    x[5376] = 1.0  # centre of hop 10 = samples [5120, 5632)
    c, p = codes_of(x), power_of(x)
    assert np.all(c[10, 1:1024] == 154) and c[10, 0] == 145 and c[10, 1024] == 145
    assert np.allclose(db(p[10, 1:1024]), -54.1854, atol=1e-3)
    for k in (9, 11):
        assert np.all(c[k, 1:1024] == 145) and c[k, 0] == 135 and c[k, 1024] == 135
    lit = np.flatnonzero(c.max(axis=1))
    assert lit.tolist() == [9, 10, 11]


@pytest.fixture(scope="module")
def noise() -> np.ndarray:
    return (np.random.default_rng(1).standard_normal(48000 * 60) * np.sqrt(0.5 * 10**-2)).astype(np.float32)


@pytest.mark.parametrize("n_fft,expected", [(512, -42.33), (2048, -48.35), (8192, -54.37)])
def test_t6_noise_level_depends_on_n_fft(noise, n_fft, expected):
    x = noise[: 48000 * 20]
    hop = n_fft // 4
    w = scaled_window(n_fft)
    frames = -(-len(x) // hop)
    padded = np.zeros(frame_start(frames - 1, n_fft) + n_fft - frame_start(0, n_fft), dtype=np.float32)
    padded[-frame_start(0, n_fft):-frame_start(0, n_fft) + len(x)] = x
    p = stft_power(padded, n_fft, w)
    mean = 10 * np.log10(p[4:-4, 2:n_fft // 2 - 1].astype(np.float64).mean())
    assert abs(mean - expected) < 0.1


def test_t7_peak_hold_bias_of_zoomed_out_views(noise):
    c = codes_of(noise[: 48000 * 40]).astype(np.float64)
    interior = c[4:-4, 2:1023]
    mean_level = -48.35
    k = (interior.shape[0] // 64) * 64
    held = interior[:k].reshape(-1, 64, interior.shape[1]).max(axis=1)
    bias = np.median((held - CODE_ZERO_DBFS) * DB_PER_CODE) - mean_level
    assert abs(bias - 6.4) < 0.4


def test_t8_two_tones_100_db_apart():
    t = t48
    x = np.cos(2 * np.pi * 100 * t / N + 0.3) + 1e-5 * np.cos(2 * np.pi * 200 * t / N + 1.1)
    c, p = codes_of(x), power_of(x)
    assert c[50, 100] == 241 and c[50, 150] == 0
    assert abs(db(p[50, 200]) + 100.0) < 0.02 and c[50, 200] == 81
    assert c[50, 199] == 71 and c[50, 201] == 71


def test_t9_quantiser_and_decode():
    # The boundary between code 0 and code 1 is 10**-15.03125 (-150.3 dBFS), to float32 precision.
    p = np.array([1.0, 1e-15, 0.0, 10**0.875, 1e3, 10**-15.03, 10**-15.033, np.inf, np.nan], dtype=np.float32)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        codes = power_to_codes(p.copy())
    assert codes.tolist() == [241, 1, 0, 255, 255, 1, 0, 255, 0]
    assert code_to_dbfs(241) == 0.0 and code_to_dbfs(1) == -150.0 and code_to_dbfs(255) == 8.75
    assert code_to_dbfs(0) is None


def test_t10_pooled_levels_are_exact(noise, tmp_path):
    x = noise[: 48000 * 20].copy()
    x[336123] = 1.0
    x[912077] = -1.0
    store = build_spectrogram(
        reader(x), folder=tmp_path, stem="spec", tag="t", sample_rate_hz=SR, total_frames=len(x), n_fft=N,
        channel="0", channels_used=[0], guard=GUARD,
    )
    assert store.columns == level_columns(store.frames) and store.byte_size == pyramid_bytes(len(x), N)
    reference = power_of(x)
    q0 = store.read_columns(0, 0, store.frames)
    ref0 = power_to_codes(reference.astype(np.float32))
    differing = np.count_nonzero(q0 != ref0)
    assert differing <= 1e-4 * q0.size and np.abs(q0.astype(int) - ref0.astype(int)).max() <= 1  # T16
    for level in range(1, len(store.columns)):
        f = 4**level
        got = store.read_columns(level, 0, store.columns[level])
        want = np.stack([q0[i * f:(i + 1) * f].max(axis=0) for i in range(store.columns[level])])
        assert np.array_equal(got, want), f"level {level}"
    tag = store.paths[0].name.split(".")[1]
    assert [p.name for p in store.paths] == [f"spec.{tag}.L{i}.u8" for i in range(len(store.columns))]
    assert not list(tmp_path.glob("*.partial"))
    store.delete()
    assert not list(tmp_path.iterdir())


def test_t11_tile_grid_is_exact_and_stable_when_panned(tmp_path):
    n = 30 * 48000
    clicks = [7 * 48000 + 123, 19 * 48000 + 77, 25 * 48000]
    x = np.zeros(n)
    x[clicks] = 1.0
    store = build_spectrogram(
        reader(x), folder=tmp_path, stem="spec", tag="t", sample_rate_hz=SR, total_frames=n, n_fft=N,
        channel="0", channels_used=[0], guard=GUARD,
    )
    assert store.frames == 2813
    args = dict(rows=64, scale="linear", fmin_hz=0.0, fmax_hz=24000.0)
    meta, data = store.tile(start_sample=0, end_sample=n, max_columns=176, **args)
    assert meta["frames_per_column"] == 16 and meta["samples_per_column"] == 8192 and meta["first_sample"] == 0
    img = np.frombuffer(data, dtype=np.uint8).reshape(64, meta["columns"])
    assert meta["columns"] == -(-store.frames // 16)
    lit_frames = {k for p in clicks for k in range(store.frames) if k * 512 - 768 < p < k * 512 + 1280}
    want = sorted({k // 16 for k in lit_frames})
    assert np.flatnonzero(img.max(axis=0)).tolist() == want
    # Same request moved by 1000 samples: columns on the shared grid are identical.
    meta2, data2 = store.tile(start_sample=1000, end_sample=n, max_columns=176, **args)
    img2 = np.frombuffer(data2, dtype=np.uint8).reshape(64, meta2["columns"])
    assert meta2["samples_per_column"] == 8192
    shift = (meta2["first_sample"] - meta["first_sample"]) // 8192
    assert np.array_equal(img[:, shift:shift + img2.shape[1]], img2)


def test_tile_matches_brute_force_at_every_zoom(noise, tmp_path):
    x = noise[: 48000 * 12].copy()
    store = build_spectrogram(
        reader(x), folder=tmp_path, stem="spec", tag="t", sample_rate_hz=SR, total_frames=len(x), n_fft=512,
        channel="0", channels_used=[0], guard=GUARD,
    )
    q0 = store.read_columns(0, 0, store.frames)
    rng = np.random.default_rng(7)
    for _ in range(60):
        a = int(rng.integers(0, len(x) - 1))
        b = int(rng.integers(a + 1, len(x) + 1))
        width = int(rng.integers(1, 900))
        rows = int(rng.integers(1, 300))
        scale = "log" if rng.random() < 0.5 else "linear"
        fmin = float(rng.uniform(20, 2000)) if scale == "log" else float(rng.uniform(0, 2000))
        fmax = float(rng.uniform(fmin * 1.5 + 10, 24000))
        meta, data = store.tile(start_sample=a, end_sample=b, max_columns=width, rows=rows, scale=scale, fmin_hz=fmin, fmax_hz=fmax)
        cols, fpc = meta["columns"], meta["frames_per_column"]
        assert cols <= width + 2 and len(data) == rows * cols
        first = meta["first_sample"] // store.hop
        assert meta["first_sample"] <= a and meta["first_sample"] + cols * meta["samples_per_column"] >= min(b, len(x))
        lo, hi = row_bins(512, SR, rows, scale, fmin, fmax)
        img = np.frombuffer(data, dtype=np.uint8).reshape(rows, cols)
        for j in rng.integers(0, cols, size=min(cols, 6)):
            col = q0[first + j * fpc: first + (j + 1) * fpc].max(axis=0)
            want = np.array([col[lo[r]:hi[r]].max() for r in range(rows)])[::-1]
            assert np.array_equal(img[:, j], want)


def test_plan_tile_properties():
    rng = np.random.default_rng(3)
    for _ in range(5000):
        frames = int(rng.integers(1, 3_000_000))
        hop = 512
        n = frames * hop - int(rng.integers(0, hop))
        a = int(rng.integers(0, n))
        b = int(rng.integers(a + 1, n + 1))
        width = int(rng.integers(1, 4097))
        plan = plan_tile(frames, hop, a, b, width, len(level_columns(frames)))
        fpc = plan.frames_per_column
        assert plan.columns <= width + 2
        assert plan.first_column * fpc * hop <= a
        assert (plan.first_column + plan.columns) * fpc * hop >= b
        assert plan.group * 4**plan.level == fpc
        # Never coarser than needed: half as many frames per column would not fit.
        k0, k1 = a // hop, min(frames, -(-b // hop))
        if fpc > 1:
            assert (k1 - k0) > width * (fpc // 2 if plan.group == 2 else fpc * 0.5)
    assert plan_tile(100, 512, 5000, 5000, 10, 1).columns == 0
    assert plan_tile(100, 512, 10**9, 10**9 + 5, 10, 1).columns == 0


def test_t12_channels_never_cancel():
    t = np.arange(96000)
    left = 0.5 * np.cos(2 * np.pi * 128 * t / N)
    for right in (-left, np.zeros_like(left), left):
        both = np.stack([left, right], axis=1).astype(np.float32)
        out: list[np.ndarray] = []
        compute_levels(lambda a, b: both[a:b], total_frames=len(t), n_fft=N, channels=[0, 1], on_columns=out.append)
        c = np.concatenate(out)
        assert np.all(c[2:-4, 128] == 231)
    hard_left = np.stack([left, np.zeros_like(left)], axis=1).astype(np.float32)
    out = []
    compute_levels(lambda a, b: hard_left[a:b], total_frames=len(t), n_fft=N, channels=[1], on_columns=out.append)
    assert np.concatenate(out).max() == 0


def test_t13_row_mapping():
    lo, hi = row_bins(N, SR, 400, "log", 20.0, 24000.0)
    counts = [int(np.count_nonzero((lo <= k) & (k < hi))) for k in range(1, 7)]
    assert counts == [32, 29, 19, 14, 11, 10]
    assert (lo[-1], hi[-1]) == (1007, 1025)
    assert lo.min() >= 1
    assert np.all(np.diff(lo) >= 0) and np.all(np.diff(hi) >= 0) and np.all(hi > lo)
    covered = np.zeros(1026, dtype=bool)
    for a, b in zip(lo, hi):
        covered[a:b] = True
    assert covered[1:1025].all()
    lo, hi = row_bins(N, SR, 1025, "linear", 0.0, 24000.0)
    assert np.array_equal(lo, np.arange(1025)) or np.array_equal(hi - 1, np.arange(1025))
    for sr in (8000, 44100, 48000, 96000, 192000):
        for n_fft in (512, 1024, 2048, 4096, 8192):
            for rows in (128, 257, 400, 720, 1080):
                for scale, fmin in (("log", 20.0), ("linear", 0.0)):
                    lo, hi = row_bins(n_fft, sr, rows, scale, fmin, sr / 2)
                    assert np.all(hi > lo) and lo.min() >= 0 and hi.max() == n_fft // 2 + 1
                    df = sr / n_fft
                    seen = np.zeros(n_fft // 2 + 2, dtype=bool)
                    for a, b in zip(lo, hi):
                        seen[a:b] = True
                    inside = [k for k in range(n_fft // 2 + 1) if fmin <= k * df]
                    assert seen[inside].all()


def test_t14_levels_above_full_scale_are_not_clamped_to_zero_db():
    t = t48
    square = np.sign(np.sin(2 * np.pi * 64 * t / N + 0.1))
    c, p = codes_of(square), power_of(square)
    assert abs(db(p[50, 64]) - 2.11) < 0.03 and c[50, 64] == 244
    c = codes_of(2.0 * np.cos(2 * np.pi * 64 * t / N))
    assert c[50, 64] == 251


def test_t17_sixteen_bit_dither_floor_is_visible():
    rng = np.random.default_rng(5)
    n = 2**18
    s = 0.5 * np.cos(2 * np.pi * 0.01234 * np.arange(n))
    q = 2 / 65536
    x = np.round((s + (rng.random(n) - rng.random(n)) * q) / q) * q
    for n_fft, expected in ((2048, -121.7), (8192, -127.7)):
        c = codes_of(x, n_fft)[4:-4, n_fft // 4:n_fft // 2 - 4]
        p = power_of(x, n_fft)[4:-4, n_fft // 4:n_fft // 2 - 4]
        assert abs(10 * np.log10(p.mean()) - expected) < 0.3
        assert np.count_nonzero(c == 0) < 0.01 * c.size


def test_silence_and_extremes_raise_no_warnings():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert codes_of(np.zeros(5000)).max() == 0
        huge = np.full(5000, 3e38, dtype=np.float32)
        assert codes_of(huge).max() == 255


def test_short_files_and_frame_count():
    assert codes_of(np.ones(1)).shape == (1, 1025)
    assert codes_of(np.ones(512)).shape == (1, 1025)
    assert codes_of(np.ones(513)).shape == (2, 1025)
    assert codes_of(np.ones(100), n_fft=256).shape == (2, 129)


def test_default_n_fft_tracks_sample_rate():
    assert [default_n_fft(sr) for sr in (8000, 16000, 22050, 44100, 48000, 88200, 96000, 192000, 384000, 1)] == [
        256, 512, 1024, 2048, 2048, 4096, 4096, 8192, 16384, 256]


def test_cancel_and_limits_leave_no_files(tmp_path):
    x = np.zeros(48000 * 5)
    with pytest.raises(SpectrogramCancelled):
        build_spectrogram(
            reader(x), folder=tmp_path, stem="s", tag="t", sample_rate_hz=SR, total_frames=len(x), n_fft=N,
            channel="0", channels_used=[0], guard=GUARD, should_cancel=lambda: True,
        )
    with pytest.raises(StoreError) as err:
        build_spectrogram(
            reader(x), folder=tmp_path, stem="s", tag="t", sample_rate_hz=SR, total_frames=len(x), n_fft=N,
            channel="0", channels_used=[0], guard=DiskGuard(min_free_bytes=0, max_file_bytes=1000),
        )
    assert err.value.code == "spectrogram_too_large"
    with pytest.raises(StoreError) as err:
        build_spectrogram(
            reader(x), folder=tmp_path, stem="s", tag="t", sample_rate_hz=SR, total_frames=len(x), n_fft=N,
            channel="0", channels_used=[0], guard=DiskGuard(min_free_bytes=1 << 60, max_file_bytes=1 << 40),
        )
    assert err.value.code == "workspace_full"
    assert not list(tmp_path.iterdir())
    with pytest.raises(ValueError):
        compute_levels(reader(x), total_frames=10, n_fft=1000, channels=[0], on_columns=lambda c: None)


def test_threads_do_not_change_the_result(noise):
    x = np.stack([noise[: 48000 * 30], noise[48000 * 30: 48000 * 60]], axis=1)
    results = []
    for threads in (1, 4, None):
        out: list[np.ndarray] = []
        seen: list[int] = []
        compute_levels(lambda a, b: x[a:b], total_frames=len(x), n_fft=1024, channels=[0, 1], on_columns=out.append,
                       on_progress=lambda done, total: seen.append(done), threads=threads)
        results.append(np.concatenate(out))
        assert seen == sorted(seen) and seen[-1] == results[-1].shape[0]  # in order, complete
    assert np.array_equal(results[0], results[1]) and np.array_equal(results[0], results[2])


def test_threaded_run_can_be_cancelled_and_reports_errors(noise):
    x = noise[: 48000 * 30].reshape(-1, 1)
    calls = {"n": 0}

    def cancel_after_three() -> bool:
        calls["n"] += 1
        return calls["n"] > 3

    with pytest.raises(SpectrogramCancelled):
        compute_levels(lambda a, b: x[a:b], total_frames=len(x), n_fft=512, channels=[0], on_columns=lambda c: None,
                       should_cancel=cancel_after_three, threads=4)

    def broken(a: int, b: int) -> np.ndarray:
        raise OSError("disk went away")

    with pytest.raises(OSError):
        compute_levels(broken, total_frames=len(x), n_fft=512, channels=[0], on_columns=lambda c: None, threads=4)
