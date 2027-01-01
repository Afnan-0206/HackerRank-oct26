"""Read-only, conservative post-contest coverage and case-window preflight.

This does not modify or invoke the competition auditor, use model caches, or claim
legal deletion compliance. Coverage is necessary but is not proof of erasure.
"""

import argparse
import csv
from datetime import datetime
from contextlib import closing
from bisect import bisect_left, bisect_right
import io
import json
from pathlib import Path
import re
import shlex
import sqlite3

MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024
MAX_MANIFEST_ROWS = 10_000
MAX_OBSERVATIONS = 100_000
MAX_PDF_PAGES = 32
MAX_PDF_TEXT = 2 * 1024 * 1024
MAX_CASE_GAP_IDS = 20
SAFE_ID = re.compile(r"^evidence_[0-9]{1,30}$")
SAFE_CASE_ID = re.compile(r"^case_[0-9]{1,30}$")
ABSENCE_STATES = {"ABSENT", "NOT_FOUND"}
PRESENCE_STATES = {"PRESENT", "FOUND", "ACTIVE"}


def _time(value):
    timestamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        raise ValueError("missing timestamp timezone")
    return timestamp


def _safe_source_id(row, position):
    value = row.get("file_id", "")
    return value if SAFE_ID.fullmatch(value or "") else f"manifest-row-{position}"


def _read_bounded(root, relative):
    relative = Path(relative)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("path outside dataset root")
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError("path outside dataset root")
    if not path.exists():
        raise FileNotFoundError
    if not path.is_file() or path.stat().st_size > MAX_SNAPSHOT_BYTES:
        raise ValueError("invalid file or size")
    with path.open("rb") as stream:
        data = stream.read(MAX_SNAPSHOT_BYTES + 1)
    if len(data) > MAX_SNAPSHOT_BYTES:
        raise ValueError("snapshot too large")
    return path.suffix.lower(), data


def _strict_json_loads(text):
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result
    def nonfinite(_):
        raise ValueError("nonfinite JSON constant")
    return json.loads(text, object_pairs_hook=object_pairs, parse_constant=nonfinite)


def _valid_headers(reader, required):
    names = reader.fieldnames or []
    return len(set(names)) == len(names) and required.issubset(names)


def _count_records(records):
    if not isinstance(records, list) or len(records) > MAX_OBSERVATIONS:
        raise ValueError("invalid or excessive records")
    absent = 0
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("resource_id"), str) or not record["resource_id"].strip():
            raise ValueError("missing resource reference")
        statuses = {record[key].upper() for key in ("status", "result", "account_status")
                    if isinstance(record.get(key), str)}
        # A 'DELETED' event or missing field alone is not a direct absence observation.
        explicit = bool(statuses.intersection(ABSENCE_STATES)) or record.get("status_code") == 404
        if explicit and statuses.intersection(PRESENCE_STATES):
            raise ValueError("conflicting observation states")
        absent += int(explicit)
    return len(records), absent


def _validate_json(data):
    if not isinstance(data, dict):
        raise ValueError("expected object")
    kinds = set(data).intersection({"snapshots", "records", "service_exports"})
    if len(kinds) != 1:
        raise NotImplementedError
    if "snapshots" in kinds:
        snapshots = data["snapshots"]
        if not isinstance(snapshots, list):
            raise ValueError("invalid snapshots")
        records = []
        for snapshot in snapshots:
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get("records"), list):
                raise ValueError("invalid snapshot records")
            if not any(isinstance(snapshot.get(key), str) and snapshot[key].strip() for key in ("data_store", "collection")):
                raise ValueError("missing snapshot source")
            records.extend(snapshot["records"])
            if len(records) > MAX_OBSERVATIONS:
                raise ValueError("too many records")
    elif "records" in kinds:
        records = data["records"]
    else:
        services = data["service_exports"]
        if not isinstance(services, dict):
            raise ValueError("invalid service exports")
        records = []
        for service, payload in services.items():
            if not service.strip() or not isinstance(payload, dict):
                raise ValueError("invalid service export")
            # Each service must contain an explicit record collection. Do not
            # infer a successful absence observation from missing lookup fields.
            lists = [items for items in payload.values() if isinstance(items, list)]
            if not lists:
                raise NotImplementedError
            for items in lists:
                records.extend(items)
                if len(records) > MAX_OBSERVATIONS:
                    raise ValueError("too many records")
    return _count_records(records)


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
        _time(parts[0])
        count += 1
        if count > MAX_OBSERVATIONS:
            raise ValueError("too many observations")
        absences += int(parts[4].upper() in ABSENCE_STATES)
    return count, absences


