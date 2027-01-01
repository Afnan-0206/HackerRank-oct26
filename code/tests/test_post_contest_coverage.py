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
