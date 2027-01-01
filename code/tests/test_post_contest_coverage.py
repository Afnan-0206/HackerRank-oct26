"""Synthetic evidence fixtures for the independent read-only coverage preflight."""
import json
from pathlib import Path

from post_contest_coverage import inspect_coverage


def manifest(root, files):
    root.joinpath("evidence_files.csv").write_text(
        "file_id,file_path,captured_at\n" + "".join(
            f"evidence_{i},{name},2026-10-01T12:00:00Z\n"
            for i, name in enumerate(files, 1)), encoding="utf-8"
    )


def test_missing_invalid_unsupported_and_absence(tmp_path):
    manifest(tmp_path, ["missing.json", "bad.json", "unknown.bin", "absent.json", "empty.json", "broken.json"])
    (tmp_path / "bad.json").write_text("{bad")
    (tmp_path / "unknown.bin").write_text("synthetic")
    (tmp_path / "absent.json").write_text(json.dumps({"records": [{"resource_id": "synthetic_1", "status": "ABSENT"}]}))
    (tmp_path / "empty.json").write_text('{"records":[]}')
    (tmp_path / "broken.json").write_text('{"snapshots":[{"records":"bad"}]}')
    report = inspect_coverage(tmp_path)
    assert report["coverage"] == "INCOMPLETE"
    assert report["deletion_conclusion"] == "UNKNOWN"
    assert [f["status"] for f in report["files"]] == ["missing", "invalid", "unsupported", "parsed", "parsed", "invalid"]
    assert report["files"][3]["explicit_absences"] == 1
    assert report["files"][4]["observations"] == report["files"][4]["explicit_absences"] == 0
    assert "synthetic_1" not in str(report)


def test_constrained_evidence_path(tmp_path):
    root = tmp_path / "dataset"
    root.mkdir()
    (tmp_path / "outside.json").write_text('{"records":[]}')
    (root / "symlink.json").symlink_to(tmp_path / "outside.json")
    manifest(root, ["../outside.json", "symlink.json"])
    result = inspect_coverage(root)
    assert [f["status"] for f in result["files"]] == ["invalid", "invalid"]


def test_all_parsed_does_not_claim_complete_deletion(tmp_path):
    manifest(tmp_path, ["good.json"])
    (tmp_path / "good.json").write_text('{"records":[{"resource_id":"synthetic_1","status":"ABSENT"}]}')
    result = inspect_coverage(tmp_path)
    assert result["coverage"] == "PARSED_MANIFEST"
    assert result["deletion_conclusion"] == "UNKNOWN"


def test_strict_sql_and_service_exports_are_counted_without_content(tmp_path):
    manifest(tmp_path, ["snapshot.sql", "service.json", "danger.sql", "corrupt.sql", "danger_function.sql"])
    (tmp_path / "snapshot.sql").write_text(
        "PRAGMA foreign_keys=OFF; BEGIN; CREATE TABLE observations(resource_id TEXT, status TEXT);"
        "CREATE INDEX obs_idx ON observations(resource_id); CREATE TABLE snapshot_scope(origin_system TEXT, captured_at TEXT);"
        "INSERT INTO snapshot_scope VALUES ('synthetic','2026-10-01T12:00:00Z');"
        "CREATE TABLE extended(resource_id TEXT, record_json TEXT CHECK(json_valid(record_json)));"
        "INSERT INTO observations VALUES ('synthetic_1','ABSENT'), ('synthetic_2','PRESENT');"
        "INSERT INTO extended VALUES ('synthetic_3','{\"status\":\"NOT_FOUND\"}'); COMMIT;"
    )
    (tmp_path / "service.json").write_text(json.dumps({"service_exports": {
        "synthetic_service": {"lookups": [{"resource_id": "synthetic_3", "status_code": 404},
                                           {"resource_id": "synthetic_4", "status": "DELETED"}]}
    }}))
    # The authorizer must reject filesystem/extension access, not just report
    # malformed data after executing a dangerous script.
    external = tmp_path / "should-not-exist.db"
    (tmp_path / "danger.sql").write_text(
        f"ATTACH DATABASE '{external}' AS external_db; CREATE TABLE external_db.leak (value TEXT);"
    )
    (tmp_path / "corrupt.sql").write_text("CREATE TABLE incomplete (")
    (tmp_path / "danger_function.sql").write_text("SELECT load_extension('synthetic-unapproved-library');")
    result = inspect_coverage(tmp_path)
    assert [f["status"] for f in result["files"]] == ["parsed", "parsed", "invalid", "invalid", "invalid"]
    assert result["files"][0]["observations"] == 3
    assert result["files"][0]["explicit_absences"] == 2
    assert result["files"][1]["observations"] == 2
    assert result["files"][1]["explicit_absences"] == 1
    assert not external.exists()
    assert "synthetic_1" not in str(result)
    assert "should-not-exist.db" not in str(result)


