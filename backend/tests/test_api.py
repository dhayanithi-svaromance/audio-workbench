import json
import os
import shutil
import subprocess
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from audio_workbench.api.app import create_app
from audio_workbench.api.workspace import OWNER_FILE, safe_display_name, sweep_stale_workspaces
from audio_workbench.hashing import sha256_file
from conftest import ffmpeg
from wavutil import as_float, write_wav

OCTET = {"content-type": "application/octet-stream"}
BASE = "http://127.0.0.1:8765"


def make_client(tmp_path, **kwargs):
    kwargs.setdefault("max_upload_mb", 64)
    kwargs.setdefault("job_workers", 0)  # jobs run only when a test calls run()
    app = create_app(static_dir=tmp_path / "no-ui", workspace_parent=tmp_path / "ws", **kwargs)
    return TestClient(app, base_url=BASE)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AWB_MIN_FREE_MB", "0")
    with make_client(tmp_path) as c:
        yield c


def run(client) -> int:
    """Run every queued job to completion in this thread."""
    return client.app.state.jobs.run_pending()


def upload(client, path, name=None):
    return client.post("/api/files", params={"name": name or path.name}, content=path.read_bytes(), headers=OCTET)


def opened(client, path, name=None) -> str:
    r = upload(client, path, name)
    assert r.status_code == 201, r.text
    return r.json()["file_id"]


def ensure(client, fid, kind, **params):
    return client.post(f"/api/files/{fid}/jobs", json={"kind": kind, "params": params})


def decoded(client, path, name=None) -> str:
    fid = opened(client, path, name)
    assert ensure(client, fid, "decode").status_code == 202
    run(client)
    return fid


def tile(client, fid, **params):
    r = client.get(f"/api/files/{fid}/spectrogram/tile", params=params)
    assert r.status_code == 200, r.text
    meta = json.loads(r.headers["x-awb-tile"])
    return meta, np.frombuffer(r.content, dtype=np.uint8).reshape(meta["rows"], meta["columns"])


# ------------------------------------------------------------------ basics
def test_health(client):
    body = client.get("/api/health").json()
    assert body["processing"] == "local" and body["tools"]["ffprobe"] and body["tools"]["ffmpeg"]


def test_open_decode_waveform_and_close(client, media):
    src = media["stereo_s24"]
    before = sha256_file(src)
    body = upload(client, src).json()
    fid = body["file_id"]
    assert body["technical"]["source"]["sha256"] == before
    assert body["playback"] == {**body["playback"], "kind": "original", "ready": True}
    assert body["decoded"] is False

    # Nothing is decoded until it is asked for, and requests never wait for a job.
    r = client.get(f"/api/files/{fid}/waveform")
    assert r.status_code == 409 and r.json()["code"] == "decode_not_started" and r.json()["job"] is None
    r = ensure(client, fid, "decode")
    assert r.status_code == 202 and r.json()["ready"] is False
    job = r.json()["job"]
    assert job["state"] == "queued" and job["kind"] == "decode" and job["progress"] is None
    again = ensure(client, fid, "decode").json()["job"]
    assert again["id"] == job["id"]  # idempotent
    r = client.get(f"/api/files/{fid}/waveform")
    assert r.status_code == 409 and r.json()["code"] == "decode_pending" and r.json()["job"]["id"] == job["id"]

    assert run(client) == 1
    done = client.get(f"/api/jobs/{job['id']}").json()
    assert done["state"] == "succeeded" and done["progress"] == 1.0 and done["error"] is None
    r = ensure(client, fid, "decode")
    assert r.status_code == 200 and r.json()["ready"] is True
    assert client.get(f"/api/files/{fid}").json()["decoded"] is True

    wf = client.get(f"/api/files/{fid}/waveform", params={"buckets": 200}).json()
    res = wf["analysis"]["results"]
    assert res["decoded_frames"] == 96000 and len(res["peaks"]) == 2 and res["bucket_count"] <= 200
    assert res["samples_per_bucket"] * res["bucket_count"] >= 96000

    assert client.get("/api/files").json()[0]["file_id"] == fid
    assert client.delete(f"/api/files/{fid}").status_code == 204
    assert client.get(f"/api/files/{fid}").status_code == 404
    assert client.get(f"/api/files/{fid}/waveform").json()["code"] == "file_not_open"
    assert sha256_file(src) == before  # original untouched
    left = [p for p in client.app.state.workspace.root.iterdir() if p.is_dir()]
    assert not left  # no file folder remains in the workspace


