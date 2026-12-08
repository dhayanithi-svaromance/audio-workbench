"""Folder scanning: failures isolated per file, report order always the folder order.

Files are discovered lazily and probed independently, a few at a time (``jobs``); the
audio itself is never loaded into memory. A corrupt, unreadable or special file
produces an ``error`` record and the scan continues, and so does a sub-folder that
cannot be listed. One record of roughly 3 kB is kept per file until the report is
written.
"""

from __future__ import annotations

import inspect
import os
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field, PrivateAttr

from . import __version__
from . import decode as _decode
from .decode import Cancelled, compute_waveform
from .media import MediaToolError, display_text, find_tool, scrub_paths, tool_version
from .probe import FORMAT_EXTENSIONS, ProbeError, probe_file, sanitize_text
from .schema import SCHEMA_VERSION, AudioStreamInfo

# Audio extensions FFprobe reads for which probe.FORMAT_EXTENSIONS has no rule.
EXTRA_SCAN_EXTENSIONS = frozenset({".dff", ".wsd", ".ra", ".rm", ".aa", ".aax", ".qcp", ".sph", ".8svx", ".adx", ".sds"})

# Extensions considered by default. Detection itself never trusts the extension;
# this list only decides which files to *try*. It is derived from the probe's own
# extension table so the two cannot drift apart. Use all_files=True to probe everything.
DEFAULT_EXTENSIONS = frozenset().union(*FORMAT_EXTENSIONS.values()) | EXTRA_SCAN_EXTENSIONS

MAX_JOBS = 32
MAX_ERROR_CHARS = 2000

SCAN_METHOD = (
    "Each file is probed independently with FFprobe (content detection; the extension only selects which "
    "files are tried) plus Audio Workbench's own container header check. With 'sha256' the whole file is "
    "hashed to find exact duplicates. With 'deep' the first audio stream is decoded completely with FFmpeg "
    "to check that it decodes and how long it is."
)
SCAN_LIMITATIONS = [
    "Without all_files only files with a known media extension are probed; the number skipped is in "
    "summary.skipped_by_extension_count. Names starting with a dot are skipped (summary.skipped_hidden_count), "
    "and symbolic links to folders are not followed.",
    "Without deep, a file is 'ok' when its header could be read and no header-level error was found; "
    "damage inside the audio data is only found by the deep check.",
    "duration_seconds is the container duration reported by FFprobe (for uncompressed PCM in WAVE/Wave64 "
    "whose length FFprobe would guess, the length counted from the header); duration_is_estimate marks the "
    "files where FFprobe derived it from the bitrate, and total_duration_seconds includes those estimates.",
    "The deep check is not run for a stream that needs another decoder than the one FFmpeg selects "
    "(warning 'decoder_corrected') unless the decode step applies it; such a file is reported with "
    "'deep_check_failed' and never with a decoded length that would be wrong.",
    "Duplicate groups are exact byte-for-byte duplicates (same SHA-256); the same recording in another "
    "encoding or with other tags is not grouped.",
    "bitrate_bps is the value described by bitrate_source: declared by the stream, the whole-file bitrate "
    "(only when audio is the only stream), or measured from packet sizes.",
]


class ScanError(RuntimeError):
    """The scan could not run at all (for example, the folder cannot be listed)."""


class ScanRecord(BaseModel):
    relative_path: str = Field(
        description="Path relative to the scanned folder. Bytes that are not valid UTF-8 are shown as \\xNN."
    )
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
    # ---- Added later; all optional (additive). New CSV columns are appended after "warnings". ----
    kind: Literal["file", "folder"] = Field(
        default="file", description="'folder' marks a sub-folder that could not be read; everything else is a file."
    )
    bitrate_source: str | None = Field(default=None, description="Where bitrate_bps comes from (see AudioStreamInfo).")
    valid_bits_per_sample: int | None = None
    duration_is_estimate: bool | None = Field(
        default=None, description="True when FFprobe estimated duration_seconds from the bitrate."
    )


class ScanSummary(BaseModel):
    file_count: int = Field(description="Number of records: every file tried, plus any unreadable sub-folder.")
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
    skipped_by_extension_count: int = Field(
        default=0, description="Files not probed because their extension is not a known media extension."
    )
    skipped_hidden_count: int = Field(default=0, description="Files and folders skipped because the name starts with a dot.")
    unreadable_folder_count: int = Field(default=0, description="Sub-folders that could not be listed (also in files).")