def _validate_sql(text):
    """Load a bounded, isolated SQLite snapshot with an allowlisted authorizer.

    Never run SQL against an external connection; deny ATTACH, dangerous PRAGMAs,
    functions other than json_valid, virtual tables, triggers, and modifications except CREATE/INSERT.
    The legacy parser remains unchanged and this path does not touch its cache.
    """
    allowed = {sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_INDEX,
               sqlite3.SQLITE_INSERT, sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT,
               sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_REINDEX}
    def authorize(action, arg1, arg2, database, trigger):
        if trigger is not None or database not in (None, "main"):
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION:
            # A pure validation function used by JSON CHECK constraints.
            return sqlite3.SQLITE_OK if arg2 == "json_valid" else sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_PRAGMA:
            return sqlite3.SQLITE_OK if arg1 == "foreign_keys" and str(arg2).lower() in {"on", "off", "0", "1"} else sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_UPDATE and arg1 in {"sqlite_master", "sqlite_schema"}:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY
    with closing(sqlite3.connect(":memory:")) as db:
        # SQLite limits are required before interpreting any untrusted snapshot.
        if not hasattr(db, "setlimit"):
            raise NotImplementedError
        db.enable_load_extension(False)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_SNAPSHOT_BYTES)
        db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_SNAPSHOT_BYTES)
        db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 256)
        budget = 10_000
        def progress():
            nonlocal budget
            budget -= 1
            return int(budget <= 0)
        db.set_progress_handler(progress, 1000)
        db.set_authorizer(authorize)
        try:
            db.executescript(text)
            tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            if not tables:
                raise ValueError("no snapshot tables")
            count = absent = 0
            for table in tables:
                quoted = '"' + table.replace('"', '""') + '"'
                cursor = db.execute(f"SELECT * FROM {quoted}")
                columns = [field[0] for field in cursor.description]
                if "resource_id" not in columns:
                    # The challenge's snapshots use this exact metadata table;
                    # validate timestamps and source metadata without counting
                    # its rows as resource observations. Other unknown schemas
                    # block coverage rather than silently disappearing.
                    if table != "snapshot_scope" or set(columns) != {"origin_system", "captured_at"}:
                        raise NotImplementedError
                    for metadata_idx, metadata in enumerate(cursor, 1):
                        if metadata_idx > MAX_OBSERVATIONS:
                            raise ValueError("too many metadata rows")
                        value = dict(zip(columns, metadata))
                        if not isinstance(value["origin_system"], str) or not value["origin_system"].strip():
                            raise ValueError("invalid snapshot metadata")
                        _time(value["captured_at"])
                    continue
                for raw in cursor:
                    record = dict(zip(columns, raw))
                    if record.get("record_json") is not None:
                        embedded = _strict_json_loads(record["record_json"])
                        if not isinstance(embedded, dict):
                            raise ValueError("invalid embedded record")
                        if embedded.get("resource_id") not in (None, record.get("resource_id")):
                            raise ValueError("conflicting resource reference")
                        record = {**record, **embedded}
                    observed, explicit = _count_records([record])
                    count += observed
                    absent += explicit
                    if count > MAX_OBSERVATIONS:
                        raise ValueError("too many observations")
            return count, absent
        finally:
            db.set_authorizer(None)
            db.set_progress_handler(None, 0)


def _log_fields(text):
    fields = {}
    for position, token in enumerate(shlex.split(text)):
        if token == "|" or (position == 0 and token in {"INFO", "WARN", "WARNING", "ERROR", "DEBUG", "TRACE"}):
            continue
        match = re.fullmatch(r"([A-Za-z0-9_\-]+)=(.*)", token, re.DOTALL)
        if not match:
            raise NotImplementedError
        key, value = match.groups()
        key = key.lower()
        if key in fields and fields[key] != value:
            raise ValueError("conflicting log fields")
        fields[key] = value
    return fields