def test_waveform_views_are_exact_at_every_zoom(client, tmp_path):
    rng = np.random.default_rng(3)
    data = rng.integers(-32768, 32768, size=(200_000, 2)).astype(np.int16)
    fid = decoded(client, write_wav(tmp_path / "noise.wav", data, 48000))
    truth = as_float(data)

    def view(**params):
        r = client.get(f"/api/files/{fid}/waveform", params=params)
        assert r.status_code == 200, r.text
        return r.json()["analysis"]

    for params in (
        {"buckets": 4000},                                             # overview: 50 frames per bucket
        {"buckets": 100},                                              # coarse: from the base level
        {"buckets": 2000, "start_frame": 100_000, "end_frame": 101_000},  # one sample per bucket
        {"buckets": 16, "start_frame": 777, "end_frame": 150_001},
        {"buckets": 20000, "start_frame": 199_990, "end_frame": 10**9},   # end past the file is clipped
    ):
        a = view(**params)
        res = a["results"]
        first, spb, n = res["first_frame"], res["samples_per_bucket"], res["bucket_count"]
        assert n <= params["buckets"] and first % spb == 0 and first <= params.get("start_frame", 0)
        assert first + n * spb >= min(params.get("end_frame", 200_000), 200_000)
        assert a["parameters"]["computed_from"] == ("base_peaks" if spb >= 256 else "samples")
        for ch in range(2):
            for i in {0, n // 2, n - 1}:
                block = truth[first + i * spb: first + (i + 1) * spb, ch]
                assert res["peaks"][ch]["min"][i] == pytest.approx(float(block.min()), abs=6e-6)
                assert res["peaks"][ch]["max"][i] == pytest.approx(float(block.max()), abs=6e-6)
    one = view(buckets=2000, start_frame=100_000, end_frame=100_010)["results"]
    assert one["samples_per_bucket"] == 1 and one["peaks"][0]["min"] == one["peaks"][0]["max"]
    empty = view(buckets=100, start_frame=5, end_frame=5)["results"]
    assert empty["bucket_count"] == 0 and empty["peaks"][0]["min"] == []
    assert client.get(f"/api/files/{fid}/waveform", params={"buckets": 5}).status_code == 422
    assert client.get(f"/api/files/{fid}/waveform", params={"buckets": 20001}).status_code == 422
    assert client.get(f"/api/files/{fid}/waveform", params={"start_frame": -1}).json()["code"] == "invalid_parameter"


def test_original_supports_range_requests(client, media):
    fid = opened(client, media["mono_s16"])
    r = client.get(f"/api/files/{fid}/original", headers={"range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100 and r.headers["content-type"] == "audio/wav"
    r = client.get(f"/api/files/{fid}/proxy")
    assert r.status_code == 404 and r.json()["code"] == "proxy_not_needed"
    assert ensure(client, fid, "proxy").json() == {"ready": True, "job": None}


# -------------------------------------------------------------------- jobs
def test_job_listing_cancel_and_retry(client, media):
    fid = opened(client, media["mono_s16"])
    start = client.get("/api/jobs").json()
    assert start == {"revision": 0, "jobs": [], "removed": [], "resync": False}
    job = ensure(client, fid, "decode").json()["job"]
    listing = client.get("/api/jobs", params={"since": 0}).json()
    assert [j["id"] for j in listing["jobs"]] == [job["id"]] and listing["revision"] >= 1
    assert client.get("/api/jobs", params={"since": listing["revision"]}).json()["jobs"] == []
    assert client.get("/api/jobs", params={"file_id": "other"}).json()["jobs"] == []

    cancelled = client.post(f"/api/jobs/{job['id']}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled"
    assert client.post(f"/api/jobs/{job['id']}/cancel").json()["state"] == "cancelled"  # idempotent
    assert run(client) == 0
    r = client.get(f"/api/files/{fid}/waveform")
    assert r.status_code == 409 and r.json()["code"] == "decode_not_started"

    retry = ensure(client, fid, "decode").json()["job"]  # asking again is the retry
    assert retry["id"] != job["id"] and retry["state"] == "queued"
    run(client)
    assert client.get(f"/api/files/{fid}/waveform").status_code == 200
    assert client.get("/api/jobs/nope").json()["code"] == "job_not_found"
    assert client.post("/api/jobs/nope/cancel").status_code == 404
    bad = client.post(f"/api/files/{fid}/jobs", json={"kind": "transcode"})
    assert bad.status_code == 422 and bad.json()["code"] == "invalid_parameter"
    assert client.post(f"/api/files/{fid}/jobs", json={"kind": "decode", "extra": 1}).status_code == 422
    assert ensure(client, "missing", "decode").status_code == 404


def test_failed_decode_is_reported_with_its_code_and_can_be_retried(client, tmp_path):
    src = tmp_path / "long.flac"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=96000:d=300", "-ac", "2", "-c:a", "flac", "-compression_level", "0", str(src))
    fid = opened(client, src)
    ws = client.app.state.workspace
    ws.decode_timeout_seconds = 0.05
    job = ensure(client, fid, "decode").json()["job"]
    run(client)
    failed = client.get(f"/api/jobs/{job['id']}").json()
    assert failed["state"] == "failed" and failed["error"]["code"] == "decode_timeout" and failed["progress"] != 1.0
    r = client.get(f"/api/files/{fid}/waveform")
    assert r.status_code == 422 and r.json()["code"] == "decode_timeout" and r.json()["job"]["id"] == job["id"]
    assert sorted(p.name for p in (ws.root / fid).iterdir()) == ["source.flac"]  # no partial files left
    ws.decode_timeout_seconds = 3600
    assert ensure(client, fid, "decode").status_code == 202
    run(client)
    assert client.get(f"/api/files/{fid}/waveform").json()["analysis"]["results"]["decoded_frames"] == 300 * 96000


def test_file_without_audio_is_handled_everywhere(client, tmp_path):
    image = tmp_path / "picture.png"
    ffmpeg("-f", "lavfi", "-i", "color=c=red:s=16x16:d=1", "-frames:v", "1", str(image))
    body = upload(client, image).json()
    fid = body["file_id"]
    assert body["playback"]["kind"] == "none" and body["playback"]["url"] is None and body["playback"]["ready"] is False
    r = ensure(client, fid, "decode")
    assert r.status_code == 422 and r.json()["code"] == "no_audio_stream"
    r = client.get(f"/api/files/{fid}/proxy")
    assert r.status_code == 422 and r.json()["code"] == "no_audio_stream"  # not "played from its original bytes"
    r = ensure(client, fid, "proxy")
    assert r.status_code == 422 and r.json()["code"] == "no_audio_stream"  # not "ready": there is nothing to play
    assert ensure(client, fid, "spectrogram").json()["code"] == "decode_not_started"
    assert client.get(f"/api/files/{fid}/waveform").status_code == 409


def test_undecodable_audio_fails_the_job_with_a_reason(client, media, tmp_path):
    # A FLAC whose metadata is intact but whose audio frames are replaced by zeros:
    # the header probes, nothing decodes.
    data = media["flac"].read_bytes()
    pos = 4
    while True:
        last, length = data[pos] & 0x80, int.from_bytes(data[pos + 1:pos + 4], "big")
        pos += 4 + length
        if last:
            break
    stub = tmp_path / "stub.flac"
    stub.write_bytes(data[:pos] + b"\0" * 4000)
    fid = opened(client, stub)
    job = ensure(client, fid, "decode").json()["job"]
    run(client)
    state = client.get(f"/api/jobs/{job['id']}").json()
    assert state["state"] == "failed" and state["error"]["code"] == "no_audio_decoded"
    assert "/" not in state["error"]["message"].replace("NaN/Inf", "")


def test_closing_a_file_cancels_its_running_job_and_removes_everything(tmp_path, monkeypatch):
    monkeypatch.setenv("AWB_MIN_FREE_MB", "0")
    src = tmp_path / "long.flac"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=96000:d=1200", "-ac", "2", "-c:a", "flac", "-compression_level", "0", str(src))
    with make_client(tmp_path, job_workers=1, max_upload_mb=1024) as client:
        fid = opened(client, src)
        jobs, ws = client.app.state.jobs, client.app.state.workspace
        job = ensure(client, fid, "decode").json()["job"]
        folder = ws.root / fid
        deadline = time.monotonic() + 60  # a deadline, not a count: a loaded machine is slower, not wrong
        while time.monotonic() < deadline:  # wait until the decoder is really writing
            if list(folder.glob("pcm.*.partial")) and jobs.get(job["id"])["progress"]:
                break
            jobs._changed.acquire(); jobs._changed.wait(0.05); jobs._changed.release()
        assert jobs.get(job["id"])["state"] == "running"
        assert client.delete(f"/api/files/{fid}").status_code == 204
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:  # the worker releases its lease, then the folder goes
            if not folder.exists():
                break
            jobs._changed.acquire(); jobs._changed.wait(0.05); jobs._changed.release()
        assert not folder.exists()
        assert jobs.list(file_id=fid)["jobs"] == [] or jobs.list(file_id=fid)["jobs"][0]["state"] == "cancelled"
    assert not ws.root.exists()


def test_real_workers_end_to_end(tmp_path, media, monkeypatch):
    monkeypatch.setenv("AWB_MIN_FREE_MB", "0")
    with make_client(tmp_path, job_workers=None) as client:
        jobs = client.app.state.jobs
        fid = opened(client, media["mp3"])
        job = ensure(client, fid, "decode").json()["job"]
        assert jobs.wait(job["id"], 30)["state"] == "succeeded"
        a = ensure(client, fid, "proxy").json()["job"]
        b = ensure(client, fid, "spectrogram").json()["job"]
        assert jobs.wait(a["id"], 30)["state"] == "succeeded" and jobs.wait(b["id"], 30)["state"] == "succeeded"
        assert client.get(f"/api/files/{fid}/proxy").status_code == 200
        assert client.get(f"/api/files/{fid}/spectrogram").status_code == 200


# ------------------------------------------------------------------- proxy
def test_lossy_file_plays_through_flac_proxy(client, media, tmp_path):
    body = upload(client, media["mp3"]).json()
    fid = body["file_id"]
    assert body["playback"]["kind"] == "decoded_proxy" and body["playback"]["ready"] is False
    r = client.get(body["playback"]["url"])
    assert r.status_code == 409 and r.json()["code"] == "decode_not_started"
    assert ensure(client, fid, "proxy").json()["code"] == "decode_not_started"
    ensure(client, fid, "decode")
    run(client)
    r = client.get(body["playback"]["url"])
    assert r.status_code == 409 and r.json()["code"] == "proxy_not_started"
    job = ensure(client, fid, "proxy")
    assert job.status_code == 202
    assert client.get(body["playback"]["url"]).json()["code"] == "proxy_pending"
    run(client)
    assert client.get(f"/api/jobs/{job.json()['job']['id']}").json()["state"] == "succeeded"
    assert client.get(f"/api/files/{fid}").json()["playback"]["ready"] is True
    assert ensure(client, fid, "proxy").status_code == 200
    r = client.get(body["playback"]["url"])
    assert r.status_code == 200 and r.headers["content-type"] == "audio/flac"
    ranged = client.get(body["playback"]["url"], headers={"range": "bytes=0-9"})
    assert ranged.status_code == 206 and ranged.content == r.content[:10]
    proxy = tmp_path / "proxy.flac"
    proxy.write_bytes(r.content)
    out = subprocess.run(
        [shutil.which("ffprobe"), "-v", "error", "-show_entries", "stream=codec_name,duration_ts",
         "-of", "csv=p=0", str(proxy)], capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert out.startswith("flac,")
    assert int(out.split(",")[1]) == 2 * 44100  # same sample count as the analysis timeline


@pytest.mark.parametrize("channels", [1, 2, 3, 4, 5, 6, 7, 8])
def test_proxy_carries_every_channel_unmixed(client, tmp_path, channels):
    """The proxy must hold the decoded samples channel for channel (24-bit), never a remix."""
    rng = np.random.default_rng(channels)
    data = rng.uniform(-0.9, 0.9, size=(4000, channels)).astype(np.float32)
    fid = decoded(client, write_wav(tmp_path / "float.wav", data, 48000))
    assert ensure(client, fid, "proxy").status_code == 202
    run(client)
    proxy = tmp_path / "proxy.flac"
    proxy.write_bytes(client.get(f"/api/files/{fid}/proxy").content)
    raw = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(proxy), "-f", "f32le", "-c:a", "pcm_f32le", "pipe:1"],
        capture_output=True, check=True,
    ).stdout
    back = np.frombuffer(raw, dtype="<f4").reshape(-1, channels)
    assert back.shape == data.shape
    assert np.abs(back - data).max() <= 2.0 ** -23 + 1e-9


def test_proxy_is_refused_honestly_above_eight_channels(client, tmp_path):
    data = np.zeros((2000, 10), dtype=np.float32)
    fid = decoded(client, write_wav(tmp_path / "ten.wav", data, 48000))
    r = ensure(client, fid, "proxy")
    assert r.status_code == 422 and r.json()["code"] == "proxy_unsupported" and "10 channels" in r.json()["detail"]
    assert client.get(f"/api/files/{fid}/waveform").status_code == 200  # the analysis still works
    playback = client.get(f"/api/files/{fid}").json()["playback"]
    assert playback["kind"] == "none" and playback["url"] is None and "10 channels" in playback["note"]


def test_playback_is_not_offered_for_originals_a_browser_cannot_play(client, tmp_path):
    """A 16-bit WAV is normally played from its own bytes, but not with more than eight channels."""
    wide = tmp_path / "wide.wav"
    ffmpeg("-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "0.1", "-ac", "12", "-c:a", "pcm_s16le", str(wide))
    body = upload(client, wide).json()
    assert body["playback"]["kind"] == "none" and body["playback"]["ready"] is False
    stereo = tmp_path / "stereo.wav"
    ffmpeg("-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "0.1", "-c:a", "pcm_s16le", str(stereo))
    assert upload(client, stereo).json()["playback"]["kind"] == "original"


def test_proxy_clips_only_what_is_over_full_scale_and_says_so(client, tmp_path):
    x = (2.0 * np.sin(2 * np.pi * 100 * np.arange(48000) / 48000)).astype(np.float32)
    fid = decoded(client, write_wav(tmp_path / "hot.wav", x.reshape(-1, 1), 48000))
    wf = client.get(f"/api/files/{fid}/waveform").json()["analysis"]
    assert "over_full_scale" in {w["code"] for w in wf["warnings"]}
    assert "clipped" in client.get(f"/api/files/{fid}").json()["playback"]["note"]


# -------------------------------------------------------------- spectrogram
def test_spectrogram_end_to_end_with_an_antiphase_stereo_file(client, tmp_path):
    """T12b: left = -right must show the tone, not silence (no mean downmix anywhere)."""
    src = tmp_path / "antiphase.wav"
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=2",
           "-af", "volume=8,pan=stereo|c0=c0|c1=-1*c0", "-c:a", "pcm_f32le", str(src))
    fid = opened(client, src)
    assert ensure(client, fid, "spectrogram").json()["code"] == "decode_not_started"
    ensure(client, fid, "decode")
    run(client)
    r = client.get(f"/api/files/{fid}/spectrogram")
    assert r.status_code == 409 and r.json()["code"] == "spectrogram_not_started"
    r = ensure(client, fid, "spectrogram")
    assert r.status_code == 202 and r.json()["job"]["params"] == {"n_fft": 2048, "channel": "max"}
    assert client.get(f"/api/files/{fid}/spectrogram").json()["code"] == "spectrogram_pending"
    run(client)
    assert ensure(client, fid, "spectrogram").status_code == 200

    env = client.get(f"/api/files/{fid}/spectrogram").json()
    info = env["analysis"]["results"]
    assert env["analysis"]["type"] == "spectrogram" and env["analysis"]["time_reference"] == "original_source_seconds"
    assert (info["n_fft"], info["hop"], info["bins"], info["frames"]) == (2048, 512, 1025, 188)
    assert info["window"] == "hann_periodic" and info["channels_used"] == [0, 1] and info["channel"] == "max"
    assert info["bin_spacing_hz"] == 23.4375 and info["enbw_hz"] == 35.15625
    assert (info["code_zero_dbfs"], info["db_per_code"], info["floor_dbfs"], info["ceiling_dbfs"]) == (241, 0.625, -150.0, 8.75)
    assert (info["partial_frames_start"], info["partial_frames_end"]) == (2, 2)
    assert not any("downmix" in p.lower() and "no channel downmix" not in p.lower() for p in env["analysis"]["preprocessing"])
    assert env["analysis"]["limitations"] and "full-scale sine" in env["analysis"]["method"]

    meta, img = tile(client, fid, start_sample=0, end_sample=96000, max_columns=400, rows=1025,
                     scale="linear", fmin_hz=0, fmax_hz=24000)
    assert meta["frames_per_column"] == 1 and meta["columns"] == 188 and meta["first_sample"] == 0
    assert meta["samples_per_column"] == 512 and meta["sample_rate_hz"] == 48000 and meta["decoded_frames"] == 96000
    interior = img[:, 4:-4]
    row_of_bin_43 = 1024 - 43
    assert np.all(interior.argmax(axis=0) == row_of_bin_43)
    assert np.all(interior[row_of_bin_43] == 240)  # -0.63 dBFS: lavfi's sine is 1/8 full scale, times 8

    # Channel views and the log scale.
    assert ensure(client, fid, "spectrogram", channel=1).status_code == 202
    run(client)
    _, right = tile(client, fid, start_sample=0, end_sample=96000, max_columns=400, rows=1025,
                    scale="linear", fmin_hz=0, fmax_hz=24000, channel="1")
    assert np.array_equal(right, img)
    meta, log_img = tile(client, fid, start_sample=40000, end_sample=60000, max_columns=10, rows=300)
    assert meta["scale"] == "log" and meta["fmin_hz"] == 20 and meta["fmax_hz"] == 24000
    assert meta["first_sample"] <= 40000 and meta["frames_per_column"] == 4 and log_img.shape == (300, meta["columns"])

    for bad in (
        {"n_fft": 1000}, {"channel": "2"}, {"channel": "left"}, {"fmin_hz": 0, "scale": "log"},
        {"fmax_hz": 30000}, {"fmin_hz": 5000, "fmax_hz": 100}, {"end_sample": 0}, {"rows": 0},
        {"max_columns": 5000}, {"scale": "mel"},
    ):
        params = {"start_sample": 0, "end_sample": 96000, "max_columns": 100, "rows": 100, **bad}
        r = client.get(f"/api/files/{fid}/spectrogram/tile", params=params)
        assert r.status_code == 422 and r.json()["code"] == "invalid_parameter", (bad, r.text)
    assert ensure(client, fid, "spectrogram", n_fft=1000).status_code == 422
    assert ensure(client, fid, "spectrogram", n_fft=True).status_code == 422


def test_spectrogram_treats_non_finite_samples_as_zero_t15(client, tmp_path):
    x = (0.25 * np.sin(2 * np.pi * 440 * np.arange(48000) / 48000)).astype(np.float32)
    clean = x.copy()
    clean[[10000, 20000]] = 0.0
    dirty = x.copy()
    dirty[10000], dirty[20000] = np.nan, np.inf
    images = {}
    for name, data in (("dirty", dirty), ("clean", clean)):
        fid = decoded(client, write_wav(tmp_path / f"{name}.wav", data.reshape(-1, 1), 48000))
        ensure(client, fid, "spectrogram")
        run(client)
        env = client.get(f"/api/files/{fid}/spectrogram").json()["analysis"]
        _, images[name] = tile(client, fid, start_sample=0, end_sample=48000, max_columns=200, rows=1025,
                               scale="linear", fmin_hz=0, fmax_hz=24000)
        if name == "dirty":
            assert [w["code"] for w in env["warnings"]] == ["non_finite_samples"]
            assert "2 sample(s)" in env["warnings"][0]["message"]
            assert any("replaced by 0.0" in p for p in env["preprocessing"])
            assert env["results"]["channel"] == "0"  # mono: "max" is simply channel 0
        else:
            assert env["warnings"] == []
    assert np.array_equal(images["dirty"], images["clean"])


def test_only_two_spectrograms_are_kept_per_file(client, media):
    fid = decoded(client, media["mono_s16"])
    folder = client.app.state.workspace.root / fid
    for n_fft in (512, 1024, 4096):
        assert ensure(client, fid, "spectrogram", n_fft=n_fft).status_code == 202
        run(client)
    names = sorted(p.name for p in folder.glob("spec.*"))
    assert names and all(n.startswith(("spec.1024.", "spec.4096.")) for n in names)
    r = client.get(f"/api/files/{fid}/spectrogram", params={"n_fft": 512})
    assert r.status_code == 409 and r.json()["code"] == "spectrogram_not_started"
    assert ensure(client, fid, "spectrogram", n_fft=512).status_code == 202  # evicted work is redone on request
    run(client)
    assert client.get(f"/api/files/{fid}/spectrogram", params={"n_fft": 512}).status_code == 200
    assert not list(folder.glob("*.partial"))


def test_a_late_delete_of_an_evicted_spectrogram_never_touches_its_rebuild(client, media):
    """Window 512 -> 1024 -> 4096 -> 512 again, while the eviction of the first 512 is still deleting."""
    fid = decoded(client, media["mono_s16"])
    of = client.app.state.workspace._files[fid]
    stores = []
    for n_fft in (512, 1024, 4096, 512):
        assert ensure(client, fid, "spectrogram", n_fft=n_fft).status_code == 202
        run(client)
        stores.append(of.spectrograms[(n_fft, "0")])
    first, rebuilt = stores[0], stores[3]
    assert first is not rebuilt and not set(first.paths) & set(rebuilt.paths)
    first.delete()  # the evicting thread runs late, after the rebuild was renamed into place
    whole = {"n_fft": 512, "start_sample": 0, "end_sample": 44100, "max_columns": 8, "rows": 16}
    r = client.get(f"/api/files/{fid}/spectrogram/tile", params=whole)
    assert r.status_code == 200 and json.loads(r.headers["X-AWB-Tile"])["level"] > 0


def test_a_spectrogram_that_can_no_longer_be_read_is_computed_again_on_request(client, media):
    fid = decoded(client, media["mono_s16"])
    assert ensure(client, fid, "spectrogram", n_fft=1024).status_code == 202
    run(client)
    of = client.app.state.workspace._files[fid]
    of.spectrograms[(1024, "0")].delete()  # files gone behind the service's back
    r = client.get(f"/api/files/{fid}/spectrogram/tile", params={"n_fft": 1024, "start_sample": 0, "end_sample": 44100, "max_columns": 8, "rows": 16})
    assert r.status_code == 409 and r.json()["code"] == "spectrogram_not_started"
    # The answer is now true: asking again starts a job instead of claiming it is ready.
    assert ensure(client, fid, "spectrogram", n_fft=1024).status_code == 202
    run(client)
    r = client.get(f"/api/files/{fid}/spectrogram/tile", params={"n_fft": 1024, "start_sample": 0, "end_sample": 44100, "max_columns": 8, "rows": 16})
    assert r.status_code == 200


# -------------------------------------------------------------- hardening
def test_state_changing_requests_from_other_web_pages_are_refused(client, media):
    fid = opened(client, media["mono_s16"])
    for origin in ("http://evil.example", "null", "http://127.0.0.1:9999", "https://127.0.0.1:8765"):
        h = {"Origin": origin}
        r = client.post(f"/api/files/{fid}/jobs", json={"kind": "decode", "params": {}}, headers=h)
        assert r.status_code == 403 and r.json()["code"] == "cross_origin", origin
        assert client.delete(f"/api/files/{fid}", headers=h).status_code == 403
        r = client.post("/api/files", params={"name": "x.wav"}, content=b"RIFF", headers={**OCTET, **h})
        assert r.status_code == 403
    assert [f["file_id"] for f in client.get("/api/files").json()] == [fid]  # nothing was closed or opened
    assert client.app.state.jobs.list()["jobs"] == []  # nothing was started
    # The UI itself (same origin), and tools that send no Origin, are served as before.
    assert client.post(f"/api/files/{fid}/jobs", json={"kind": "decode", "params": {}}, headers={"Origin": BASE}).status_code == 202
    assert client.delete(f"/api/files/{fid}").status_code == 204
    # Reading is not an action: a GET with a foreign Origin is answered (no CORS header, so the page cannot read it).
    r = client.get("/api/health", headers={"Origin": "http://evil.example"})
    assert r.status_code == 200 and "access-control-allow-origin" not in r.headers


def test_request_bodies_other_than_the_upload_are_small(client, media):
    fid = opened(client, media["mono_s16"])
    big = b"x" * (64 * 1024 + 1)
    r = client.post(f"/api/files/{fid}/jobs", content=big, headers={"content-type": "text/plain"})
    assert r.status_code == 413 and r.json()["code"] == "request_too_large"

    def chunks():  # no Content-Length: the limit holds while the body streams in
        for _ in range(100):
            yield b"x" * 4096

    r = client.post(f"/api/files/{fid}/jobs", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 413
    r = client.post("/api/files/nope/jobs", content=big, headers={"content-type": "application/json"})
    assert r.status_code == 413  # refused before anything else is looked at
    assert ensure(client, fid, "decode").status_code == 202  # ordinary requests are unaffected


def test_every_response_refuses_framing_and_cross_origin_embedding(client, media, tmp_path):
    fid = opened(client, media["mono_s16"])
    for r in (client.get("/api/health"), client.get(f"/api/files/{fid}/original"), client.get("/api/nope"),
              client.post(f"/api/files/{fid}/jobs", json={"kind": "x"})):
        assert r.headers["content-security-policy"] == "frame-ancestors 'none'"
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["cross-origin-resource-policy"] == "same-origin"


def test_the_ui_is_never_served_stale_after_an_upgrade(tmp_path, monkeypatch):
    monkeypatch.setenv("AWB_MIN_FREE_MB", "0")
    ui = tmp_path / "ui"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text("<!doctype html><title>t</title>")
    (ui / "assets" / "index-abc123.js").write_text("console.log(1)")
    with TestClient(create_app(static_dir=ui, workspace_parent=tmp_path / "ws", job_workers=0), base_url=BASE) as c:
        assert c.get("/").headers["cache-control"] == "no-cache"
        assert c.get("/index.html").headers["cache-control"] == "no-cache"
        assert c.get("/assets/index-abc123.js").headers["cache-control"] == "public, max-age=31536000, immutable"
        assert c.get("/").headers["x-frame-options"] == "DENY"
        # Paths under /api never reach the static files, even with a UI present.
        r = c.get("/api/files/x/jobs")
        assert r.status_code == 405 and r.headers["allow"] == "POST" and r.json()["code"] == "method_not_allowed"
        r = c.get("/api/nothing/here")
        assert r.status_code == 404 and r.json()["code"] == "not_found"


def test_wrong_methods_and_head_requests_get_true_answers(client, media):
    fid = opened(client, media["mono_s16"])
    r = client.head(f"/api/files/{fid}/original")
    assert r.status_code == 200 and int(r.headers["content-length"]) == media["mono_s16"].stat().st_size and r.content == b""
    r = client.put(f"/api/files/{fid}")
    assert r.status_code == 405 and r.headers["allow"] == "DELETE, GET"
    r = client.get(f"/api/jobs/abc/cancel")
    assert r.status_code == 405 and r.headers["allow"] == "POST"
    r = client.head("/api/files/nope/original")
    assert r.status_code == 404


def test_the_published_api_description_matches_the_error_body(client):
    spec = client.get("/api/openapi.json").json()
    problem = spec["components"]["schemas"]["ProblemBody"]
    assert set(problem["required"]) == {"detail", "code"}
    for path, methods in spec["paths"].items():
        for method, op in methods.items():
            for status in ("404", "409", "422"):
                schema = op["responses"][status]["content"]["application/json"]["schema"]
                assert schema == {"$ref": "#/components/schemas/ProblemBody"}, (path, method, status)
    assert "HTTPValidationError" not in spec["components"]["schemas"]


def test_log_scale_lower_frequency_has_a_floor(client, media):
    fid = decoded(client, media["mono_s16"])
    assert ensure(client, fid, "spectrogram", n_fft=1024).status_code == 202
    run(client)
    q = {"n_fft": 1024, "start_sample": 0, "end_sample": 44100, "max_columns": 8, "rows": 16}
    r = client.get(f"/api/files/{fid}/spectrogram/tile", params={**q, "fmin_hz": 1e-300})
    assert r.status_code == 422 and r.json()["code"] == "invalid_parameter"
    assert client.get(f"/api/files/{fid}/spectrogram/tile", params={**q, "fmin_hz": 1e-3}).status_code == 200


def test_rejects_wrong_content_type(client):
    r = client.post("/api/files", params={"name": "x.wav"}, content=b"abc", headers={"content-type": "text/plain"})
    assert r.status_code == 415 and r.json()["code"] == "unsupported_media_type"


def test_rejects_oversized_upload(tmp_path, monkeypatch):
    monkeypatch.setenv("AWB_MIN_FREE_MB", "0")
    with make_client(tmp_path, max_upload_mb=1) as client:
        r = client.post("/api/files", params={"name": "big.wav"}, content=b"\0" * (1024 * 1024 + 1), headers=OCTET)
        assert r.status_code == 413 and r.json()["code"] == "file_too_large"
        assert client.get("/api/files").json() == []

        def body():
            for _ in range(40):
                yield b"\0" * 65536
        r = client.post("/api/files", params={"name": "stream.wav"}, content=body(), headers=OCTET)  # no length declared
        assert r.status_code == 413
        root = client.app.state.workspace.root
        for _ in range(200):
            if [p.name for p in root.iterdir()] == [OWNER_FILE]:
                break
            import time
            time.sleep(0.01)
        assert [p.name for p in root.iterdir()] == [OWNER_FILE]


def test_refuses_upload_that_cannot_fit_on_disk(tmp_path, monkeypatch):
    monkeypatch.setenv("AWB_MIN_FREE_MB", str(10**9))
    with make_client(tmp_path) as client:
        r = client.post("/api/files", params={"name": "a.wav"}, content=b"abc", headers=OCTET)
        assert r.status_code == 507 and r.json()["code"] == "workspace_full"


def test_decode_is_refused_up_front_when_it_cannot_fit(tmp_path, monkeypatch, media):
    monkeypatch.setenv("AWB_MIN_FREE_MB", "0")
    monkeypatch.setenv("AWB_MAX_PCM_MB", "1")
    src = tmp_path / "long.flac"
    ffmpeg("-f", "lavfi", "-i", "sine=440:r=48000:d=60", "-c:a", "flac", str(src))  # 11 MiB of float PCM
    with make_client(tmp_path) as client:
        fid = opened(client, src)
        job = ensure(client, fid, "decode").json()["job"]
        run(client)
        done = client.get(f"/api/jobs/{job['id']}").json()
        assert done["state"] == "failed" and done["error"]["code"] == "pcm_too_large"
        assert "would need about" in done["error"]["message"]
        folder = next(p for p in client.app.state.workspace.root.iterdir() if p.is_dir())
        assert not [p.name for p in folder.iterdir() if "pcm" in p.name or "peaks" in p.name]


def test_rejects_unreadable_and_empty(client, media):
    r = upload(client, media["garbage"])
    assert r.status_code == 422 and "Not readable" in r.json()["detail"] and r.json()["code"] == "not_media"
    assert upload(client, media["empty"]).json()["code"] == "empty_file"
    assert client.get("/api/files").json() == []


def test_only_loopback_host_names_are_served(client):
    assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 400
    assert client.get("/api/health", headers={"host": "testserver"}).status_code == 400
    assert client.get("/api/health", headers={"host": "localhost:8765"}).status_code == 200


def test_no_page_loads_third_party_scripts(client):
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404
    assert client.get("/api/openapi.json").status_code == 200


def test_without_a_built_ui_the_root_explains_itself(client):
    r = client.get("/")
    assert r.status_code == 200 and "has not been built" in r.text and "http" not in r.text.replace("/api/health", "")
    missing = client.get("/api/nope")
    assert missing.status_code == 404 and missing.json()["code"] == "not_found"
    assert client.post("/api/health").status_code == 405


def test_display_name_sanitising():
    assert safe_display_name("../../etc/passwd") == "passwd"
    assert safe_display_name("C:\\Users\\me\\song.wav") == "song.wav"
    assert safe_display_name("\\\\server\\share\\song.wav") == "song.wav"
    assert safe_display_name("back\\slash.wav") == "back\\slash.wav"  # a legal name outside Windows
    assert safe_display_name(" leading space.wav") == " leading space.wav"
    assert safe_display_name("new\nline\t.wav") == "new line .wav"
    assert safe_display_name("song\u202egnp.exe") == "songgnp.exe"  # no right-to-left override disguise
    assert safe_display_name("\u05e9\u05d9\u05e8.wav") == "\u05e9\u05d9\u05e8.wav"  # real right-to-left names are kept
    assert safe_display_name("   ") == "untitled" and safe_display_name("dir/..") == "untitled"
    assert safe_display_name("தமிழ் பண்.wav") == "தமிழ் பண்.wav"
    assert safe_display_name("a\x00b.wav") == "ab.wav"
    assert safe_display_name("") == "untitled"
    long = safe_display_name("x" * 400 + ".flac")
    assert len(long) == 200 and long.endswith("\u2026.flac")  # the extension survives shortening


def test_uploaded_name_cannot_choose_storage_path(client, media):
    body = upload(client, media["mono_s16"], name="../../escape.wav").json()
    assert body["display_name"] == "escape.wav"
    assert (client.app.state.workspace.root / body["file_id"] / "source.wav").is_file()


def test_long_names_do_not_raise_a_false_extension_warning(client, media):
    body = upload(client, media["mono_s16"], name="y" * 300 + ".wav").json()
    assert "extension_mismatch" not in {w["code"] for w in body["technical"]["analysis"]["warnings"]}


def test_error_messages_use_the_users_file_name(client, media):
    r = upload(client, media["garbage"], name="my recording.wav")
    detail = r.json()["detail"]
    assert r.status_code == 422 and "my recording.wav" in detail
    assert "source" not in detail and "/tmp" not in detail


def test_configuration_is_validated(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        create_app(max_upload_mb=0)
    monkeypatch.setenv("AWB_MAX_UPLOAD_MB", "lots")
    with pytest.raises(ValueError, match="AWB_MAX_UPLOAD_MB"):
        create_app()
    monkeypatch.setenv("AWB_MAX_UPLOAD_MB", "-5")
    with pytest.raises(ValueError):
        create_app()


def test_workspace_is_removed_on_shutdown_and_stale_ones_are_swept(tmp_path, media, monkeypatch):
    monkeypatch.setenv("AWB_MIN_FREE_MB", "0")
    parent = tmp_path / "ws"
    parent.mkdir()
    dead = parent / "audio-workbench-dead"
    dead.mkdir()
    proc = subprocess.Popen(["true"])
    proc.wait()
    (dead / OWNER_FILE).write_text(str(proc.pid))
    (dead / "source.wav").write_bytes(b"left behind by a crashed service")
    alive = parent / "audio-workbench-alive"
    alive.mkdir()
    (alive / OWNER_FILE).write_text(str(os.getppid()))
    unknown = parent / "audio-workbench-unknown"
    unknown.mkdir()
    other = parent / "something-else"
    other.mkdir()
    with make_client(tmp_path) as client:
        root = client.app.state.workspace.root
        assert root.parent == parent and (root / OWNER_FILE).read_text() == str(os.getpid())
        assert not dead.exists() and alive.exists() and unknown.exists() and other.exists()
        decoded(client, media["mono_s16"])
        assert len(list(root.iterdir())) == 2
    assert not root.exists()
    assert sweep_stale_workspaces(parent) == 0


def test_an_unexpected_error_is_a_problem_body_with_the_safe_headers(client, monkeypatch):
    def broken(**kwargs):
        raise RuntimeError("boom /secret/path")

    monkeypatch.setattr(client.app.state.jobs, "list", broken)
    r = client.get("/api/jobs")
    assert r.status_code == 500
    assert r.json() == {"detail": "The service failed unexpectedly; the service log has the details.",
                        "code": "internal_error", "job": None}
    assert "/secret/path" not in r.text
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"


def test_a_missing_asset_is_not_cached_for_a_year(tmp_path, monkeypatch):
    monkeypatch.setenv("AWB_MIN_FREE_MB", "0")
    ui = tmp_path / "ui"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text("<!doctype html><title>t</title>")
    with TestClient(create_app(static_dir=ui, workspace_parent=tmp_path / "ws", job_workers=0), base_url=BASE) as c:
        r = c.get("/assets/index-gone.js")
        assert r.status_code == 404 and r.headers["cache-control"] == "no-cache"


def test_unusual_methods_on_api_paths_get_true_answers(client, media):
    fid = opened(client, media["mono_s16"])
    r = client.request("TRACE", "/api/health")
    assert r.status_code == 405 and r.headers["allow"] == "GET" and r.json()["code"] == "method_not_allowed"
    r = client.request("PROPFIND", f"/api/files/{fid}")
    assert r.status_code == 405 and r.headers["allow"] == "DELETE, GET"
    r = client.request("TRACE", "/api/nothing/here")
    assert r.status_code == 404 and r.json()["code"] == "not_found"


def test_lost_decoded_audio_is_decoded_again_on_request(client, media):
    fid = decoded(client, media["mono_s16"])
    folder = client.app.state.workspace.root / fid
    assert client.get(f"/api/files/{fid}/waveform", params={"buckets": 64}).status_code == 200
    (folder / "pcm.f32").unlink()
    (folder / "peaks.f32").unlink()
    r = client.get(f"/api/files/{fid}/waveform", params={"buckets": 64})
    assert r.status_code == 409 and r.json()["code"] == "decode_not_started"
    r = client.get(f"/api/files/{fid}/waveform", params={"buckets": 64})
    assert r.status_code == 409 and "request it again" in r.json()["detail"]
    r = ensure(client, fid, "decode")
    assert r.status_code == 202 and r.json()["ready"] is False   # not "ready" for ever with no files
    run(client)
    assert client.get(f"/api/files/{fid}/waveform", params={"buckets": 64}).status_code == 200


def test_a_revalidated_asset_keeps_its_long_cache_life(tmp_path, monkeypatch):
    monkeypatch.setenv("AWB_MIN_FREE_MB", "0")
    ui = tmp_path / "ui"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text("<!doctype html><title>t</title>")
    (ui / "assets" / "app-abc.js").write_text("console.log(1)")
    with TestClient(create_app(static_dir=ui, workspace_parent=tmp_path / "ws", job_workers=0), base_url=BASE) as c:
        first = c.get("/assets/app-abc.js")
        r = c.get("/assets/app-abc.js", headers={"If-None-Match": first.headers["etag"]})
        assert r.status_code == 304 and r.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_methods_on_the_api_description_get_true_answers(client):
    r = client.request("TRACE", "/api/openapi.json")
    assert r.status_code == 405 and r.headers["allow"] == "GET, HEAD"
    r = client.post("/api/openapi.json")
    assert r.status_code == 405 and r.headers["allow"] == "GET, HEAD"


def _lose_samples(client, fid):
    (client.app.state.workspace.root / fid / "pcm.f32").unlink()


def test_lost_samples_are_noticed_by_every_request_not_only_a_fine_waveform(client, media):
    fid = decoded(client, media["mp3"])
    _lose_samples(client, fid)
    r = ensure(client, fid, "decode")
    assert r.status_code == 202 and r.json()["ready"] is False      # no "ready" for a cache with no samples
    run(client)
    assert client.get(f"/api/files/{fid}/waveform", params={"buckets": 64}).status_code == 200


@pytest.mark.parametrize("kind", ["spectrogram", "proxy"])
def test_a_job_that_finds_the_samples_lost_asks_for_the_decode_again(client, media, kind):
    fid = decoded(client, media["mp3"])
    ws = client.app.state.workspace
    of = ws._files[fid]
    pcm = of.pcm
    assert ensure(client, fid, kind).status_code == 202
    _lose_samples(client, fid)                                        # lost after the job was accepted
    run(client)
    job = client.get("/api/jobs").json()["jobs"][-1]
    assert job["kind"] == kind and job["state"] == "failed"
    assert job["error"]["code"] == "decode_not_started"
    assert of.pcm is None and pcm is not None                         # forgotten, so the decode is redone
    r = ensure(client, fid, "decode")
    assert r.status_code == 202 and r.json()["ready"] is False
    run(client)
    assert ensure(client, fid, kind).status_code == 202
    run(client)
    assert client.get("/api/jobs").json()["jobs"][-1]["state"] == "succeeded"