def test_structured_logs_pdf_rows_and_unsupported_layouts(tmp_path):
    import pymupdf
    from PIL import Image
    manifest(tmp_path, ["structured.log", "partial.log", "report.pdf", "ambiguous.pdf", "corrupt.pdf", "image.png", "corrupt.png"])
    (tmp_path / "structured.log").write_text(
        '2026-10-01T12:00:00Z {"event":"lookup_completed","resource_id":"synthetic_1","result":"NOT_FOUND"}\n'
        '2026-10-01T12:00:00Z {"event":"lookup_started","resource_id":"synthetic_2"}\n'
        '2026-10-01T12:00:00Z | INFO | synthetic | trace | lookup_completed | resource_id=synthetic_3 | result=PRESENT\n'
        '2026-10-01T12:00:00Z [INFO] [synthetic] [trace] lookup_completed: resource_id=synthetic_4 result=ABSENT\n'
        '2026-10-01T12:00:00Z level=INFO event=lookup_completed resource_id=synthetic_5 result=NOT_FOUND\n'
        '2026-10-01T12:00:00Z requestId=trace level=INFO function=synthetic message="event=lookup_completed resource_id=synthetic_6 http_status=404"\n'
        '2026-10-01T12:00:00Z <14>1 2026-10-01T12:00:00Z host service - - event=lookup_completed resource_id=synthetic_7 result=PRESENT\n'
    )
    (tmp_path / "partial.log").write_text(
        '2026-10-01T12:00:00Z {"event":"lookup_completed","resource_id":"synthetic_1","result":"NOT_FOUND"}\n'
        'unrecognized line must not silently disappear\n'
    )
    for file, text in [("report.pdf", "- 2026-10-01T12:00:00Z | system | synthetic_1 | PROFILE | ABSENT | synthetic"),
                       ("ambiguous.pdf", "A report mentions synthetic_1 but does not state its status.")]:
        with pymupdf.open() as doc:
            page = doc.new_page(width=1000)
            page.insert_text((20, 30), text)
            doc.save(tmp_path / file)
    (tmp_path / "corrupt.pdf").write_bytes(b"%PDF-broken")
    with Image.new("RGB", (16, 16), (255, 255, 255)) as image:
        image.save(tmp_path / "image.png")
    (tmp_path / "corrupt.png").write_bytes(b"synthetic")
    report = inspect_coverage(tmp_path)
    assert [f["status"] for f in report["files"]] == ["parsed", "unsupported", "parsed", "unsupported", "invalid", "unsupported", "invalid"]
    assert report["files"][0]["observations"] == 6
    assert report["files"][0]["explicit_absences"] == 4
    assert report["files"][1]["observations"] == 0
    assert report["files"][2]["observations"] == 1
    assert report["files"][2]["explicit_absences"] == 1
    assert report["deletion_conclusion"] == "UNKNOWN"
    assert "synthetic_1" not in str(report)


