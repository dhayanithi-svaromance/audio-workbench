"""Command-line interface: ``audio-workbench probe | scan | serve``.

Exit status
-----------
``probe``: 0 when the file was read and no error-level finding was made; 1 when the
file could not be read, an error was found (no audio stream, sample rate or channel count
unavailable, truncated data, undecodable audio with ``--deep``) or standard output could not
be written; 2 for a usage error.

``scan``: 0 when the scan ran to the end and every requested report was written
(per-file errors are in the report and the summary line, not in the exit status);
1 when the scan could not run or a report could not be written; 2 for a usage error,
including an output path that would overwrite a file; 130 when interrupted (the files
finished so far are still written).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
import threading
from pathlib import Path
from typing import Any

from . import __version__
from .decode import DecodeError, compute_waveform
from .export import scan_to_csv, scan_to_json, write_text
from .media import MediaToolError, display_text
from .probe import ProbeError, name_in_messages, probe_file
from .scan import (
    DEFAULT_EXTENSIONS,
    MAX_JOBS,
    ScanError,
    ScanRecord,
    ScanReport,
    _wanted,
    deep_check_blocker,
    default_jobs,
    file_identity,
    iter_candidate_files,
    scan_folder,
)

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_INTERRUPTED = 0, 1, 2, 130

# C0/C1 control characters, DEL, the Unicode bidirectional overrides and isolates (which can
# make text read differently from what it is), and lone surrogates.
_UNSAFE_FOR_TERMINAL = re.compile("[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")


def term_safe(text: object) -> str:
    """Text that is safe to print: nothing in it can move the cursor, recolour or clear the screen.

    Unsafe characters are shown as visible escapes (``\\x1b``, ``\\n``, ``\\u202e``); the data
    in JSON and CSV reports keeps the exact text.
    """

    def show(match: re.Match[str]) -> str:
        code = ord(match.group())
        return {"\n": "\\n", "\r": "\\r", "\t": "\\t"}.get(match.group()) or (
            f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}"
        )

    return _UNSAFE_FOR_TERMINAL.sub(show, display_text(str(text)))


_UNSAFE_IN_JSON = re.compile("[\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def terminal_safe_json(text: str) -> str:
    """JSON text with DEL, C1 controls and bidi overrides written as \\uNNNN escapes (same data)."""
    return _UNSAFE_IN_JSON.sub(lambda m: f"\\u{ord(m.group()):04x}", text)


def _err(message: str) -> None:
    print(f"error: {term_safe(message)}", file=sys.stderr)


# --------------------------------------------------------------------------- #
# probe
# --------------------------------------------------------------------------- #


def _cmd_probe(args: argparse.Namespace) -> int:
    path = Path(args.file)
    try:
        env = probe_file(path, compute_hash=not args.no_hash)
    except (ProbeError, OSError, MediaToolError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        # FFprobe's own message already starts with the name; say it once.
        label = path.name or str(args.file)  # "." and "/" have no name of their own
        _err(f"{label}: {reason.removeprefix(name_in_messages(label) + ': ')}")
        return EXIT_FAILED

    # The documented result envelope is the top-level object; the decode check is added to it.
    out: dict[str, Any] = env.model_dump(mode="json")
    failed = bool(env.analysis.errors)
    if args.deep:
        out["decode_check"] = None
        streams = env.analysis.results.audio_streams
        blocker = deep_check_blocker(streams[0]) if streams else None
        if not streams:
            out["decode_check_skipped"] = "There is no audio stream to decode."
        elif blocker:
            # A decode with the wrong decoder would print a wrong length as if it were measured.
            out["decode_check_skipped"] = blocker
            failed = True
        else:
            try:
                wf = compute_waveform(path, env, target_buckets=16)
            except (DecodeError, MediaToolError, OSError) as exc:
                reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
                out["decode_check_skipped"] = f"The decode check could not run: {reason}"
                failed = True
            else:
                # Everything except the peak arrays: engine, versions, method, limitations and findings.
                out["decode_check"] = wf.analysis.model_dump(mode="json", exclude={"results": {"peaks"}})
                failed = failed or bool(wf.analysis.errors)
    if args.json:
        print(terminal_safe_json(json.dumps(out, indent=2, ensure_ascii=False)))
    else:
        _print_human(out)
    return EXIT_FAILED if failed else EXIT_OK


def _value(value: object, unit: str = "") -> str:
    return "unknown" if value is None else f"{value}{unit}"


def _print_issue(issue: dict[str, Any]) -> None:
    print(f"[{issue['severity']}] {issue['code']}: {term_safe(issue['message'])}")


def _print_human(out: dict[str, Any]) -> None:
    analysis = out["analysis"]
    rep = analysis["results"]
    c = rep["container"]
    print(f"File:       {term_safe(rep['file_name'])}  ({rep['size_bytes']:,} bytes)")
    if out["source"]["sha256"]:
        print(f"SHA-256:    {out['source']['sha256']}")
    print(
        f"Container:  {term_safe(c['format_name'])}  ({term_safe(c['format_long_name'])}, "
        f"probe score {c['probe_score']})"
    )
    if c["duration_seconds"] is None:
        print("Duration:   unknown (the container does not report one)")
    else:
        label = "container, ESTIMATED by FFprobe from the bitrate" if c.get("duration_is_estimate") else "container"
        print(f"Duration:   {c['duration_seconds']} s ({label})")
    for s in rep["audio_streams"]:
        if s["stored_bit_depth"]:
            depth = f"{s['stored_bit_depth']}-bit {s['stored_sample_type'] or ''}".strip()
            valid = s.get("valid_bits_per_sample")
            if valid and valid != s["stored_bit_depth"]:
                depth += f" ({valid} valid bits)"
        else:
            depth = "n/a"
        if s["bitrate_bps"] is None:
            bitrate = "unknown"
        else:
            source = {
                "stream": "declared by the stream",
                "container": "whole file",
                "measured": "measured from packet sizes",
            }.get(s["bitrate_source"], s["bitrate_source"])
            bitrate = f"{s['bitrate_bps']} bps ({source})"
            nominal = s.get("nominal_bitrate_bps")
            if nominal and nominal != s["bitrate_bps"]:
                bitrate += f"; header declares {nominal} bps (nominal)"
        print(
            f"Stream {s['index']}:   {term_safe(s['codec_name'])} [{s['compression']}]  "
            f"{_value(s['sample_rate_hz'], ' Hz')}  {_value(s['channels'], ' ch')} "
            f"({term_safe(s['channel_layout'] or 'layout not declared')})  bit depth: {depth}  bitrate: {bitrate}"
        )
        if s.get("duration_seconds") is not None and s["duration_seconds"] != c["duration_seconds"]:
            source = {"stream": "stream", "stream_tag": "stream tag", "header": "header"}.get(
                s.get("duration_source") or "", "stream"
            )
            estimate = ", ESTIMATED" if s.get("duration_is_estimate") else ""
            print(f"            stream duration: {s['duration_seconds']} s ({source}{estimate})")
        if s.get("decoder_override"):
            print(f"            decoder override: {term_safe(s['decoder_override'])}")
        for note in (s["bit_depth_note"], s.get("bitrate_note")):
            if note:
                print(f"            note: {term_safe(note)}")
    ext = rep["extension_check"]
    print(f"Extension:  {term_safe(ext['extension'] or '(none)')} -> {ext['status']}")
    if rep["artwork"]:
        print(f"Artwork:    {len(rep['artwork'])} embedded image(s)")
    for k, v in rep["tags"].items():
        print(f"Tag:        {term_safe(k)} = {term_safe(v)}")
    # Ogg (Vorbis, Opus, FLAC-in-Ogg) keeps its tags on the stream, not on the container.
    for s in rep["audio_streams"]:
        for k, v in s["tags"].items():
            if rep["tags"].get(k) != v:
                print(f"Tag (stream {s['index']}): {term_safe(k)} = {term_safe(v)}")
    for issue in analysis["warnings"] + analysis["errors"]:
        _print_issue(issue)
    check = out.get("decode_check")
    if check:
        d = check["results"]
        print(f"Decoded:    {d['decoded_frames']:,} frames = {d['decoded_duration_seconds']:.6f} s")
        for issue in check["warnings"] + check["errors"]:
            _print_issue(issue)
    elif out.get("decode_check_skipped"):
        print(f"Decoded:    not checked. {term_safe(out['decode_check_skipped'])}")


# --------------------------------------------------------------------------- #
# scan
# --------------------------------------------------------------------------- #


def _inside(path: Path, folder: Path) -> bool:
    try:
        path.relative_to(folder)
    except ValueError:
        return False
    return True


def _would_be_scanned(target: Path, root: Path, *, recursive: bool, all_files: bool) -> bool:
    """True when ``target`` is an existing entry that this scan reads as input.

    Checked by location and by identity: a file outside the folder is still an input when
    a link inside the folder (symbolic or hard) leads to it.
    """
    if _inside(target, root) and target != root:
        relative = target.relative_to(root)
        direct = len(relative.parts) == 1 or recursive
        if direct and not any(part.startswith(".") for part in relative.parts) and _wanted(target, all_files):
            return True
    identity = file_identity(target)
    if identity is None:
        return False
    return any(file_identity(p) == identity for p in iter_candidate_files(root, recursive=recursive, all_files=all_files))


def _check_output(label: str, value: str, root: Path, args: argparse.Namespace) -> tuple[Path | None, str | None]:
    """Validate one report path before any work is done. Returns (path, problem)."""
    target = Path(value)
    name = target.name or value
    try:
        resolved = target.resolve()
        parent = resolved.parent
        if resolved.is_dir():
            return None, f"{label}: '{name}' is a folder, not a file"
        if not parent.is_dir():
            return None, f"{label}: the folder for '{name}' does not exist"
        exists = resolved.exists() or target.is_symlink()
        if exists and _would_be_scanned(resolved, root, recursive=args.recursive, all_files=args.all_files):
            return None, (
                f"{label}: '{name}' is one of the files this scan reads. Source files are never overwritten; "
                "choose another name for the report"
            )
        if resolved.suffix.lower() in DEFAULT_EXTENSIONS:
            return None, (
                f"{label}: '{resolved.name}' has a media file extension. Reports are never written over media "
                "files; use a name ending in .csv or .json"
            )
        if exists and not args.force:
            return None, f"{label}: '{name}' already exists. Use --force to replace it, or choose another name"
        if not os.access(parent, os.W_OK | os.X_OK):
            return None, f"{label}: no permission to write in the folder for '{name}'"
    except OSError as exc:
        return None, f"{label}: cannot use '{name}': {exc.strerror or type(exc).__name__}"
    return resolved, None


def _cmd_scan(args: argparse.Namespace) -> int:
    root = Path(args.folder)
    if not root.is_dir():
        _err(f"not a folder: {root.name or args.folder}")
        return EXIT_USAGE
    root = root.resolve()

    outputs: dict[str, Path] = {}
    for label, value in (("--csv", args.csv), ("--json", args.json)):
        if value:
            target, problem = _check_output(label, value, root, args)
            if problem or target is None:
                _err(problem or f"{label}: cannot use this path")
                return EXIT_USAGE
            outputs[label] = target
    if len(outputs) == 2 and outputs["--csv"] == outputs["--json"]:
        _err("--csv and --json name the same file")
        return EXIT_USAGE

    def progress(i: int, rec: ScanRecord) -> None:
        announce_interrupt()
        if not args.quiet:
            mark = "ok " if rec.status == "ok" else "ERR"
            detail = f"  ({term_safe(rec.error)})" if rec.error else ""
            print(f"[{i + 1}] {mark} {term_safe(rec.relative_path)}{detail}", file=sys.stderr)

    # Ctrl-C asks the scan to stop and keeps what is finished; a second Ctrl-C aborts outright.
    interrupted = threading.Event()
    announced = threading.Event()
    previous_handler = None

    def announce_interrupt() -> None:
        # Printed from the main flow, never from the signal handler: a handler that writes to stderr
        # while the main thread is inside a print to stderr raises "reentrant call".
        if interrupted.is_set() and not announced.is_set():
            announced.set()
            print("\ninterrupted: stopping; the files finished so far are kept (press Ctrl-C again to abort)",
                  file=sys.stderr)

    def on_interrupt(signum: int, frame: object) -> None:
        if interrupted.is_set():
            raise KeyboardInterrupt
        interrupted.set()

    if threading.current_thread() is threading.main_thread():
        previous_handler = signal.signal(signal.SIGINT, on_interrupt)
    try:
        report = scan_folder(
            root,
            recursive=args.recursive,
            compute_hash=not args.no_hash,
            deep=args.deep,
            all_files=args.all_files,
            on_record=progress,
            should_cancel=interrupted.is_set,
            jobs=args.jobs,
        )
    except (MediaToolError, ScanError) as exc:
        _err(str(exc))
        return EXIT_FAILED
    finally:
        if previous_handler is not None:
            signal.signal(signal.SIGINT, previous_handler)
    announce_interrupt()

    write_failed = _write_reports(report, outputs, force=args.force)
    s = report.summary
    extras = []
    if s.skipped_by_extension_count:
        extras.append(f"{s.skipped_by_extension_count} skipped (not a known media extension; use --all-files)")
    if s.skipped_hidden_count:
        extras.append(f"{s.skipped_hidden_count} hidden skipped")
    if s.unreadable_folder_count:
        extras.append(f"{s.unreadable_folder_count} folder(s) could not be read")
    print(
        f"{s.file_count} file(s): {s.ok_count} ok, {s.error_count} error(s); "
        f"total {s.total_duration_seconds:.1f} s; {len(s.duplicate_groups)} duplicate group(s)"
        + "".join(f"; {e}" for e in extras)
        + ("; INTERRUPTED, the report is partial" if report.cancelled else ""),
        file=sys.stderr,
    )
    if not outputs:
        print(terminal_safe_json(scan_to_json(report)))
    if report.cancelled:
        return EXIT_INTERRUPTED
    return EXIT_FAILED if write_failed else EXIT_OK


def _write_reports(report: ScanReport, outputs: dict[str, Path], *, force: bool) -> bool:
    """Write the requested reports; returns True when one could not be written."""
    failed = False
    for label, target in outputs.items():
        if report.was_read(target):
            # Checked again after the scan, against the files that were really opened.
            failed = True
            _err(f"could not write '{target.name}': it is one of the files this scan read, and source files "
                 "are never overwritten")
            continue
        text = scan_to_csv(report) if label == "--csv" else scan_to_json(report)
        try:
            write_text(target, text, overwrite=force)
        except OSError as exc:
            failed = True
            reason = "the file already exists" if isinstance(exc, FileExistsError) else (exc.strerror or type(exc).__name__)
            _err(f"could not write '{target.name}': {reason}")
    if failed:
        # The scan is finished and must not be thrown away with it: hand the result over on stdout.
        print("The report follows on standard output so that the finished scan is not lost.", file=sys.stderr)
        print(terminal_safe_json(scan_to_json(report)))
    return failed


def _jobs(value: str) -> int:
    try:
        jobs = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a whole number") from None
    if not 1 <= jobs <= MAX_JOBS:
        raise argparse.ArgumentTypeError(f"must be between 1 and {MAX_JOBS}")
    return jobs


# --------------------------------------------------------------------------- #
# serve
# --------------------------------------------------------------------------- #


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
#: Seconds the service waits for open requests when asked to stop; analysis jobs are cancelled.
GRACEFUL_SHUTDOWN_SECONDS = 2
#: Python hands the interpreter from thread to thread at this interval. The default (5 ms) lets a
#: busy analysis thread delay every HTTP answer by several times that; 0.5 ms keeps the UI responsive.
SERVE_SWITCH_INTERVAL_SECONDS = 0.0005


def _cmd_serve(args: argparse.Namespace) -> int:
    import signal

    import uvicorn

    from .api.app import create_app

    try:
        app = create_app(max_upload_mb=args.max_upload_mb)
    except ValueError as exc:  # a limit from the command line or the environment that makes no sense
        _err(str(exc))
        return EXIT_USAGE
    if args.host not in LOOPBACK_HOSTS:
        print(
            "warning: binding to a non-loopback address is not supported. The API has no authentication, "
            "and requests whose Host header is not a loopback name are rejected.",
            file=sys.stderr,
        )
    host = f"[{args.host}]" if ":" in args.host else args.host
    print(f"Audio Workbench {__version__} -> http://{host}:{args.port}", file=sys.stderr)
    if not app.state.ui_available:
        print(
            "note: no built web UI was found, so only the API is served. From a source checkout, build it with "
            "'cd frontend && npm ci && npm run build'; for an installed copy, set AWB_STATIC_DIR to a built "
            "frontend/dist folder",
            file=sys.stderr,
        )
    sys.setswitchinterval(SERVE_SWITCH_INTERVAL_SECONDS)
    server = uvicorn.Server(
        uvicorn.Config(
            app, host=args.host, port=args.port, log_level="warning",
            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
        )
    )
    if hasattr(signal, "SIGHUP"):
        # The terminal was closed: stop the same way as Ctrl-C, so the session workspace is removed.
        signal.signal(signal.SIGHUP, lambda *_: setattr(server, "should_exit", True))
    server.run()
    return EXIT_OK if server.started else EXIT_FAILED


def _port(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a port number: {text!r}") from None
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError("the port must be between 1 and 65535")
    return value


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="audio-workbench", description="Local-first audio inspection workbench.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    pr = sub.add_parser(
        "probe",
        help="Technical report for one file (read-only).",
        epilog="Exit status: 0 no error found; 1 the file could not be read, an error-level finding was made "
        "(no audio stream, sample rate or channel count unavailable, truncated data, undecodable audio) "
        "or standard output could not be written; 2 usage error.",
    )
    pr.add_argument("file")
    pr.add_argument("--json", action="store_true",
                    help="Print the result envelope as JSON (with --deep, plus a 'decode_check' object).")
    pr.add_argument("--deep", action="store_true", help="Also decode the whole stream to check integrity.")
    pr.add_argument("--no-hash", action="store_true", help="Skip SHA-256.")
    pr.set_defaults(func=_cmd_probe)

    sc = sub.add_parser(
        "scan",
        help="Technical table for a folder (source files are never modified).",
        epilog="Exit status: 0 the scan finished and the reports were written (per-file errors are in the "
        "report); 1 the scan could not run or a report could not be written; 2 usage error, including a report "
        "path that already exists; 130 interrupted (the files finished so far are still written).",
    )
    sc.add_argument("folder")
    sc.add_argument("-r", "--recursive", action="store_true", help="Include sub-folders (off by default).")
    sc.add_argument("--all-files", action="store_true",
                    help="Probe every file. By default only known media extensions are tried and the rest are "
                    "counted as skipped.")
    sc.add_argument("--deep", action="store_true", help="Decode each file to check integrity (slower).")
    sc.add_argument("--no-hash", action="store_true", help="Skip SHA-256 (disables duplicate detection).")
    sc.add_argument("--csv", metavar="OUT.csv", help="Write a CSV table.")
    sc.add_argument("--json", metavar="OUT.json", help="Write a JSON report.")
    sc.add_argument("--force", action="store_true",
                    help="Replace an existing report file. A file that the scan itself reads, or any name with a "
                    "media file extension, is never replaced.")
    sc.add_argument("-j", "--jobs", type=_jobs, default=None, metavar="N",
                    help=f"Files to process at the same time (default: {default_jobs()} on this machine). "
                    "The report order does not depend on it.")
    sc.add_argument("-q", "--quiet", action="store_true", help="Do not print one progress line per file.")
    sc.set_defaults(func=_cmd_scan)

    sv = sub.add_parser("serve", help="Run the local service and web UI.")
    sv.add_argument("--host", default="127.0.0.1", help="Address to listen on (default: 127.0.0.1, this computer only).")
    sv.add_argument("--port", type=_port, default=8765, help="Port to listen on (default: 8765).")
    sv.add_argument("--max-upload-mb", type=int, default=None, metavar="MB",
                    help="Largest file the web UI may open, in MiB (default: AWB_MAX_UPLOAD_MB or 2048).")
    sv.set_defaults(func=_cmd_serve)
    return p


def _make_output_robust() -> None:
    """Never let an unencodable character (odd locale, odd file name) abort the output."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="backslashreplace")
            except (ValueError, OSError):  # pragma: no cover - stream already detached or closed
                pass


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _make_output_robust()
    try:
        code = args.func(args)
        sys.stdout.flush()  # a full disk must not pass for a written report
        return code
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
    except BrokenPipeError:  # e.g. piped into `head`; not an error worth a traceback
        try:
            sys.stdout.close()
        except OSError:
            pass
        return EXIT_FAILED
    except OSError as exc:
        if exc.filename is not None:  # not a write to standard output
            raise
        _err(f"could not write to standard output: {exc.strerror or type(exc).__name__}")
        # Drop what is still buffered, so the exit does not try (and fail) to write it again.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)
        return EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
