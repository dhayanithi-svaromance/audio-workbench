"""Command-line interface: ``audio-workbench probe | scan | serve``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .decode import compute_waveform
from .export import scan_to_csv, scan_to_json, write_text
from .media import MediaToolError
from .probe import ProbeError, probe_file
from .scan import ScanRecord, scan_folder


def _cmd_probe(args: argparse.Namespace) -> int:
    path = Path(args.file)
    try:
        env = probe_file(path, compute_hash=not args.no_hash)
        out: dict = {"technical": env.model_dump(mode="json")}
        if args.deep:
            wf = compute_waveform(path, env, target_buckets=16)
            res = wf.analysis.results
            out["decode_check"] = {
                "decoded_frames": res.decoded_frames,
                "decoded_duration_seconds": res.decoded_duration_seconds,
                "container_duration_seconds": res.container_duration_seconds,
                "warnings": [w.model_dump() for w in wf.analysis.warnings],
                "errors": [e.model_dump() for e in wf.analysis.errors],
            }
    except (ProbeError, FileNotFoundError, MediaToolError) as exc:
        print(f"error: {path.name}: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        _print_human(out)
    return 0


def _print_human(out: dict) -> None:
    env = out["technical"]
    rep = env["analysis"]["results"]
    c = rep["container"]
    print(f"File:       {rep['file_name']}  ({rep['size_bytes']:,} bytes)")
    if env["source"]["sha256"]:
        print(f"SHA-256:    {env['source']['sha256']}")
    print(f"Container:  {c['format_name']}  ({c['format_long_name']}, probe score {c['probe_score']})")
    print(f"Duration:   {c['duration_seconds']} s (container)")
    for s in rep["audio_streams"]:
        depth = f"{s['stored_bit_depth']}-bit {s['stored_sample_type']}" if s["stored_bit_depth"] else "n/a"
        print(
            f"Stream {s['index']}:   {s['codec_name']} [{s['compression']}]  {s['sample_rate_hz']} Hz  "
            f"{s['channels']} ch ({s['channel_layout'] or 'layout not declared'})  bit depth: {depth}  "
            f"bitrate: {s['bitrate_bps'] or 'n/a'} bps ({s['bitrate_source']})"
        )
        if s["bit_depth_note"]:
            print(f"            note: {s['bit_depth_note']}")
    ext = rep["extension_check"]
    print(f"Extension:  {ext['extension'] or '(none)'} -> {ext['status']}")
    if rep["artwork"]:
        print(f"Artwork:    {len(rep['artwork'])} embedded image(s)")
    for k, v in rep["tags"].items():
        print(f"Tag:        {k} = {v}")
    for issue in env["analysis"]["warnings"] + env["analysis"]["errors"]:
        print(f"[{issue['severity']}] {issue['code']}: {issue['message']}")
    if "decode_check" in out:
        d = out["decode_check"]
        print(f"Decoded:    {d['decoded_frames']:,} frames = {d['decoded_duration_seconds']:.6f} s")
        for issue in d["warnings"] + d["errors"]:
            print(f"[{issue['severity']}] {issue['code']}: {issue['message']}")


def _cmd_scan(args: argparse.Namespace) -> int:
    root = Path(args.folder)
    if not root.is_dir():
        print(f"error: not a folder: {root.name}", file=sys.stderr)
        return 2

    def progress(i: int, rec: ScanRecord) -> None:
        if not args.quiet:
            mark = "ok " if rec.status == "ok" else "ERR"
            print(f"[{i + 1}] {mark} {rec.relative_path}" + (f"  ({rec.error})" if rec.error else ""), file=sys.stderr)

    try:
        report = scan_folder(
            root,
            recursive=args.recursive,
            compute_hash=not args.no_hash,
            deep=args.deep,
            all_files=args.all_files,
            on_record=progress,
        )
    except MediaToolError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.csv:
        write_text(Path(args.csv), scan_to_csv(report))
    if args.json:
        write_text(Path(args.json), scan_to_json(report))
    s = report.summary
    print(
        f"{s.file_count} file(s): {s.ok_count} ok, {s.error_count} error(s); "
        f"total {s.total_duration_seconds:.1f} s; {len(s.duplicate_groups)} duplicate group(s)",
        file=sys.stderr,
    )
    if not args.csv and not args.json:
        print(scan_to_json(report))
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .api.app import create_app

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(
            "warning: binding to a non-loopback address is not supported. The API has no authentication, "
            "and requests whose Host header is not a loopback name are rejected.",
            file=sys.stderr,
        )
    print(f"Audio Workbench {__version__} -> http://{args.host}:{args.port}", file=sys.stderr)
    uvicorn.run(create_app(max_upload_mb=args.max_upload_mb), host=args.host, port=args.port, log_level="warning")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="audio-workbench", description="Local-first audio inspection workbench.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    pr = sub.add_parser("probe", help="Technical report for one file (read-only).")
    pr.add_argument("file")
    pr.add_argument("--json", action="store_true", help="Print the full result envelope as JSON.")
    pr.add_argument("--deep", action="store_true", help="Also decode the whole stream to check integrity.")
    pr.add_argument("--no-hash", action="store_true", help="Skip SHA-256.")
    pr.set_defaults(func=_cmd_probe)

    sc = sub.add_parser("scan", help="Technical table for a folder (one file at a time).")
    sc.add_argument("folder")
    sc.add_argument("-r", "--recursive", action="store_true", help="Include sub-folders (off by default).")
    sc.add_argument("--all-files", action="store_true", help="Probe every file, not only known media extensions.")
    sc.add_argument("--deep", action="store_true", help="Decode each file to check integrity (slower).")
    sc.add_argument("--no-hash", action="store_true", help="Skip SHA-256 (disables duplicate detection).")
    sc.add_argument("--csv", metavar="OUT.csv", help="Write a CSV table.")
    sc.add_argument("--json", metavar="OUT.json", help="Write a JSON report.")
    sc.add_argument("-q", "--quiet", action="store_true")
    sc.set_defaults(func=_cmd_scan)

    sv = sub.add_parser("serve", help="Run the local service and web UI.")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--max-upload-mb", type=int, default=None)
    sv.set_defaults(func=_cmd_serve)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
