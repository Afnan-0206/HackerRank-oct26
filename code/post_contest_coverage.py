"""Read-only, conservative post-contest coverage preflight.

This does not modify the competition auditor or claim legal deletion compliance.
Unsupported evidence types never count as successful coverage.
"""

import argparse
import csv
from datetime import datetime
import json
from pathlib import Path
import re

MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024
SAFE_ID = re.compile(r"^evidence_[0-9]+$")


def _safe_source_id(row, position):
    value = row.get("file_id", "")
    return value if SAFE_ID.fullmatch(value or "") else f"manifest-row-{position}"


def _validate_json(data):
    if not isinstance(data, dict):
        raise ValueError("expected object")
    if "snapshots" in data:
        snapshots = data["snapshots"]
        if not isinstance(snapshots, list):
            raise ValueError("invalid snapshots")
        records = []
        for snapshot in snapshots:
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get("records"), list):
                raise ValueError("invalid snapshot records")
            if not (isinstance(snapshot.get("data_store"), str) or isinstance(snapshot.get("collection"), str)):
                raise ValueError("missing snapshot source")
            records.extend(snapshot["records"])
    elif "records" in data:
        records = data["records"]
    else:
        # Export documents have heterogeneous schemas: do not assume their coverage.
        raise NotImplementedError
    if not isinstance(records, list):
        raise ValueError("invalid records")
    explicit_absences = 0
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("resource_id"), str) or not record["resource_id"].strip():
            raise ValueError("missing resource reference")
        status = record.get("status", record.get("account_status", ""))
        if isinstance(status, str) and status.upper() in {"ABSENT", "NOT_FOUND", "DELETED"}:
            explicit_absences += 1
    return len(records), explicit_absences


def _validate_txt(text):
    count = absences = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        if not line.strip().startswith("- "):
            # A heading is not a parsed observation.
            continue
        parts = [p.strip() for p in line.strip()[2:].split("|")]
        if len(parts) != 6 or not all(parts[:5]):
            raise ValueError("malformed observation")
        datetime.fromisoformat(parts[0].replace("Z", "+00:00"))
        count += 1
        absences += int(parts[4].upper() in {"ABSENT", "NOT_FOUND", "DELETED"})
    return count, absences


def _inspect_row(root, row, position):
    entry = {"source_id": _safe_source_id(row, position), "status": "invalid",
             "observations": 0, "explicit_absences": 0}
    try:
        captured = datetime.fromisoformat(str(row["captured_at"]).replace("Z", "+00:00"))
        if captured.tzinfo is None:
            raise ValueError("missing timestamp timezone")
        relative = Path(row["file_path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("path outside dataset root")
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            raise ValueError("path outside dataset root")
        if not path.exists():
            entry["status"] = "missing"
            return entry
        if not path.is_file() or path.stat().st_size > MAX_SNAPSHOT_BYTES:
            raise ValueError("invalid file or size")
        suffix = path.suffix.lower()
        if suffix not in {".json", ".txt"}:
            entry["status"] = "unsupported"
            return entry
        text = path.read_text(encoding="utf-8")
        if suffix == ".json":
            count, absent = _validate_json(json.loads(text))
        else:
            count, absent = _validate_txt(text)
        entry.update(status="parsed", observations=count, explicit_absences=absent)
    except NotImplementedError:
        entry["status"] = "unsupported"
    except (OSError, ValueError, TypeError, KeyError):
        # Deliberately omit path, exception body and user identifiers.
        entry["status"] = "invalid"
    return entry


def inspect_coverage(dataset_dir):
    root = Path(dataset_dir).resolve()
    source = root / "evidence_files.csv"
    entries = []
    try:
        if not source.resolve().is_relative_to(root) or not source.is_file() or source.stat().st_size > MAX_SNAPSHOT_BYTES:
            raise ValueError("invalid manifest")
        with source.open(newline="", encoding="utf-8") as manifest:
            rows = csv.DictReader(manifest)
            if not {"file_id", "file_path", "captured_at"}.issubset(rows.fieldnames or []):
                raise ValueError("missing manifest headers")
            seen = set()
            for position, row in enumerate(rows, 1):
                entry = _inspect_row(root, row, position)
                if entry["source_id"] in seen:
                    entry["status"] = "invalid"
                seen.add(entry["source_id"])
                entries.append(entry)
    except (OSError, ValueError, csv.Error):
        return {"coverage": "UNKNOWN", "deletion_conclusion": "UNKNOWN", "files": [], "reason": "manifest unavailable or invalid"}
    complete = bool(entries) and all(e["status"] == "parsed" and e["observations"] > 0 for e in entries)
    return {
        "coverage": "PARSED_MANIFEST" if complete else "INCOMPLETE",
        "deletion_conclusion": "UNKNOWN",
        "files": entries,
        "reason": "Coverage is not proof of deletion; this preflight does not assess individual requests.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-dir", required=True)
    args = parser.parse_args()
    report = inspect_coverage(args.dataset_dir)
    print(json.dumps(report, indent=2))
    return 0 if report["coverage"] == "PARSED_MANIFEST" else 2


if __name__ == "__main__":
    raise SystemExit(main())
