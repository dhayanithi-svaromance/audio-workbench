"""Command-line behaviour: exit status, one-line errors, safe output, report files."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import audio_workbench.cli as cli
from audio_workbench.cli import main, term_safe
from audio_workbench.export import read_csv
from audio_workbench.hashing import sha256_file
from audio_workbench.schema import SCHEMA_VERSION

from conftest import ffmpeg, sine
from wavefiles import fmt_extensible, riff_wave


def run(capsys, *argv: str) -> tuple[int, str, str]:
    """Run the CLI in-process. A traceback would surface as an exception and fail the test."""
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.fixture
def video_only(tmp_path) -> Path:
    out = tmp_path / "picture_only.mkv"
    ffmpeg("-f", "lavfi", "-i", "color=c=black:s=32x32:d=1", "-c:v", "mpeg4", str(out))
    return out


@pytest.fixture
def library(tmp_path, media) -> Path:
    root = tmp_path / "library"
    root.mkdir()
    shutil.copy(media["mono_s16"], root / "a_tone.wav")
    shutil.copy(media["garbage"], root / "b_corrupt.wav")
    shutil.copy(media["flac"], root / "c_tone.flac")
    (root / "notes.txt").write_text("not audio")
    return root


# --------------------------------------------------------------------------- #
# Text that reaches the terminal
# --------------------------------------------------------------------------- #


def test_term_safe_shows_control_characters_instead_of_sending_them():
    hostile = "a\x1b[2J\x1b[31mred\x07\r\nnew\tx\x9b2J\u202eevil\u2066" + chr(0xDCE9)
    shown = term_safe(hostile)
    assert shown == "a\\x1b[2J\\x1b[31mred\\x07\\r\\nnew\\tx\\x9b2J\\u202eevil\\u2066\\xe9"
    assert all(32 <= ord(ch) < 127 for ch in shown)


def test_term_safe_keeps_ordinary_text_in_any_script():
    text = "Señor Müller – 東京 தமிழ் 🎵 'quoted' 100%"
    assert term_safe(text) == text


def test_scan_progress_does_not_print_escape_sequences_from_file_names(tmp_path, media, capsys):
    shutil.copy(media["mono_s16"], tmp_path / "evil\x1b[2J\x1b[31m.wav")
    shutil.copy(media["mono_s16"], tmp_path / "two\nlines.wav")
    code, out, err = run(capsys, "scan", str(tmp_path))
    assert code == 0
    assert "\x1b" not in err and "evil\\x1b[2J\\x1b[31m.wav" in err
    assert "[2] ok  two\\nlines.wav" in err
    # The data keeps the exact names.
    assert [f["relative_path"] for f in json.loads(out)["files"]] == ["evil\x1b[2J\x1b[31m.wav", "two\nlines.wav"]


def test_probe_output_does_not_print_escape_sequences_from_names_or_tags(tmp_path, capsys):
    path = sine(tmp_path / "x\x1b[31m.flac", codec="flac", seconds=0.2, extra=("-metadata", "title=T\x1b]0;owned\x07"))
    code, out, err = run(capsys, "probe", str(path))
    assert code == 0
    assert "\x1b" not in out and "\x07" not in out
    # The probe report itself drops control characters from the name and from tags.
    assert "File:       x[31m.flac" in out and "Tag:        title = T]0;owned" in out


def test_file_name_that_is_not_utf8_does_not_crash_probe_or_scan(tmp_path, media, capsys):
    name = os.fsencode(tmp_path) + b"/caf\xe9.wav"
    try:
        with open(name, "wb") as fh:
            fh.write(media["mono_s16"].read_bytes())
    except (OSError, UnicodeError):
        pytest.skip("this file system does not accept file names that are not UTF-8")
    code, out, err = run(capsys, "probe", os.fsdecode(name), "--json")
    assert code == 0 and json.loads(out)["source"]["file_name"] == "caf\\xe9.wav"
    code, out, err = run(capsys, "probe", os.fsdecode(name))
    assert code == 0 and "caf\\xe9.wav" in out
    code, out, err = run(capsys, "scan", str(tmp_path), "--csv", str(tmp_path / "out.csv"), "--json", str(tmp_path / "o.json"))
    assert code == 0
    assert read_csv(tmp_path / "out.csv")[0].relative_path == "caf\\xe9.wav"
    assert json.loads((tmp_path / "o.json").read_text(encoding="utf-8"))["summary"]["ok_count"] == 1


# --------------------------------------------------------------------------- #
# probe
# --------------------------------------------------------------------------- #


def test_probe_ok(media, capsys):
    code, out, err = run(capsys, "probe", str(media["mono_s16"]))
    assert code == 0 and err == ""
    assert "pcm_s16le [lossless]  44100 Hz  1 ch" in out
    assert "bitrate: 705600 bps (declared by the stream)" in out


def test_probe_deep_without_audio_stream_is_a_finding_not_a_traceback(video_only, capsys):
    code, out, err = run(capsys, "probe", str(video_only), "--deep")
    assert code == 1
    assert "[error] no_audio_stream" in out
    assert "Decoded:    not checked. There is no audio stream to decode." in out
    assert "Traceback" not in out + err

    code, out, err = run(capsys, "probe", str(video_only), "--deep", "--json")
    data = json.loads(out)
    assert code == 1 and data["decode_check"] is None
    assert data["decode_check_skipped"] == "There is no audio stream to decode."


def test_probe_exit_status_reflects_error_findings(video_only, media, tmp_path, capsys):
    assert run(capsys, "probe", str(video_only))[0] == 1  # used to be 0 despite [error] no_audio_stream
    cut = tmp_path / "cut.wav"
    cut.write_bytes(media["mono_s16"].read_bytes()[:40_000])
    code, out, err = run(capsys, "probe", str(cut))
    assert code == 1 and "[error] truncated_data" in out
    assert run(capsys, "probe", str(media["flac"]), "--deep")[0] == 0


def test_probe_deep_exit_status_reflects_decode_errors(tmp_path, media, capsys):
    data = media["flac"].read_bytes()
    broken = tmp_path / "destroyed.flac"
    broken.write_bytes(data[:200] + bytes(len(data) - 200))
    assert run(capsys, "probe", str(broken))[0] == 0  # the header is fine
    code, out, err = run(capsys, "probe", str(broken), "--deep")
    assert code == 1 and "[error]" in out


@pytest.mark.parametrize(
    ("make", "expected"),
    [
        (lambda d: d / "nope.wav", "error: nope.wav: file not found\n"),
        (lambda d: d, None),
    ],
)
def test_probe_missing_file_or_folder_says_why_in_one_line(tmp_path, capsys, make, expected):
    target = make(tmp_path)
    code, out, err = run(capsys, "probe", str(target))
    assert code == 1 and out == ""
    assert err == (expected or f"error: {tmp_path.name}: this is a folder, not a file\n")
    assert str(tmp_path.parent) not in err


def test_probe_unreadable_content_is_one_line_without_paths(media, capsys):
    code, out, err = run(capsys, "probe", str(media["garbage"]), "--deep", "--json")
    assert code == 1 and out == ""
    assert err.startswith("error: garbage.wav: ") and err.count("\n") == 1
    assert str(media["garbage"].parent) not in err


def test_probe_json_is_the_documented_envelope_at_top_level(media, capsys):
    code, out, err = run(capsys, "probe", str(media["flac"]), "--json")
    data = json.loads(out)
    assert code == 0
    assert data["schema_version"] == SCHEMA_VERSION
    assert {"generator", "source", "analysis"} <= set(data) and "technical" not in data
    assert "decode_check" not in data
    assert data["analysis"]["engine"] and data["analysis"]["method"] and data["analysis"]["limitations"]


def test_probe_deep_json_keeps_the_provenance_of_the_decode_check(media, capsys):
    code, out, err = run(capsys, "probe", str(media["flac"]), "--deep", "--json")
    check = json.loads(out)["decode_check"]
    assert code == 0
    for key in ("engine", "engine_version", "method", "limitations", "preprocessing", "warnings", "errors"):
        assert key in check, key
    assert check["engine"] and check["method"] and check["limitations"]
    assert check["results"]["decoded_duration_seconds"] == pytest.approx(2.0)
    assert "peaks" not in check["results"]  # the check, not the waveform


def test_probe_labels_an_estimated_duration(tmp_path, capsys):
    path = tmp_path / "raw.aac"
    ffmpeg("-f", "lavfi", "-i", "sine=d=2", "-c:a", "aac", "-f", "adts", str(path))
    code, out, err = run(capsys, "probe", str(path))
    assert code == 0
    assert "ESTIMATED by FFprobe from the bitrate" in out
    assert "[warning] duration_estimated" in out


def test_probe_prints_unknown_instead_of_zero(tmp_path, media, capsys):
    stub = tmp_path / "stub.flac"
    stub.write_bytes(media["flac"].read_bytes()[:3])
    code, out, err = run(capsys, "probe", str(stub))
    stream_line = next(line for line in out.splitlines() if line.startswith("Stream 0:"))
    assert "flac [lossless]  unknown  unknown (layout not declared)" in stream_line
    assert " 0 Hz" not in stream_line and " 0 ch" not in stream_line


def test_usage_errors_exit_with_2(capsys):
    for argv in (["probe"], ["scan"], ["scan", ".", "--jobs", "0"], ["scan", ".", "--jobs", "many"], ["frobnicate"]):
        with pytest.raises(SystemExit) as excinfo:
            main(argv)
        assert excinfo.value.code == 2
    capsys.readouterr()


# --------------------------------------------------------------------------- #
# scan: reports are never written over anything by accident
# --------------------------------------------------------------------------- #


def test_scan_exit_status_and_summary(library, capsys):
    code, out, err = run(capsys, "scan", str(library))
    assert code == 0  # per-file errors are in the report, not in the exit status
    assert "[2] ERR b_corrupt.wav" in err
    assert "3 file(s): 2 ok, 1 error(s)" in err
    assert "1 skipped (not a known media extension; use --all-files)" in err
    data = json.loads(out)
    assert data["summary"]["skipped_by_extension_count"] == 1
    assert str(library) not in out + err


def test_scan_quiet_prints_no_progress_lines(library, capsys):
    code, out, err = run(capsys, "scan", str(library), "-q")
    assert code == 0 and err.count("\n") == 1 and "[1]" not in err


def test_scan_refuses_to_replace_an_existing_report_without_force(library, tmp_path, capsys):
    out_csv = tmp_path / "report.csv"
    out_csv.write_text("last month's report")
    code, out, err = run(capsys, "scan", str(library), "--csv", str(out_csv))
    assert code == 2
    assert err == "error: --csv: 'report.csv' already exists. Use --force to replace it, or choose another name\n"
    assert out_csv.read_text() == "last month's report"

    code, out, err = run(capsys, "scan", str(library), "--csv", str(out_csv), "--force")
    assert code == 0
    assert [r.relative_path for r in read_csv(out_csv)] == ["a_tone.wav", "b_corrupt.wav", "c_tone.flac"]
    assert sorted(os.listdir(tmp_path)) == ["library", "report.csv"]  # no temporary file left


@pytest.mark.parametrize("flag", ["--csv", "--json"])
@pytest.mark.parametrize("force", [False, True])
def test_scan_never_writes_a_report_over_a_file_it_scans(library, capsys, flag, force):
    source = library / "a_tone.wav"
    before = sha256_file(source)
    code, out, err = run(capsys, "scan", str(library), flag, str(source), *(["--force"] if force else []))
    assert code == 2
    assert "is one of the files this scan reads" in err and "[1]" not in err  # refused before any work
    assert sha256_file(source) == before


def test_scan_never_writes_over_a_scanned_file_reached_through_a_link_or_relative_path(library, tmp_path, capsys, monkeypatch):
    source = library / "c_tone.flac"
    before = sha256_file(source)
    link = tmp_path / "innocent.csv"
    link.symlink_to(source)
    assert run(capsys, "scan", str(library), "--csv", str(link), "--force")[0] == 2
    monkeypatch.chdir(library)
    assert run(capsys, "scan", ".", "--json", "c_tone.flac", "--force")[0] == 2
    assert run(capsys, "scan", ".", "--all-files", "--json", "notes.txt", "--force")[0] == 2
    assert sha256_file(source) == before and (library / "notes.txt").read_text() == "not audio"


def test_scan_never_writes_a_report_over_a_media_file_elsewhere(library, tmp_path, media, capsys):
    other = tmp_path / "master.wav"
    shutil.copy(media["mono_s16"], other)
    before = sha256_file(other)
    code, out, err = run(capsys, "scan", str(library), "--csv", str(other), "--force")
    assert code == 2 and "has a media file extension" in err
    assert sha256_file(other) == before


def test_scan_rejects_unusable_report_paths_before_scanning(library, tmp_path, capsys):
    cases = {
        str(tmp_path / "no_such_folder" / "r.csv"): "the folder for 'r.csv' does not exist",
        str(tmp_path): "is a folder, not a file",
    }
    for value, message in cases.items():
        code, out, err = run(capsys, "scan", str(library), "--csv", value)
        assert code == 2 and message in err
        assert "[1]" not in err and err.count("\n") == 1  # nothing was scanned, one line, no traceback
        assert str(tmp_path) not in err
    same = str(tmp_path / "r.out")
    code, out, err = run(capsys, "scan", str(library), "--csv", same, "--json", same)
    assert code == 2 and "name the same file" in err


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs POSIX permissions, not root")
def test_scan_rejects_a_report_folder_without_write_permission_before_scanning(library, tmp_path, capsys):
    locked = tmp_path / "read_only"
    locked.mkdir()
    os.chmod(locked, 0o555)
    try:
        code, out, err = run(capsys, "scan", str(library), "--json", str(locked / "r.json"))
    finally:
        os.chmod(locked, 0o755)
    assert code == 2 and "no permission to write" in err and "[1]" not in err


def test_finished_scan_is_not_lost_when_the_report_cannot_be_written(library, tmp_path, capsys, monkeypatch):
    def disk_full(path, text, *, overwrite=False):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cli, "write_text", disk_full)
    code, out, err = run(capsys, "scan", str(library), "-q", "--csv", str(tmp_path / "r.csv"))
    assert code == 1
    assert "error: could not write 'r.csv': No space left on device" in err
    assert "Traceback" not in err and str(tmp_path) not in err
    assert json.loads(out)["summary"]["file_count"] == 3  # the result is handed over on stdout


def test_scan_not_a_folder_and_missing_tool_are_one_line_errors(library, tmp_path, capsys, monkeypatch):
    code, out, err = run(capsys, "scan", str(library / "a_tone.wav"))
    assert (code, err) == (2, "error: not a folder: a_tone.wav\n")
    monkeypatch.setenv("AWB_FFPROBE", str(tmp_path / "missing-ffprobe"))
    code, out, err = run(capsys, "scan", str(library))
    assert code == 1 and out == ""
    assert err.startswith("error: AWB_FFPROBE points to a missing file") and err.count("\n") == 1


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs POSIX permissions, not root")
def test_scan_of_an_unreadable_folder_is_a_one_line_error(tmp_path, capsys):
    root = tmp_path / "private"
    root.mkdir()
    os.chmod(root, 0)
    try:
        code, out, err = run(capsys, "scan", str(root))
    finally:
        os.chmod(root, 0o755)
    assert (code, out, err) == (1, "", "error: cannot read folder 'private': Permission denied\n")


def test_scan_jobs_option_does_not_change_the_report(library, tmp_path, capsys):
    for jobs in ("1", "6"):
        assert run(capsys, "scan", str(library), "-q", "-j", jobs, "--json", str(tmp_path / f"j{jobs}.json"))[0] == 0
    one, six = (json.loads((tmp_path / f"j{j}.json").read_text()) for j in ("1", "6"))
    assert one["files"] == six["files"] and one["summary"] == six["summary"]
    assert (one["parameters"]["jobs"], six["parameters"]["jobs"]) == (1, 6)


# --------------------------------------------------------------------------- #
# Interruption
# --------------------------------------------------------------------------- #


def test_keyboard_interrupt_is_exit_130_without_a_traceback(library, capsys, monkeypatch):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "scan_folder", interrupted)
    code, out, err = run(capsys, "scan", str(library))
    assert code == 130 and err == "interrupted\n"


def test_cancelled_scan_still_writes_what_it_finished(library, tmp_path, capsys, monkeypatch):
    real = cli.scan_folder

    def cancel_after_first(root, **kwargs):
        seen: list[object] = []
        progress = kwargs.pop("on_record")
        kwargs.pop("should_cancel")

        def on_record(i, record):
            seen.append(record)
            progress(i, record)

        return real(root, on_record=on_record, should_cancel=lambda: bool(seen), **kwargs)

    monkeypatch.setattr(cli, "scan_folder", cancel_after_first)
    out_json = tmp_path / "partial.json"
    code, out, err = run(capsys, "scan", str(library), "-j", "1", "--json", str(out_json))
    assert code == 130
    assert "INTERRUPTED, the report is partial" in err
    data = json.loads(out_json.read_text())
    assert data["cancelled"] is True and [f["relative_path"] for f in data["files"]] == ["a_tone.wav"]


@pytest.mark.skipif(os.name == "nt", reason="sends SIGINT to a process group")
@pytest.mark.parametrize("jobs", ["1", "3"])
def test_ctrl_c_during_a_scan_keeps_the_finished_files(tmp_path, jobs):
    root = tmp_path / "many"
    root.mkdir()
    first = sine(root / "f000.wav", seconds=0.3)
    total = 400
    for i in range(1, total):
        shutil.copy(first, root / f"f{i:03d}.wav")
    out_json, out_csv = tmp_path / "partial.json", tmp_path / "partial.csv"
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "audio_workbench.cli", "scan", str(root), "--deep", "-j", jobs,
         "--json", str(out_json), "--csv", str(out_csv)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, start_new_session=True,
    )
    try:
        assert proc.stderr is not None
        line = proc.stderr.readline()  # the first file is done: the scan is under way
        assert line.startswith("[1] ok")
        time.sleep(0.2)
        os.killpg(proc.pid, signal.SIGINT)  # what Ctrl-C does: the children get the signal too
        out, err = proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    assert proc.returncode == 130, err[-2000:]
    assert "Traceback" not in err and "INTERRUPTED, the report is partial" in err
    data = json.loads(out_json.read_text())
    names = [f["relative_path"] for f in data["files"]]
    assert data["cancelled"] is True
    assert 1 <= len(names) < total
    assert names == [f"f{i:03d}.wav" for i in range(len(names))]  # a clean prefix, in order
    # No file is recorded as damaged just because its decoder was interrupted.
    assert all(f["status"] == "ok" for f in data["files"])
    assert [r.relative_path for r in read_csv(out_csv)] == names
    assert sorted(os.listdir(tmp_path)) == ["many", "partial.csv", "partial.json"]


# --------------------------------------------------------------------------- #
# serve
# --------------------------------------------------------------------------- #


def test_serve_rejects_limits_that_make_no_sense(capsys, monkeypatch):
    code, out, err = run(capsys, "serve", "--max-upload-mb", "0")
    assert code == 2 and "max_upload_mb" in err and "Traceback" not in err
    monkeypatch.setenv("AWB_MAX_UPLOAD_MB", "abc")
    code, out, err = run(capsys, "serve")
    assert code == 2 and "AWB_MAX_UPLOAD_MB" in err and len(err.strip().splitlines()) == 1
    with pytest.raises(SystemExit) as stop:
        main(["serve", "--port", "70000"])
    assert stop.value.code == 2


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_health(port: int, proc: subprocess.Popen, seconds: float = 60.0) -> dict:
    import urllib.request

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        assert proc.poll() is None, proc.stderr.read().decode() if proc.stderr else "service exited"
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1) as r:
                return json.loads(r.read())
        except OSError:
            time.sleep(0.1)
    raise AssertionError("the service did not start")


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="POSIX signals only")
@pytest.mark.parametrize("sig", ["SIGHUP", "SIGTERM", "SIGINT"])
def test_serve_stops_cleanly_and_removes_its_workspace(tmp_path, media, sig):
    """Closing the terminal (SIGHUP) must clean up exactly like Ctrl-C: no audio left on disk."""
    import urllib.request

    port = _free_port()
    env = {**os.environ, "AWB_WORKSPACE_DIR": str(tmp_path / "ws"), "AWB_MIN_FREE_MB": "0"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "audio_workbench.cli", "serve", "--port", str(port)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )
    try:
        health = _wait_for_health(port, proc)
        assert health["status"] == "ok"
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/files?name=tone.wav", data=media["mono_s16"].read_bytes(),
            headers={"Content-Type": "application/octet-stream"}, method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as r:
            assert r.status == 201
        workspaces = list((tmp_path / "ws").iterdir())
        assert len(workspaces) == 1 and any(p.is_dir() for p in workspaces[0].iterdir())
        proc.send_signal(getattr(signal, sig))
        code = proc.wait(timeout=30)  # generous for a busy CI runner; it normally stops within 2 s
        # The server stops in order either way; after Ctrl-C or TERM it then reports the signal (130 or the signal itself).
        assert code == 0 if sig == "SIGHUP" else code in (0, 130, 143, -signal.SIGTERM), code
        assert list((tmp_path / "ws").iterdir()) == []
        banner = proc.stderr.read().decode()
        assert f"http://127.0.0.1:{port}" in banner and "Traceback" not in banner
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for stream in (proc.stdout, proc.stderr):
            if stream:
                stream.close()


def test_probe_prints_tags_that_ogg_keeps_on_the_stream(tmp_path, capsys):
    path = tmp_path / "tagged.opus"
    ffmpeg("-f", "lavfi", "-i", "sine=440:d=1", "-c:a", "libopus", "-metadata", "title=தமிழ் பாடல்", str(path))
    code, out, err = run(capsys, "probe", str(path), "--no-hash")
    assert code == 0 and "Tag (stream 0): title = தமிழ் பாடல்" in out

# --------------------------------------------------------------------------- #
# Review round: wrong decode results, paths in errors, links to scanned files
# --------------------------------------------------------------------------- #


def test_probe_deep_does_not_print_a_decode_made_with_the_wrong_decoder(tmp_path, capsys, monkeypatch):
    path = tmp_path / "ext16in32.wav"  # 4,800 frames = 0.1 s; FFmpeg's own decoder choice yields 9,600
    path.write_bytes(riff_wave(fmt_extensible(1, 48000, 32, 16), bytes(4800 * 4)))
    monkeypatch.setattr("audio_workbench.scan.decode_applies_override", lambda: False)
    code, out, err = run(capsys, "probe", "--no-hash", "--deep", str(path))
    assert "9,600 frames" not in out and "0.200000 s" not in out
    assert "Decoded:    not checked." in out and "has to be decoded as 'pcm_s32le'" in out
    assert code == 1  # a deep check was asked for and could not be given
    code, out, err = run(capsys, "probe", "--no-hash", "--deep", "--json", str(path))
    data = json.loads(out)
    assert data["decode_check"] is None and "was not run" in data["decode_check_skipped"]
    assert code == 1
    # Without --deep the file is simply reported, with the corrected decoder named.
    code, out, err = run(capsys, "probe", "--no-hash", str(path))
    assert code == 0 and "decoder override: pcm_s32le" in out


def test_probe_deep_of_16_in_32_never_states_the_wrong_length(tmp_path, capsys):
    """Against the real decode step, whichever state it is in."""
    path = tmp_path / "ext16in32.wav"
    path.write_bytes(riff_wave(fmt_extensible(1, 48000, 32, 16), bytes(4800 * 4)))
    code, out, err = run(capsys, "probe", "--no-hash", "--deep", str(path))
    assert "9,600 frames" not in out
    assert "Decoded:    4,800 frames = 0.100000 s" in out or "Decoded:    not checked." in out


@pytest.mark.parametrize("name", ["esc\x1bbad.wav", "plain.wav"])
def test_probe_error_names_the_file_once_and_never_its_folder(tmp_path, media, capsys, name):
    folder = tmp_path / "ctl\x01dir"
    folder.mkdir()
    shutil.copy(media["garbage"], folder / name)
    code, out, err = run(capsys, "probe", "--no-hash", str(folder / name))
    assert code == 1 and out == ""
    assert err == f"error: {term_safe(name)}: Invalid data found when processing input\n"
    assert str(tmp_path) not in err and "file:" not in err


def test_scan_of_a_folder_with_a_control_character_exports_no_absolute_path(tmp_path, media, capsys):
    root = tmp_path / "ctl\x01dir"
    root.mkdir()
    shutil.copy(media["garbage"], root / "x.wav")
    out_json, out_csv = tmp_path / "r.json", tmp_path / "r.csv"
    code, out, err = run(capsys, "scan", str(root), "--json", str(out_json), "--csv", str(out_csv))
    assert code == 0
    for text in (out_json.read_text(), out_csv.read_text(), err):
        assert str(tmp_path) not in text and "ctl?dir" not in text and "file:" not in text
    assert json.loads(out_json.read_text())["files"][0]["error"] == "x.wav: Invalid data found when processing input"


@pytest.mark.parametrize("flag", ["--csv", "--json"])
def test_scan_never_writes_over_a_file_that_a_link_in_the_folder_leads_to(tmp_path, media, capsys, flag):
    root = tmp_path / "music"
    root.mkdir()
    master = tmp_path / "elsewhere" / "master.dat"  # outside the folder, no media extension
    master.parent.mkdir()
    shutil.copy(media["mono_s16"], master)
    before = sha256_file(master)
    (root / "link.wav").symlink_to(master)
    code, out, err = run(capsys, "scan", str(root), "-q", flag, str(master), "--force")
    assert code == 2 and "is one of the files this scan reads" in err
    assert sha256_file(master) == before
    # A hard link to a scanned file is the same file as well.
    twin = tmp_path / "elsewhere" / "twin.dat"
    try:
        os.link(root / "link.wav", twin, follow_symlinks=True)
    except (OSError, NotImplementedError):
        return
    assert run(capsys, "scan", str(root), "-q", flag, str(twin), "--force")[0] == 2
    assert sha256_file(master) == before


def test_report_is_not_written_over_a_file_the_scan_turned_out_to_read(tmp_path, media, capsys):
    # The check before the scan can be overtaken (a link created while the scan runs); the
    # files that were really opened are checked again before anything is written.
    root = tmp_path / "music"
    root.mkdir()
    master = tmp_path / "master.dat"
    shutil.copy(media["mono_s16"], master)
    before = sha256_file(master)
    (root / "link.wav").symlink_to(master)
    report = cli.scan_folder(root, compute_hash=False)
    failed = cli._write_reports(report, {"--json": master}, force=True)
    captured = capsys.readouterr()
    assert failed is True and sha256_file(master) == before
    assert "one of the files this scan read" in captured.err
    assert json.loads(captured.out)["files"][0]["relative_path"] == "link.wav"  # the result is not lost


def test_json_on_the_terminal_cannot_reorder_or_control_what_is_shown(tmp_path, media, capsys):
    name = "bidi_‮gnp.flac"
    path = tmp_path / name
    shutil.copy(media["flac"], path)
    code, out, err = run(capsys, "probe", "--no-hash", "--json", str(path))
    assert code == 0
    assert "‮" not in out and "\\u202e" in out
    assert json.loads(out)["source"]["file_name"] == name  # same data, only written safely
    tamil = tmp_path / "பாடல்.flac"
    shutil.copy(media["flac"], tamil)
    code, out, err = run(capsys, "probe", "--no-hash", "--json", str(tamil))
    assert "பாடல்.flac" in out  # ordinary text stays readable


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full")
@pytest.mark.parametrize("command", [["probe", "--json"], ["probe"]])
def test_a_report_that_could_not_be_written_is_a_failure(media, command):
    with open("/dev/full", "w") as full:
        proc = subprocess.run(
            [sys.executable, "-m", "audio_workbench.cli", *command, "--no-hash", str(media["flac"])],
            stdout=full, stderr=subprocess.PIPE, timeout=120,
        )
    err = proc.stderr.decode()
    assert proc.returncode == 1, err
    assert "could not write to standard output" in err and "Traceback" not in err and "Exception ignored" not in err


def test_a_folder_given_as_dot_is_named(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, out, err = run(capsys, "probe", ".")
    assert code == 1 and err.startswith("error: .: ")


def test_scan_json_handed_over_on_stdout_is_terminal_safe(tmp_path, media, capsys, monkeypatch):
    root = tmp_path / "lib"
    root.mkdir()
    shutil.copy(media["mono_s16"], root / "a\u202ebc\x7f\x9b.wav")

    def disk_full(path, text, *, overwrite=False):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cli, "write_text", disk_full)
    code, out, err = run(capsys, "scan", str(root), "-q", "--no-hash", "--json", str(tmp_path / "r.json"))
    assert code == 1
    for raw in ("\u202e", "\x7f", "\x9b"):
        assert raw not in out
    assert "\\u202e" in out
    assert json.loads(out)["summary"]["file_count"] == 1


def test_scan_json_on_stdout_escapes_c1_and_del(tmp_path, media, capsys):
    root = tmp_path / "lib"
    root.mkdir()
    shutil.copy(media["mono_s16"], root / "x\x7fy\x85z.wav")
    code, out, err = run(capsys, "scan", str(root), "-q", "--no-hash")
    assert code == 0
    assert "\x7f" not in out and "\x85" not in out
    assert json.loads(out)["files"][0]["relative_path"] == "x\x7fy\x85z.wav"
