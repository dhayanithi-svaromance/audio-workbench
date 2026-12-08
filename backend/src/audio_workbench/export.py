"""CSV and JSON export for scan reports. Exports contain relative paths only."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from .scan import ScanRecord, ScanReport

CSV_COLUMNS = list(ScanRecord.model_fields.keys())


def scan_to_csv(report: ScanReport) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for rec in report.files:
        row = rec.model_dump()
        row["warnings"] = ";".join(rec.warnings)
        writer.writerow({k: "" if v is None else v for k, v in row.items()})
    return buf.getvalue()


def csv_to_records(text: str) -> list[ScanRecord]:
    """Parse CSV produced by :func:`scan_to_csv` back into records (round-trip)."""
    records = []
    for row in csv.DictReader(io.StringIO(text)):
        data: dict[str, object] = {k: (None if v == "" else v) for k, v in row.items()}
        data["warnings"] = [w for w in (row.get("warnings") or "").split(";") if w]
        if data.get("artwork") is not None:
            data["artwork"] = data["artwork"] == "True"
        records.append(ScanRecord.model_validate(data))
    return records


def scan_to_json(report: ScanReport) -> str:
    return json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False)


def write_text(path: Path, text: str) -> None:
    Path(path).write_text(text, encoding="utf-8", newline="")
