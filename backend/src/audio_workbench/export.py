"""CSV and JSON export for scan reports. Exports contain relative paths only.

The CSV is meant to be opened in a spreadsheet, and its text comes from untrusted
file names and tags, so two things are done on the way out:

* every text cell is quoted, so embedded commas, quotes, CR and LF survive on every
  supported Python version;
* a text cell that a spreadsheet would run as a formula (it starts with ``=``, ``+``,
  ``-``, ``@``, TAB or CR) is prefixed with an apostrophe, the conventional "this is
  text" marker. :func:`csv_to_records` removes it again, so the round trip is exact.

Read a CSV back with :func:`read_csv` (or pass text that was read with ``newline=""``):
Python's default text mode turns CR and CRLF inside cells into LF.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import secrets
import types
from pathlib import Path
from typing import Union, get_args, get_origin

from .scan import ScanRecord, ScanReport

CSV_COLUMNS = list(ScanRecord.model_fields.keys())
MAX_CSV_FIELD_CHARS = 16 * 1024 * 1024

# Zero or more apostrophes followed by a character that starts a formula. Counting the
# apostrophes is what keeps the escape reversible: "=x" -> "'=x", and a real "'=x" -> "''=x".
_FORMULA_LEAD = re.compile(r"^'*[=+\-@\t\r]")
_ESCAPED_LEAD = re.compile(r"^'+[=+\-@\t\r]")


def _is_bool_field(name: str) -> bool:
    annotation = ScanRecord.model_fields[name].annotation
    if get_origin(annotation) in (Union, types.UnionType):
        return bool in get_args(annotation)
    return annotation is bool


_BOOL_COLUMNS = {name for name in CSV_COLUMNS if _is_bool_field(name)}


def _guard(value: str) -> str:
    return "'" + value if _FORMULA_LEAD.match(value) else value


def _unguard(value: str) -> str:
    return value[1:] if _ESCAPED_LEAD.match(value) else value


def scan_to_csv(report: ScanReport) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, lineterminator="\n", quoting=csv.QUOTE_NONNUMERIC)
    writer.writeheader()
    for rec in report.files:
        row = rec.model_dump()
        row["warnings"] = ";".join(rec.warnings)
        writer.writerow({k: "" if v is None else _guard(v) if isinstance(v, str) else v for k, v in row.items()})
    return buf.getvalue()


def csv_to_records(text: str) -> list[ScanRecord]:
    """Parse CSV produced by :func:`scan_to_csv` back into records (round-trip).

    ``text`` must have been read without newline translation (``newline=""``), otherwise
    CR and CRLF inside cells are already lost; :func:`read_csv` does this for a file.
    """
    previous = csv.field_size_limit()
    csv.field_size_limit(max(previous, MAX_CSV_FIELD_CHARS))
    try:
        records = []
        for row in csv.DictReader(io.StringIO(text, newline="")):
            data: dict[str, object] = {}
            for key, cell in row.items():
                if key not in ScanRecord.model_fields or cell is None:
                    continue  # a column added by a newer version, or a short row
                value = _unguard(cell)
                data[key] = None if value == "" else value
            data["warnings"] = [w for w in (_unguard(row.get("warnings") or "")).split(";") if w]
            for key in _BOOL_COLUMNS:
                if data.get(key) is not None:
                    data[key] = data[key] == "True"
            records.append(ScanRecord.model_validate(data))
        return records
    finally:
        csv.field_size_limit(previous)


def read_csv(path: Path) -> list[ScanRecord]:
    """Read a scan CSV file back into records without losing CR/LF inside cells."""
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return csv_to_records(fh.read())


def scan_to_json(report: ScanReport) -> str:
    return json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False)


def write_text(path: Path, text: str, *, overwrite: bool = False) -> None:
    """Write an export file as UTF-8 without newline translation.

    An existing file is never replaced unless ``overwrite`` is true
    (:class:`FileExistsError` otherwise). The text goes to a temporary file in the same
    folder first and is moved into place only when complete, so a failure never leaves
    an empty or half-written report and never damages what was there before.
    """
    path = Path(path)
    if not overwrite and (path.exists() or path.is_symlink()):
        raise FileExistsError(f"refusing to overwrite existing file: {path.name}")
    # backslashreplace: a stray lone surrogate can never abort the write of a finished report.
    data = text.encode("utf-8", "backslashreplace")
    tmp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        with open(tmp, "xb") as fh:  # ordinary permissions (unlike tempfile.mkstemp's 0600)
            fh.write(data)
        if overwrite:
            os.replace(tmp, path)
        else:
            try:
                os.link(tmp, path)  # atomic, and fails if the target appeared in the meantime
            except FileExistsError:
                raise
            except OSError:  # a file system without hard links
                with open(path, "xb") as fh:
                    fh.write(data)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
