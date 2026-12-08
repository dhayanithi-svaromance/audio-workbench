"""Folder scanning: one file at a time, failures isolated per file.

Files are discovered lazily and probed one by one, so memory use does not grow
with folder size. A corrupt or unreadable file produces an ``error`` record and
the scan continues.
"""

from __future__ import annotations

import os
from collections import defaultdict
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from . import __version__
from .decode import compute_waveform
from .media import scrub_paths, tool_version
from .probe import ProbeError, probe_file
from .schema import SCHEMA_VERSION

# Extensions considered by default. Detection itself never trusts the extension;
# this list only decides which files to *try*. Use all_files=True to probe everything.
DEFAULT_EXTENSIONS = {
    ".wav", ".wave", ".bwf", ".rf64", ".w64", ".aif", ".aiff", ".aifc", ".flac", ".mp3", ".aac",
    ".m4a", ".m4b", ".ogg", ".oga", ".opus", ".wma", ".wv", ".ape", ".caf", ".mka", ".ac3",
    ".eac3", ".amr", ".au", ".tta", ".mp4", ".mov", ".mkv", ".webm",
}


class ScanRecord(BaseModel):
    relative_path: str
    status: Literal["ok", "error"]
    error: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    container: str | None = None
    codec: str | None = None
    compression: str | None = None
    sample_rate_hz: int | None = None
    channels: int | None = None
    channel_layout: str | None = None
    stored_bit_depth: int | None = None
    decoder_sample_format: str | None = None
    bitrate_bps: int | None = None
    duration_seconds: float | None = None
    decoded_duration_seconds: float | None = None
    extension_check: str | None = None
    artwork: bool | None = None
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    warnings: list[str] = Field(default_factory=list)


class ScanSummary(BaseModel):
    file_count: int
    ok_count: int
    error_count: int
    total_duration_seconds: float
    containers: dict[str, int]
    sample_rates_hz: dict[str, int]
    channel_counts: dict[str, int]
    missing_title_count: int
    duplicate_groups: list[list[str]] = Field(
        description="Groups of files with identical SHA-256 (exact byte duplicates only)."
    )


class ScanReport(BaseModel):
    schema_version: str = SCHEMA_VERSION
    generator: dict[str, str] = Field(default_factory=lambda: {"name": "audio-workbench", "version": __version__})
    engine: str = "ffprobe"
    engine_version: str = ""
    parameters: dict[str, bool] = Field(default_factory=dict)
    summary: ScanSummary
    files: list[ScanRecord]


def iter_candidate_files(root: Path, *, recursive: bool, all_files: bool = False) -> Iterator[Path]:
    """Yield files under ``root`` in a stable order. Symlinked directories are not followed."""
    root = Path(root)
    if recursive:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for name in sorted(filenames):
                p = Path(dirpath) / name
                if _wanted(p, all_files):
                    yield p
    else:
        for p in sorted(root.iterdir()):
            if p.is_file() and _wanted(p, all_files):
                yield p


def _wanted(p: Path, all_files: bool) -> bool:
    if p.name.startswith("."):
        return False
    return all_files or p.suffix.lower() in DEFAULT_EXTENSIONS


def scan_file(path: Path, root: Path, *, compute_hash: bool, deep: bool) -> ScanRecord:
    rel = path.relative_to(root).as_posix()
    try:
        env = probe_file(path, compute_hash=compute_hash, display_name=rel)
    except (ProbeError, OSError) as exc:
        return ScanRecord(relative_path=rel, status="error", error=scrub_paths(str(exc), path) or type(exc).__name__)

    rep = env.analysis.results
    s = rep.audio_streams[0] if rep.audio_streams else None
    warnings = [w.code for w in env.analysis.warnings] + [e.code for e in env.analysis.errors]
    record = ScanRecord(
        relative_path=rel,
        status="ok" if s else "error",
        error=None if s else "no audio stream",
        size_bytes=rep.size_bytes,
        sha256=env.source.sha256,
        container=rep.container.format_name,
        codec=s.codec_name if s else None,
        compression=s.compression if s else None,
        sample_rate_hz=s.sample_rate_hz if s else None,
        channels=s.channels if s else None,
        channel_layout=s.channel_layout if s else None,
        stored_bit_depth=s.stored_bit_depth if s else None,
        decoder_sample_format=s.decoder_sample_format if s else None,
        bitrate_bps=s.bitrate_bps if s else None,
        duration_seconds=rep.container.duration_seconds,
        extension_check=rep.extension_check.status,
        artwork=bool(rep.artwork),
        title=rep.tags.get("title") or (s.tags.get("title") if s else None),
        artist=rep.tags.get("artist") or (s.tags.get("artist") if s else None),
        album=rep.tags.get("album") or (s.tags.get("album") if s else None),
        warnings=warnings,
    )
    if deep and s:
        try:
            wf = compute_waveform(path, env, target_buckets=16)
            record.decoded_duration_seconds = wf.analysis.results.decoded_duration_seconds
            record.warnings += [w.code for w in wf.analysis.warnings] + [e.code for e in wf.analysis.errors]
        except Exception as exc:  # noqa: BLE001 - a deep-check failure must not stop the batch
            record.warnings.append("deep_check_failed")
            record.error = scrub_paths(str(exc), path) or type(exc).__name__
    return record


def scan_folder(
    root: Path,
    *,
    recursive: bool = False,
    compute_hash: bool = True,
    deep: bool = False,
    all_files: bool = False,
    on_record: Callable[[int, ScanRecord], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> ScanReport:
    root = Path(root).resolve()
    if not root.is_dir():
        raise NotADirectoryError(root.name)
    records: list[ScanRecord] = []
    for i, path in enumerate(iter_candidate_files(root, recursive=recursive, all_files=all_files)):
        if should_cancel is not None and should_cancel():
            break
        try:
            rec = scan_file(path, root, compute_hash=compute_hash, deep=deep)
        except Exception as exc:  # noqa: BLE001 - last-resort isolation: one file never stops the batch
            rec = ScanRecord(relative_path=path.relative_to(root).as_posix(), status="error", error=type(exc).__name__)
        records.append(rec)
        if on_record:
            on_record(i, rec)
    return ScanReport(
        engine_version=tool_version("ffprobe"),
        parameters={"recursive": recursive, "sha256": compute_hash, "deep": deep, "all_files": all_files},
        summary=summarise(records),
        files=records,
    )


def summarise(records: list[ScanRecord]) -> ScanSummary:
    ok = [r for r in records if r.status == "ok"]
    by_hash: dict[str, list[str]] = defaultdict(list)
    for r in records:
        if r.sha256:
            by_hash[r.sha256].append(r.relative_path)

    def count(values: list[object]) -> dict[str, int]:
        out: dict[str, int] = defaultdict(int)
        for v in values:
            out["unknown" if v is None else str(v)] += 1
        return dict(sorted(out.items()))

    return ScanSummary(
        file_count=len(records),
        ok_count=len(ok),
        error_count=len(records) - len(ok),
        total_duration_seconds=round(sum(r.duration_seconds or 0.0 for r in ok), 6),
        containers=count([r.container for r in ok]),
        sample_rates_hz=count([r.sample_rate_hz for r in ok]),
        channel_counts=count([r.channels for r in ok]),
        missing_title_count=sum(1 for r in ok if not r.title),
        duplicate_groups=[sorted(paths) for paths in by_hash.values() if len(paths) > 1],
    )
