"""Tests for recording manifest creation and validation."""

import json
from datetime import UTC, datetime

import pytest

from manifest import (
    build_manifest,
    read_manifest,
    validate_recording_against_manifest,
    write_manifest,
)


def test_build_manifest_includes_checksum_size_and_identity(tmp_path):
    recording = tmp_path / "recording-g2.json"
    recording.write_text('{"station_id": "station-001"}', encoding="utf-8")
    created_at = datetime.now(UTC).isoformat()

    manifest = build_manifest(
        recording_path=recording,
        station_id="station-001",
        created_at=created_at,
        s3_object_key="station-001/2026/12/02/16/recording-g2.json",
        ownership_generation=2,
    )

    assert manifest["manifest_schema_version"] == 1
    assert manifest["recording_id"] == "recording-g2"
    assert manifest["station_id"] == "station-001"
    assert manifest["ownership_generation"] == 2
    assert manifest["size_bytes"] == recording.stat().st_size
    assert len(manifest["sha256"]) == 64


def test_manifest_round_trips_as_json(tmp_path):
    recording = tmp_path / "recording.json"
    recording.write_text('{"status": "SUCCESS"}', encoding="utf-8")
    manifest_path = tmp_path / "recording.manifest.json"

    manifest = build_manifest(
        recording_path=recording,
        station_id="station-001",
        created_at=datetime.now(UTC).isoformat(),
        s3_object_key="station-001/recording.json",
        ownership_generation=3,
    )

    write_manifest(manifest_path, manifest)
    loaded = read_manifest(manifest_path)

    assert loaded == manifest
    assert json.loads(manifest_path.read_text(encoding="utf-8")) == manifest


def test_valid_recording_matches_manifest(tmp_path):
    recording = tmp_path / "recording.json"
    recording.write_text('{"status": "SUCCESS"}', encoding="utf-8")

    manifest = build_manifest(
        recording_path=recording,
        station_id="station-001",
        created_at=datetime.now(UTC).isoformat(),
        s3_object_key="station-001/recording.json",
        ownership_generation=2,
    )

    # No exception means size and SHA-256 both match.
    validate_recording_against_manifest(recording, manifest)


def test_changed_recording_fails_checksum_validation(tmp_path):
    recording = tmp_path / "recording.json"
    recording.write_text('{"status": "SUCCESS"}', encoding="utf-8")

    manifest = build_manifest(
        recording_path=recording,
        station_id="station-001",
        created_at=datetime.now(UTC).isoformat(),
        s3_object_key="station-001/recording.json",
        ownership_generation=2,
    )

    recording.write_text('{"status": "CHANGED"}', encoding="utf-8")

    with pytest.raises(ValueError, match="mismatch"):
        validate_recording_against_manifest(recording, manifest)


def test_read_manifest_rejects_missing_required_field(tmp_path):
    manifest_path = tmp_path / "recording.manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "manifest_schema_version": 1,
                "recording_id": "recording",
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="missing fields"):
        read_manifest(manifest_path)


def test_read_manifest_rejects_unsupported_schema_version(tmp_path):
    manifest_path = tmp_path / "recording.manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "manifest_schema_version": 99,
                "recording_id": "recording",
                "station_id": "station-001",
                "created_at": datetime.now(UTC).isoformat(),
                "size_bytes": 1,
                "sha256": "a" * 64,
                "ownership_generation": 1,
                "s3_object_key": "station-001/recording.json",
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Unsupported manifest schema"):
        read_manifest(manifest_path)