def _validate_log(text):
    """Validate supported timestamped log layouts and explicit observations.

    The legacy parser's inferred resource-state rules are not reused here.
    Malformed or ambiguous lines block successful file coverage.
    """
    count = absent = 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        stamp = re.match(r"^(\d{4}-\d{2}-\d{2}T[^\s|]+)(?:\s+|\s*\|\s*)(.*)$", line)
        if not stamp:
            raise NotImplementedError
        _time(stamp[1])
        rest = stamp[2].strip()
        if rest.startswith("{"):
            event = _strict_json_loads(rest)
            if not isinstance(event, dict) or not isinstance(event.get("event"), str):
                raise ValueError("invalid structured event")
        elif rest.startswith("["):
            bracket = re.fullmatch(r"\[([A-Z]+)\]\s+\[([A-Za-z0-9_\-]+)\]\s+\[([A-Za-z0-9_\-]+)\]\s+([A-Za-z0-9_\-]+)(?::\s*|\s+)(.*)", rest)
            if not bracket:
                raise NotImplementedError
            event = _log_fields(bracket[5])
            if "event" in event and event["event"] != bracket[4]:
                raise ValueError("conflicting event")
            event["event"] = bracket[4]
        elif rest.startswith("<"):
            syslog = re.fullmatch(r"<(\d+)>(\d+)\s+([^\s]+)\s+([^\s]+)\s+([^\s]+)\s+-\s+-\s+(.*)", rest)
            if not syslog:
                raise NotImplementedError
            event = _log_fields(syslog[6])
        elif rest.startswith("|") or " | " in rest:
            # The four header fields identify the event. Remaining quoted
            # attributes are parsed without splitting embedded spaces.
            parts = rest.lstrip("|").split("|", 4)
            if len(parts) < 4 or not all(p.strip() for p in parts[:4]):
                raise ValueError("invalid log layout")
            event = _log_fields(parts[4] if len(parts) > 4 else "")
            name = parts[3].strip()
            if "event" in event and event["event"] != name:
                raise ValueError("conflicting event")
            event["event"] = name
        else:
            event = _log_fields(rest)
            if not event:
                raise ValueError("empty event")
            nested = event.get("message")
            if nested is not None:
                inner = _log_fields(nested)
                for key, value in inner.items():
                    if key in event and event[key] != value:
                        raise ValueError("conflicting message fields")
                    event[key] = value
        # A start event or resource reference is not a deletion observation;
        # count only explicit results or an HTTP status on a completed lookup.
        status = event.get("result", event.get("status"))
        result = status.upper() if isinstance(status, str) else ""
        event_name = str(event.get("event", "")).lower()
        observed_statuses = ABSENCE_STATES | {"PRESENT", "FOUND", "ACTIVE", "DISABLED", "BLOCKED", "REDACTED", "ANONYMIZED"}
        terminal_lookup = (not event_name.endswith("_started") and any(word in event_name for word in ("lookup", "query", "read", "scan", "download_check")))
        explicit_http = terminal_lookup and event.get("http_status") in (404, "404")
        if event.get("resource_id") and not event_name.endswith("_started") and (result in observed_statuses or explicit_http):
            observed, explicit = _count_records([{"resource_id": event["resource_id"], "status": result, "status_code": 404 if explicit_http else None}])
            count += observed
            absent += explicit
            if count > MAX_OBSERVATIONS:
                raise ValueError("too many observations")
    return count, absent


def _validate_pdf(data):
    """Support only machine-readable PDF with explicit observation rows."""
    try:
        import pymupdf
    except ImportError:
        raise NotImplementedError
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if doc.needs_pass or not 0 < len(doc) <= MAX_PDF_PAGES:
            raise ValueError("unsupported encrypted or oversized PDF")
        text = ""
        for page in doc:
            text += page.get_text() + "\n"
            if len(text) > MAX_PDF_TEXT:
                raise ValueError("PDF text exceeds limit")
    # A resource mentioned by a report does not prove the resource's state.
    if not any(line.strip().startswith("- ") for line in text.splitlines()):
        raise NotImplementedError
    return _validate_txt(text)