def test_case_windows_keep_missing_future_evidence_out_of_earlier_case(tmp_path):
    (tmp_path / "evidence_files.csv").write_text(
        "file_id,file_path,captured_at\n"
        "evidence_1,good.json,2026-10-01T12:00:00Z\n"
        "evidence_2,missing.json,2026-10-03T12:00:00Z\n"
    )
    (tmp_path / "good.json").write_text('{"records":[{"resource_id":"synthetic_1","status":"ABSENT"}]}')
    (tmp_path / "system_activity.csv").write_text(
        "activity_id,event_time,event_type,resource_id,reported_result,details\n"
        "synthetic,2026-10-01T12:00:00Z,LOOKUP,synthetic_1,deleted,fixture@example.invalid\n"
    )
    (tmp_path / "deletion_requests.csv").write_text(
        "case_id,requested_at,audit_at,email\n"
        "case_1,2026-10-01T00:00:00Z,2026-10-02T00:00:00Z,fixture@example.invalid\n"
        "case_2,2026-10-01T00:00:00Z,2026-10-04T00:00:00Z,fixture@example.invalid\n"
        "case_3,2026-10-04T00:00:00Z,2026-10-01T00:00:00Z,fixture@example.invalid\n"
    )
    report = inspect_coverage(tmp_path, include_cases=True)
    first, second, third = report["cases"]
    assert first["coverage"] == "PARSED_WINDOW"
    assert first["activity_window_count"] == 1
    assert first["gap_source_count"] == 0
    assert first["deletion_conclusion"] == "UNKNOWN"
    assert second["coverage"] == "INCOMPLETE"
    assert second["gap_source_ids"] == ["evidence_2"]
    assert second["deletion_conclusion"] == "UNKNOWN"
    assert third["coverage"] == "UNKNOWN"
    assert report["activity"]["explicit_absences"] == 0
    assert "fixture@example.invalid" not in str(report)
    (tmp_path / "system_activity.csv").unlink()
    missing = inspect_coverage(tmp_path, include_cases=True)
    assert missing["cases"][0]["coverage"] == "INCOMPLETE"
    assert "system_activity" in missing["cases"][0]["gap_source_ids"]
    (tmp_path / "system_activity.csv").write_text(
        "activity_id,event_time,event_type,resource_id,reported_result\n"
        "synthetic,2026-10-05T12:00:00Z,LOOKUP,synthetic_1,PRESENT\n"
    )
    future = inspect_coverage(tmp_path, include_cases=True)
    assert future["cases"][0]["coverage"] == "INCOMPLETE"
    assert future["cases"][0]["activity_window_count"] == 0


def test_duplicate_source_ids_and_unsafe_case_ids_remain_unknown(tmp_path):
    (tmp_path / "evidence_files.csv").write_text(
        "file_id,file_path,captured_at\n"
        "evidence_1,good.json,2026-10-01T12:00:00Z\n"
        "evidence_1,good.json,2026-10-01T12:00:00Z\n"
        "fixture@example.invalid,good.json,2026-10-01T12:00:00Z\n"
    )
    (tmp_path / "good.json").write_text('{"records":[{"resource_id":"synthetic_1","status":"ABSENT"}]}')
    (tmp_path / "deletion_requests.csv").write_text(
        "case_id,requested_at,audit_at\n"
        "fixture@example.invalid,2026-10-01T00:00:00Z,2026-10-02T00:00:00Z\n"
    )
    report = inspect_coverage(tmp_path, include_cases=True)
    assert [f["status"] for f in report["files"]] == ["invalid", "invalid", "invalid"]
    assert report["files"][0]["diagnostic"] == "duplicate_source_id"
    assert report["files"][1]["diagnostic"] == "duplicate_source_id"
    assert report["cases"][0]["case_id"] == "request-row-1"
    assert report["cases"][0]["coverage"] == "UNKNOWN"
    assert "fixture@example.invalid" not in str(report)

def test_case_gap_details_are_bounded(tmp_path):
    manifest(tmp_path, [f"missing_{i}.json" for i in range(25)])
    (tmp_path / "deletion_requests.csv").write_text(
        "case_id,requested_at,audit_at\ncase_1,2026-10-01T00:00:00Z,2026-10-02T00:00:00Z\n"
    )
    result = inspect_coverage(tmp_path, include_cases=True)
    case = result["cases"][0]
    assert case["coverage"] == "INCOMPLETE"
    assert case["gap_source_count"] == 26  # 25 absent sources plus missing activity index
    assert len(case["gap_source_ids"]) == 20

def test_ambiguous_json_conflicting_statuses_and_duplicate_manifest_headers(tmp_path):
    manifest(tmp_path, ["duplicate.json", "conflict.json", "nonfinite.json"])
    (tmp_path / "duplicate.json").write_text(
        '{"records":[{"resource_id":"synthetic","status":"PRESENT","status":"ABSENT"}]}'
    )
    (tmp_path / "conflict.json").write_text(
        '{"records":[{"resource_id":"synthetic","status":"PRESENT","status_code":404}]}'
    )
    (tmp_path / "nonfinite.json").write_text('{"records":[{"resource_id":"synthetic","status":NaN}]}')
    result = inspect_coverage(tmp_path)
    assert [f["status"] for f in result["files"]] == ["invalid", "invalid", "invalid"]
    assert all(f["explicit_absences"] == 0 for f in result["files"])
    (tmp_path / "evidence_files.csv").write_text(
        "file_id,file_path,file_path,captured_at\n"
        "evidence_1,good.json,bad.json,2026-10-01T12:00:00Z\n"
    )
    assert inspect_coverage(tmp_path)["coverage"] == "UNKNOWN"
