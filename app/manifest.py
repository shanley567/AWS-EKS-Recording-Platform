"""Create and validate recording manifests."""

import hashlib
import json
from datetime import datetime
from pathlib import Path


MANIFEST_SCHEMA_VERSION = 1


def sha256_file(recording_path: Path) -> str:
    """Return the SHA-256 hex digest of a recording file."""
    digest = hashlib.sha256()

    with recording_path.open("rb") as file:
        # Read in chunks so this remains suitable for larger recordings.
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def build_manifest(
    recording_path: Path,
    station_id: str,
    created_at: str,
    s3_object_key: str,
    ownership_generation: int | None,
) -> dict:
    
    """Build a deterministic manifest describing one recording."""
    return {
        "manifest_schema_version": MANIFEST_SCHEMA_VERSION,
        "recording_id": recording_path.stem,
        "station_id": station_id,
        "created_at": created_at,
        "size_bytes": recording_path.stat().st_size,
        "sha256": sha256_file(recording_path),
        "ownership_generation": ownership_generation,
        "s3_object_key": s3_object_key,
    }


def write_manifest(manifest_path: Path, manifest: dict) -> None:
    """Write a manifest as readable, stable JSON."""
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def read_manifest(manifest_path: Path) -> dict:
    """Read and validate the basic manifest structure."""
    document = json.loads(manifest_path.read_text(encoding="utf-8"))

    required_fields = {
        "manifest_schema_version",
        "recording_id",
        "station_id",
        "created_at",
        "size_bytes",
        "sha256",
        "ownership_generation",
        "s3_object_key",
    }

    missing_fields = required_fields - document.keys()
    if missing_fields:
        raise ValueError(
            f"Manifest is missing fields: {', '.join(sorted(missing_fields))}"
        )

    if document["manifest_schema_version"] != MANIFEST_SCHEMA_VERSION:
        raise ValueError(
            "Unsupported manifest schema version: "
            f"{document['manifest_schema_version']}"
        )

    if not isinstance(document["size_bytes"], int) or document["size_bytes"] < 0:
        raise ValueError("Manifest size_bytes must be a non-negative integer")

    if (
        not isinstance(document["sha256"], str)
        or len(document["sha256"]) != 64
    ):
        raise ValueError("Manifest sha256 must be a 64-character hex digest")

    try:
        int(document["sha256"], 16)
    except ValueError as error:
        raise ValueError("Manifest sha256 must be hexadecimal") from error

    if document["ownership_generation"] is not None and not isinstance(
        document["ownership_generation"], int
    ):
        raise ValueError(
            "Manifest ownership_generation must be an integer or null"
        )

    # Reject malformed timestamps before the manifest is uploaded.
    datetime.fromisoformat(document["created_at"].replace("Z", "+00:00"))

    return document


def validate_recording_against_manifest(
    recording_path: Path,
    manifest: dict,
) -> None:
    """Raise ValueError if the local recording differs from its manifest."""
    actual_size = recording_path.stat().st_size
    if actual_size != manifest["size_bytes"]:
        raise ValueError(
            f"Recording size mismatch: expected {manifest['size_bytes']}, "
            f"got {actual_size}"
        )

    actual_sha256 = sha256_file(recording_path)
    if actual_sha256 != manifest["sha256"]:
        raise ValueError(
            f"Recording checksum mismatch: expected {manifest['sha256']}, "
            f"got {actual_sha256}"
        )