def _validate_image_container(data):
    """Validate the PNG container but do not claim to interpret image evidence."""
    try:
        from PIL import Image
    except ImportError:
        raise NotImplementedError
    try:
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            width, height = image.size
            if width < 1 or height < 1 or width * height > 20_000_000:
                raise ValueError("invalid image dimensions")
            image.verify()
    except (Image.DecompressionBombError, Image.UnidentifiedImageError, SyntaxError) as exc:
        raise ValueError("invalid image container") from exc
    # Valid pixels are not a trustworthy observation of resource state.
    raise NotImplementedError


def _inspect_row(root, row, position):
    entry = {"source_id": _safe_source_id(row, position), "status": "invalid",
             "observations": 0, "explicit_absences": 0, "diagnostic": "invalid_metadata"}
    captured = None
    try:
        captured = _time(row["captured_at"])
        if not SAFE_ID.fullmatch(row.get("file_id") or ""):
            raise ValueError("invalid source identifier")
        suffix, data = _read_bounded(root, row["file_path"])
        if suffix == ".pdf":
            count, absent = _validate_pdf(data)
        elif suffix == ".png":
            _validate_image_container(data)
        elif suffix in {".json", ".txt", ".sql", ".log"}:
            text = data.decode("utf-8")
            if suffix == ".json":
                count, absent = _validate_json(_strict_json_loads(text))
            elif suffix == ".txt":
                count, absent = _validate_txt(text)
            elif suffix == ".sql":
                count, absent = _validate_sql(text)
            else:
                count, absent = _validate_log(text)
        else:
            # Image semantics require separate trusted review; no AI or cache
            # access happens in this preflight.
            raise NotImplementedError
        entry.update(status="parsed", observations=count, explicit_absences=absent,
                     diagnostic="none" if count else "no_explicit_observations")
    except FileNotFoundError:
        entry.update(status="missing", diagnostic="source_unavailable")
    except NotImplementedError:
        entry.update(status="unsupported", diagnostic="unsupported_parser_or_layout")
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, RuntimeError, OverflowError):
        # Never include paths, exception bodies, resource identifiers or PII.
        entry.update(status="invalid", diagnostic="validation_failed")
    return entry, captured


def _inspect_manifest(root):
    _, data = _read_bounded(root, "evidence_files.csv")
    rows = csv.DictReader(io.StringIO(data.decode("utf-8")))
    if not _valid_headers(rows, {"file_id", "file_path", "captured_at"}):
        raise ValueError("missing manifest headers")
    entries = []
    dates = []
    indices = {}
    for position, row in enumerate(rows, 1):
        if position > MAX_MANIFEST_ROWS:
            raise ValueError("manifest too large")
        entry, captured = _inspect_row(root, row, position)
        source_id = entry["source_id"]
        if source_id in indices:
            # Duplicate source IDs compromise provenance for both records.
            entries[indices[source_id]].update(status="invalid", diagnostic="duplicate_source_id", observations=0, explicit_absences=0)
            entry.update(status="invalid", diagnostic="duplicate_source_id", observations=0, explicit_absences=0)
        else:
            indices[source_id] = len(entries)
        entries.append(entry)
        dates.append(captured)
    return entries, dates


def _inspect_activity(root):
    entry = {"source_id": "system_activity", "status": "invalid", "observations": 0,
             "explicit_absences": 0, "diagnostic": "validation_failed"}
    times = []
    try:
        _, raw = _read_bounded(root, "system_activity.csv")
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))
        if not _valid_headers(reader, {"activity_id", "event_time", "event_type", "resource_id", "reported_result"}):
            raise ValueError("invalid activity headers")
        count = 0
        for row in reader:
            times.append(_time(row["event_time"]))
            if not row["activity_id"] or not row["event_type"]:
                raise ValueError("invalid activity record")
            count += 1
            if count > MAX_OBSERVATIONS:
                raise ValueError("too many activity entries")
        # Activity claims are not direct absence observations.
        entry.update(status="parsed", observations=count, diagnostic="none" if count else "no_explicit_observations")
    except FileNotFoundError:
        entry.update(status="missing", diagnostic="source_unavailable")
    except (OSError, ValueError, TypeError, csv.Error, KeyError):
        pass
    if entry["status"] != "parsed":
        times = []
    return entry, sorted(times)


def _covered(entry):
    return entry["status"] == "parsed" and entry["observations"] > 0


