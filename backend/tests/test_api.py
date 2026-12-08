import subprocess
import shutil

import pytest
from fastapi.testclient import TestClient

from audio_workbench.api.app import create_app
from audio_workbench.api.workspace import safe_display_name
from audio_workbench.hashing import sha256_file

OCTET = {"content-type": "application/octet-stream"}


@pytest.fixture
def client(tmp_path):
    app = create_app(max_upload_mb=1, static_dir=tmp_path / "no-ui")
    with TestClient(app) as c:
        yield c


def upload(client, path, name=None):
    return client.post("/api/files", params={"name": name or path.name}, content=path.read_bytes(), headers=OCTET)


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["processing"] == "local"
    assert body["tools"]["ffprobe"] and body["tools"]["ffmpeg"]


def test_open_probe_waveform_and_close(client, media):
    src = media["stereo_s24"]
    before = sha256_file(src)
    r = upload(client, src)
    assert r.status_code == 201, r.text
    body = r.json()
    fid = body["file_id"]
    tech = body["technical"]
    assert tech["source"]["sha256"] == before
    assert tech["analysis"]["results"]["audio_streams"][0]["sample_rate_hz"] == 48000
    assert body["playback"]["kind"] == "original"

    wf = client.get(f"/api/files/{fid}/waveform", params={"buckets": 200}).json()
    assert wf["analysis"]["results"]["decoded_frames"] == 96000
    assert len(wf["analysis"]["results"]["peaks"]) == 2

    assert client.get("/api/files").json()[0]["file_id"] == fid
    assert client.delete(f"/api/files/{fid}").status_code == 204
    assert client.get(f"/api/files/{fid}").status_code == 404
    assert sha256_file(src) == before  # original untouched


def test_original_supports_range_requests(client, media):
    fid = upload(client, media["mono_s16"]).json()["file_id"]
    r = client.get(f"/api/files/{fid}/original", headers={"range": "bytes=0-99"})
    assert r.status_code == 206
    assert len(r.content) == 100
    assert r.headers["content-type"] == "audio/wav"


def test_lossy_file_plays_through_flac_proxy(client, media, tmp_path):
    body = upload(client, media["mp3"]).json()
    assert body["playback"]["kind"] == "decoded_proxy"
    r = client.get(body["playback"]["url"])
    assert r.status_code == 200 and r.headers["content-type"] == "audio/flac"
    proxy = tmp_path / "proxy.flac"
    proxy.write_bytes(r.content)
    out = subprocess.run(
        [shutil.which("ffprobe"), "-v", "error", "-show_entries", "stream=codec_name,duration_ts",
         "-of", "csv=p=0", str(proxy)], capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert out.startswith("flac,")
    assert int(out.split(",")[1]) == 2 * 44100  # same sample count as the analysis timeline


def test_rejects_wrong_content_type(client, media):
    r = client.post("/api/files", params={"name": "x.wav"}, content=b"abc", headers={"content-type": "text/plain"})
    assert r.status_code == 415


def test_rejects_oversized_upload(client):
    r = client.post("/api/files", params={"name": "big.wav"}, content=b"\0" * (1024 * 1024 + 1), headers=OCTET)
    assert r.status_code == 413
    assert client.get("/api/files").json() == []


def test_rejects_unreadable_and_empty(client, media):
    r = upload(client, media["garbage"])
    assert r.status_code == 422
    assert "Not readable" in r.json()["detail"]
    assert upload(client, media["empty"]).status_code == 400
    assert client.get("/api/files").json() == []


def test_rejects_foreign_host_header(client):
    r = client.get("/api/health", headers={"host": "evil.example"})
    assert r.status_code == 400


def test_display_name_sanitising():
    assert safe_display_name("../../etc/passwd") == "passwd"
    assert safe_display_name("C:\\Users\\me\\song.wav") == "song.wav"
    assert safe_display_name("தமிழ் பண்.wav") == "தமிழ் பண்.wav"
    assert safe_display_name("a\x00b.wav") == "ab.wav"
    assert safe_display_name("") == "untitled"


def test_uploaded_name_cannot_choose_storage_path(client, media):
    body = upload(client, media["mono_s16"], name="../../escape.wav").json()
    assert body["display_name"] == "escape.wav"


def test_static_ui_not_mounted_without_build(client):
    assert client.get("/").status_code == 404




def test_error_messages_use_the_users_file_name(client, media):
    r = upload(client, media["garbage"], name="my recording.wav")
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert "my recording.wav" in detail
    assert "source" not in detail and "/tmp" not in detail