class ScanReport(BaseModel):
    schema_version: str = SCHEMA_VERSION
    generator: dict[str, str] = Field(default_factory=lambda: {"name": "audio-workbench", "version": __version__})
    engine: str = "ffprobe"
    engine_version: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)
    summary: ScanSummary
    files: list[ScanRecord]
    # ---- Added later; all optional (additive). ----
    tools: dict[str, str] = Field(default_factory=dict, description="Version of every tool that produced values.")
    method: str = ""
    limitations: list[str] = Field(default_factory=list)
    cancelled: bool = Field(default=False, description="True when the scan was stopped early; the report is partial.")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    # Identity (device, inode) of every file the scan opened. Not part of the report: it lets
    # the caller refuse to write a report over one of them, however that file was reached.
    _input_ids: set[tuple[int, int]] = PrivateAttr(default_factory=set)

    def was_read(self, path: Path) -> bool:
        """True when ``path`` is (or is a link to) a file this scan read."""
        identity = file_identity(path)
        return identity is not None and identity in self._input_ids


@dataclass
class WalkStats:
    skipped_by_extension: int = 0
    skipped_hidden: int = 0


def file_identity(path: Path) -> tuple[int, int] | None:
    """(device, inode) of the file ``path`` leads to, following links; ``None`` when there is none."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


@lru_cache(maxsize=1)
def decode_applies_override() -> bool:
    """Whether the decode step passes ``AudioStreamInfo.decoder_override`` to FFmpeg.

    A decode module says so with ``APPLIES_DECODER_OVERRIDE = True`` (or ``False``); one that
    does not say is taken to apply the override exactly when it reads the field at all.
    """
    declared = getattr(_decode, "APPLIES_DECODER_OVERRIDE", None)
    if declared is not None:
        return bool(declared)
    try:
        return "decoder_override" in inspect.getsource(_decode)
    except (OSError, TypeError):
        return False


def deep_check_blocker(stream: AudioStreamInfo) -> str | None:
    """Why the deep decode check must not be run for ``stream``, or ``None`` when it can be.

    A stream with ``decoder_override`` is decoded wrongly by FFmpeg's own choice of decoder
    (wrong length or wrong sample values). Publishing that result would state a wrong
    number as fact, so the check is withheld until the decode step applies the override.
    """
    if stream.decoder_override and not decode_applies_override():
        return (
            f"The deep decode check was not run: this stream has to be decoded as '{stream.decoder_override}' "
            "(see 'decoder_corrected'), and the decode check in this version does not apply that yet, so its "
            "result would be wrong."
        )
    return None


def default_jobs() -> int:
    return max(1, min(4, os.cpu_count() or 1))


def _wanted(p: Path, all_files: bool) -> bool:
    if p.name.startswith("."):
        return False
    return all_files or p.suffix.lower() in DEFAULT_EXTENSIONS


@dataclass(frozen=True)
class UnreadableFolder:
    path: Path
    reason: str


def walk(root: Path, *, recursive: bool, all_files: bool = False, stats: WalkStats | None = None) -> Iterator[Path | UnreadableFolder]:
    """Yield entries under ``root`` in a stable order (a folder's files, then its sub-folders).

    Everything that is not a folder is a candidate, including broken links and special
    files: probing them yields an error record that says what they are, in recursive and
    flat scans alike. Symbolic links to folders are not followed. A folder that cannot
    be listed is yielded as :class:`UnreadableFolder` at the place it was met, so it is
    never dropped silently.
    """
    stats = stats if stats is not None else WalkStats()
    stack = [Path(root)]
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            yield UnreadableFolder(folder, exc.strerror or type(exc).__name__)
            continue
        subfolders: list[Path] = []
        for entry in entries:
            if entry.name.startswith("."):
                stats.skipped_hidden += 1
                continue
            try:
                is_folder = entry.is_dir(follow_symlinks=False)
                is_link_to_folder = not is_folder and entry.is_symlink() and entry.is_dir()
            except OSError:
                is_folder = is_link_to_folder = False
            if is_folder:
                if recursive:
                    subfolders.append(Path(entry.path))
                continue
            if is_link_to_folder:
                continue
            path = Path(entry.path)
            if _wanted(path, all_files):
                yield path
            else:
                stats.skipped_by_extension += 1
        stack.extend(reversed(subfolders))


def iter_candidate_files(root: Path, *, recursive: bool, all_files: bool = False) -> Iterator[Path]:
    """Yield the files a scan would try, in report order. Unreadable folders are skipped here."""
    for item in walk(root, recursive=recursive, all_files=all_files):
        if isinstance(item, Path):
            yield item


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _error_text(exc: BaseException, path: Path, root: Path) -> str:
    """Bounded, path-free, always-encodable description of a failure."""
    if isinstance(exc, OSError) and exc.strerror:
        text = exc.strerror  # "Permission denied", without the path the full message carries
    else:
        text = scrub_paths(str(exc), path).replace(str(root) + os.sep, "").replace(str(root), ".")
    text = sanitize_text(text).strip() or type(exc).__name__
    return text if len(text) <= MAX_ERROR_CHARS else text[:MAX_ERROR_CHARS] + "…"


def scan_file(
    path: Path,
    root: Path,
    *,
    compute_hash: bool,
    deep: bool,
    should_cancel: Callable[[], bool] | None = None,
) -> ScanRecord:
    raw_rel = _relative(path, root)
    rel = display_text(raw_rel)
    try:
        env = probe_file(path, compute_hash=compute_hash, display_name=raw_rel)
    except (ProbeError, OSError, MediaToolError) as exc:
        return ScanRecord(relative_path=rel, status="error", error=_error_text(exc, path, root))

    rep = env.analysis.results
    s = rep.audio_streams[0] if rep.audio_streams else None
    warnings = [w.code for w in env.analysis.warnings] + [e.code for e in env.analysis.errors]
    problems = [e.message for e in env.analysis.errors]

    def tag(name: str) -> str | None:
        return rep.tags.get(name) or (s.tags.get(name) if s else None) or None

    record = ScanRecord(
        relative_path=rel,
        status="ok",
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
        title=tag("title"),
        artist=tag("artist"),
        album=tag("album"),
        warnings=warnings,
        bitrate_source=s.bitrate_source if s else None,
        valid_bits_per_sample=s.valid_bits_per_sample if s else None,
        duration_is_estimate=rep.container.duration_is_estimate if rep.container.duration_seconds is not None else None,
    )
    blocker = deep_check_blocker(s) if deep and s else None
    if blocker:
        record.warnings.append("deep_check_failed")
        problems.append(blocker)
    elif deep and s:
        try:
            wf = compute_waveform(path, env, target_buckets=16, should_cancel=should_cancel)
            record.decoded_duration_seconds = wf.analysis.results.decoded_duration_seconds
            record.warnings += [w.code for w in wf.analysis.warnings] + [e.code for e in wf.analysis.errors]
            problems += [e.message for e in wf.analysis.errors]
        except Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - a deep-check failure must not stop the batch
            record.warnings.append("deep_check_failed")
            problems.append(f"The deep decode check could not run: {_error_text(exc, path, root)}")
    if problems:
        # Any error-severity finding (no audio, truncated data, undecodable audio, a deep check
        # that could not run) makes the file an error: "ok" must never cover a file that is not.
        record.status = "error"
        text = sanitize_text("; ".join(problems))
        record.error = text if len(text) <= MAX_ERROR_CHARS else text[:MAX_ERROR_CHARS] + "…"
    return record


def _scan_isolated(
    path: Path, root: Path, compute_hash: bool, deep: bool, should_cancel: Callable[[], bool] | None
) -> ScanRecord | None:
    """One file, never raising: the last line of per-file isolation. ``None`` means cancelled."""
    try:
        return scan_file(path, root, compute_hash=compute_hash, deep=deep, should_cancel=should_cancel)
    except Cancelled:
        return None
    except Exception as exc:  # noqa: BLE001 - one file never stops the batch
        try:
            rel = display_text(_relative(path, root))
        except ValueError:
            rel = display_text(path.name)
        return ScanRecord(
            relative_path=rel, status="error", error=f"{type(exc).__name__}: {_error_text(exc, path, root)}"
        )


def _in_order(items: Iterator[Any], work: Callable[[Any], Any], jobs: int, stop: Callable[[], bool]) -> Iterator[Any]:
    """Run ``work`` over ``items`` with at most ``jobs`` at a time, yielding results in input order.

    Only a small window of items is in flight, so memory does not depend on folder size.
    Nothing new is started once ``stop()`` is true.
    """
    if jobs <= 1:
        for item in items:
            if stop():
                return
            yield work(item)
        return
    window: deque[Future[Any]] = deque()
    pool = ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="awb-scan")
    try:
        exhausted = False
        while True:
            while not exhausted and len(window) < jobs * 2 and not stop():
                try:
                    item = next(items)
                except StopIteration:
                    exhausted = True
                else:
                    window.append(pool.submit(work, item))
            if not window:
                return
            yield window.popleft().result()
    finally:
        for future in window:
            future.cancel()
        pool.shutdown(wait=True)


def scan_folder(
    root: Path,
    *,
    recursive: bool = False,
    compute_hash: bool = True,
    deep: bool = False,
    all_files: bool = False,
    on_record: Callable[[int, ScanRecord], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    jobs: int | None = None,
) -> ScanReport:
    """Scan a folder and return the report.

    ``jobs`` files are processed at a time (default: up to 4, never more than the CPU
    count). Records, and calls to ``on_record``, are always in folder order. When
    ``should_cancel`` returns true the scan stops and the report holds the files
    finished so far, with ``cancelled`` set.
    """
    root = Path(root).resolve()
    if not root.is_dir():
        raise NotADirectoryError(root.name)
    jobs = default_jobs() if jobs is None else max(1, min(int(jobs), MAX_JOBS))
    # Fail fast, before walking anything, when a required tool is missing.
    find_tool("ffprobe")
    tools = {"ffprobe": tool_version("ffprobe")}
    if deep:
        find_tool("ffmpeg")
        tools["ffmpeg"] = tool_version("ffmpeg")
        tools["numpy"] = np.__version__
    try:
        with os.scandir(root):
            pass
    except OSError as exc:
        raise ScanError(f"cannot read folder '{display_text(root.name)}': {exc.strerror or type(exc).__name__}") from exc

    stop = should_cancel or (lambda: False)
    stats = WalkStats()
    records: list[ScanRecord] = []
    input_ids: set[tuple[int, int]] = set()
    progress = {"handed_out": 0, "walk_finished": False}

    def items() -> Iterator[Path | UnreadableFolder]:
        for item in walk(root, recursive=recursive, all_files=all_files, stats=stats):
            progress["handed_out"] += 1
            yield item
        progress["walk_finished"] = True

    def work(item: Path | UnreadableFolder) -> ScanRecord | None:
        if isinstance(item, UnreadableFolder):
            return ScanRecord(
                relative_path=display_text(_relative(item.path, root)) + "/",
                status="error",
                kind="folder",
                error=f"cannot read folder: {item.reason}",
            )
        identity = file_identity(item)
        if identity is not None:
            input_ids.add(identity)
        return _scan_isolated(item, root, compute_hash, deep, should_cancel)

    results = _in_order(items(), work, jobs, stop)
    try:
        for record in results:
            # A result that arrives after cancellation is dropped: its child process may have
            # been interrupted too, and a half-finished file must not be recorded as damaged.
            if record is None or stop():
                break
            records.append(record)
            if on_record:
                on_record(len(records) - 1, record)
    finally:
        results.close()
    cancelled = not progress["walk_finished"] or len(records) < progress["handed_out"]

    report = ScanReport(
        engine="ffprobe" if not deep else "ffprobe; ffmpeg+numpy (deep check)",
        engine_version=tools["ffprobe"],
        tools=tools,
        method=SCAN_METHOD,
        limitations=list(SCAN_LIMITATIONS),
        parameters={
            "recursive": recursive, "sha256": compute_hash, "deep": deep, "all_files": all_files, "jobs": jobs,
        },
        summary=summarise(records, stats),
        files=records,
        cancelled=cancelled,
    )
    report._input_ids = input_ids
    return report


def _distribution(values: list[object]) -> dict[str, int]:
    """Counts keyed by text: numbers in numeric order, then names, with 'unknown' last."""
    tally = Counter(values)
    numbers = sorted(k for k in tally if isinstance(k, (int, float)))
    names = sorted(k for k in tally if isinstance(k, str))
    out = {str(k): tally[k] for k in [*numbers, *names]}
    if None in tally:
        out["unknown"] = out.get("unknown", 0) + tally[None]
    return out


def summarise(records: list[ScanRecord], stats: WalkStats | None = None) -> ScanSummary:
    stats = stats or WalkStats()
    ok = [r for r in records if r.status == "ok"]
    by_hash: dict[str, list[str]] = defaultdict(list)
    for r in records:
        if r.sha256:
            by_hash[r.sha256].append(r.relative_path)

    return ScanSummary(
        file_count=len(records),
        ok_count=len(ok),
        error_count=len(records) - len(ok),
        total_duration_seconds=round(sum(r.duration_seconds or 0.0 for r in ok), 6),
        containers=_distribution([r.container for r in ok]),
        sample_rates_hz=_distribution([r.sample_rate_hz for r in ok]),
        channel_counts=_distribution([r.channels for r in ok]),
        missing_title_count=sum(1 for r in ok if not r.title),
        duplicate_groups=[sorted(paths) for paths in by_hash.values() if len(paths) > 1],
        skipped_by_extension_count=stats.skipped_by_extension,
        skipped_hidden_count=stats.skipped_hidden,
        unreadable_folder_count=sum(1 for r in records if r.kind == "folder"),
    )