def inspect_cases(root, entries, dates):
    """Assess whether each request's as-of window has documented coverage.

    This is deliberately not a replacement for identity linking, policy review
    or resource-level verification. No case is marked COMPLETE by coverage alone.
    Files without valid timestamps conservatively affect every case; future
    evidence is not counted. Include pre-request snapshots because linkage can
    depend on earlier observations, but require at least one in-window source.
    """
    activity, activity_times = _inspect_activity(root)
    try:
        _, data = _read_bounded(root, "deletion_requests.csv")
        reader = csv.DictReader(io.StringIO(data.decode("utf-8")))
        if not _valid_headers(reader, {"case_id", "requested_at", "audit_at"}):
            raise ValueError("invalid request headers")
        cases = []
        seen = {}
        for position, row in enumerate(reader, 1):
            if position > MAX_MANIFEST_ROWS:
                raise ValueError("too many requests")
            raw_case = row.get("case_id") or ""
            case_id = raw_case if SAFE_CASE_ID.fullmatch(raw_case) else f"request-row-{position}"
            case = {"case_id": case_id, "coverage": "UNKNOWN", "deletion_conclusion": "UNKNOWN",
                    "gap_source_ids": [], "gap_source_count": 0, "window_source_count": 0, "activity_window_count": 0}
            try:
                start, end = _time(row["requested_at"]), _time(row["audit_at"])
                if start > end or not SAFE_CASE_ID.fullmatch(raw_case):
                    raise ValueError("invalid request metadata")
                required = [entry for entry, time in zip(entries, dates) if time is None or time <= end]
                window = [entry for entry, time in zip(entries, dates) if time is not None and start <= time <= end]
                gaps = [entry["source_id"] for entry in required if not _covered(entry)]
                activity_count = bisect_right(activity_times, end) - bisect_left(activity_times, start)
                if not _covered(activity) or activity_count == 0:
                    gaps.append(activity["source_id"])
                case["window_source_count"] = len(window)
                case["activity_window_count"] = activity_count
                case["gap_source_count"] = len(gaps)
                case["gap_source_ids"] = gaps[:MAX_CASE_GAP_IDS]
                if gaps or not window:
                    case["coverage"] = "INCOMPLETE"
                elif any(_covered(entry) for entry in window):
                    case["coverage"] = "PARSED_WINDOW"
                else:
                    case["coverage"] = "INCOMPLETE"
            except (ValueError, TypeError, KeyError):
                case["coverage"] = "UNKNOWN"
            if case_id in seen:
                cases[seen[case_id]]["coverage"] = "UNKNOWN"
                case["coverage"] = "UNKNOWN"
            else:
                seen[case_id] = len(cases)
            cases.append(case)
        return {"activity": activity, "case_input_status": "parsed", "cases": cases}
    except (OSError, ValueError, TypeError, KeyError, csv.Error):
        return {"activity": activity, "case_input_status": "unavailable_or_invalid", "cases": []}


def inspect_coverage(dataset_dir, include_cases=False):
    root = Path(dataset_dir).resolve()
    try:
        entries, dates = _inspect_manifest(root)
    except (OSError, ValueError, TypeError, csv.Error):
        return {"coverage": "UNKNOWN", "deletion_conclusion": "UNKNOWN", "files": [],
                "reason": "manifest unavailable or invalid"}
    complete = bool(entries) and all(_covered(e) for e in entries)
    report = {
        "coverage": "PARSED_MANIFEST" if complete else "INCOMPLETE",
        "deletion_conclusion": "UNKNOWN",
        "files": entries,
        "reason": "Coverage alone cannot establish an individual deletion outcome.",
    }
    if include_cases:
        report.update(inspect_cases(root, entries, dates))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-dir", required=True)
    parser.add_argument("--include-cases", action="store_true", help="Add conservative case-window coverage (never a deletion claim)")
    args = parser.parse_args()
    report = inspect_coverage(args.dataset_dir, include_cases=args.include_cases)
    print(json.dumps(report, indent=2))
    complete_cases = not args.include_cases or (report.get("case_input_status") == "parsed" and
        bool(report.get("cases")) and all(case["coverage"] == "PARSED_WINDOW" for case in report["cases"]))
    return 0 if report["coverage"] == "PARSED_MANIFEST" and complete_cases else 2


if __name__ == "__main__":
    raise SystemExit(main())
