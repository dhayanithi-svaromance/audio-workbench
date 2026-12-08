import json
import shutil

import pytest

from audio_workbench.export import csv_to_records, scan_to_csv, scan_to_json
from audio_workbench.scan import scan_folder


@pytest.fixture
def folder(tmp_path, media):
    root = tmp_path / "library"
    (root / "nested").mkdir(parents=True)
    shutil.copy(media["mono_s16"], root / "a_tone.wav")
    shutil.copy(media["mono_s16"], root / "b_duplicate.wav")  # exact duplicate
    shutil.copy(media["garbage"], root / "c_corrupt.wav")
    shutil.copy(media["mp3_named_wav"], root / "d_mislabelled.wav")
    shutil.copy(media["flac"], root / "nested" / "e_nested.flac")
    (root / "notes.txt").write_text("not audio")  # ignored: not a media extension
    return root


def test_non_recursive_scan_continues_after_corrupt_file(folder):
    report = scan_folder(folder)
    paths = [r.relative_path for r in report.files]
    assert paths == ["a_tone.wav", "b_duplicate.wav", "c_corrupt.wav", "d_mislabelled.wav"]
    by = {r.relative_path: r for r in report.files}
    assert by["c_corrupt.wav"].status == "error" and by["c_corrupt.wav"].error
    assert by["d_mislabelled.wav"].status == "ok"  # failure before it did not stop the batch
    assert "extension_mismatch" in by["d_mislabelled.wav"].warnings
    assert report.summary.error_count == 1 and report.summary.ok_count == 3


def test_recursive_scan_requires_opt_in(folder):
    report = scan_folder(folder, recursive=True)
    assert "nested/e_nested.flac" in [r.relative_path for r in report.files]


def test_duplicates_by_hash(folder):
    report = scan_folder(folder)
    assert report.summary.duplicate_groups == [["a_tone.wav", "b_duplicate.wav"]]


def test_deep_scan_reports_decoded_duration(folder):
    report = scan_folder(folder, deep=True)
    tone = next(r for r in report.files if r.relative_path == "a_tone.wav")
    assert tone.decoded_duration_seconds == pytest.approx(2.0)


def test_cancellation_keeps_completed_records(folder):
    seen = []
    report = scan_folder(folder, on_record=lambda i, r: seen.append(r), should_cancel=lambda: len(seen) >= 2)
    assert len(report.files) == 2


def test_csv_round_trip(folder):
    report = scan_folder(folder, recursive=True)
    text = scan_to_csv(report)
    assert csv_to_records(text) == report.files


def test_json_is_valid_and_has_no_absolute_paths(folder):
    report = scan_folder(folder, recursive=True)
    text = scan_to_json(report)
    data = json.loads(text)
    assert data["schema_version"] == "1.0"
    assert data["summary"]["file_count"] == 5
    assert str(folder) not in text
    assert str(folder) not in scan_to_csv(report)
