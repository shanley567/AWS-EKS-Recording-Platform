"""Recording generation, local spool handling, retries, and S3 uploads."""

import json
import logging
import os
import random
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import boto3

import runtime_state
from config import AppConfig
from lease_manager import LeaseManager
from metrics import (
    latest_recording_timestamp,
    latest_successful_upload_timestamp,
    recordings_generated_total,
    s3_upload_failure_total,
    s3_upload_success_total,
    spool_files_pending,
    spool_oldest_file_age_seconds,
    upload_duration_seconds,
    upload_retries_total,
)
from ownership import require_current_owner


logger = logging.getLogger(__name__)


def create_recording(
    station: dict,
    config: AppConfig,
    lease_manager: LeaseManager | None,
) -> Path | None:
    """Write one recording and retry sidecar, or return None if fenced."""
    if not require_current_owner(
        config,
        lease_manager,
        reason="pre_recording",
    ):
        return None

    station_id = station["id"]
    now = datetime.now(UTC)

    generation = (
        lease_manager.generation
        if config.leases_enabled and lease_manager is not None
        else None
    )

    payload = {
        "schema_version": 2,
        "station_id": station_id,
        "station_name": station["name"],
        "country": station["country"],
        "genre": station["genre"],
        "timestamp": now.isoformat(),
        "ownership_generation": generation,
        "signal_strength": random.randint(80, 100),
        "status": "SUCCESS",
    }

    station_dir = config.output_dir / station_id
    station_dir.mkdir(parents=True, exist_ok=True)

    # Nanosecond timestamp plus generation avoids same-second file collisions.
    filename = f"{time.time_ns()}-g{generation if generation is not None else 0}.json"
    recording_path = station_dir / filename

    with recording_path.open("w", encoding="utf-8") as file:
        json.dump(payload, file, indent=2)

    metadata_path = recording_path.with_suffix(".metadata.json")
    create_retry_metadata(
        metadata_path,
        ownership_generation=generation,
    )

    recordings_generated_total.labels(station=station_id).inc()
    latest_recording_timestamp.labels(station=station_id).set(time.time())

    logger.info(
        "Recording generated | station=%s generation=%s file=%s",
        station_id,
        generation,
        recording_path,
    )

    return recording_path


def create_retry_metadata(
    metadata_path: Path,
    ownership_generation: int | None,
) -> None:
    """Create retry metadata and preserve the generation that created it."""
    now = datetime.now(timezone.utc).isoformat()

    metadata = {
        "retry_count": 0,
        "created_at": now,
        "next_attempt": now,
        "ownership_generation": ownership_generation,
    }

    metadata_path.write_text(
        json.dumps(metadata, indent=2),
        encoding="utf-8",
    )


def calculate_backoff_seconds(retry_count: int) -> int:
    """Calculate capped exponential backoff for an upload retry."""
    retry_base_delay_seconds = int(
        os.getenv("RETRY_BASE_DELAY_SECONDS", "30")
    )
    max_retry_delay_seconds = int(
        os.getenv("MAX_RETRY_DELAY_SECONDS", "900")
    )

    return min(
        retry_base_delay_seconds * (2 ** retry_count),
        max_retry_delay_seconds,
    )


def calculate_retry_delay(retry_count: int) -> int:
    """Add jitter to avoid synchronized upload retries."""
    base_delay = calculate_backoff_seconds(retry_count)
    return base_delay + random.randint(0, base_delay // 2)


def should_retry(metadata_path: Path) -> bool:
    """Return whether the spool item is eligible for another upload."""
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    next_attempt = datetime.fromisoformat(metadata["next_attempt"])

    if next_attempt.tzinfo is None:
        next_attempt = next_attempt.replace(tzinfo=timezone.utc)

    return datetime.now(timezone.utc) >= next_attempt


def update_retry_metadata(metadata_path: Path) -> None:
    """Increment retry count and schedule the next upload attempt."""
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["retry_count"] = int(metadata.get("retry_count", 0)) + 1

    upload_retries_total.inc()

    retry_delay = calculate_retry_delay(metadata["retry_count"])
    metadata["next_attempt"] = (
        datetime.now(timezone.utc) + timedelta(seconds=retry_delay)
    ).isoformat()

    metadata_path.write_text(
        json.dumps(metadata, indent=2),
        encoding="utf-8",
    )

    max_retry_attempts = int(os.getenv("MAX_RETRY_ATTEMPTS", "10"))
    if metadata["retry_count"] >= max_retry_attempts:
        logger.error(
            "Retry threshold exceeded | file=%s retries=%s",
            metadata_path,
            metadata["retry_count"],
        )


def _read_ownership_generation(metadata_path: Path) -> int | None:
    """Read the recorded generation; missing or invalid values return None."""
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        value = metadata.get("ownership_generation")
        return value if isinstance(value, int) else None
    except (OSError, json.JSONDecodeError):
        return None


def quarantine_stale_spool_file(
    file_path: Path,
    metadata_path: Path,
) -> None:
    """Move a stale spool item into a unique quarantine filename."""
    quarantine_dir = file_path.parents[1] / "_stale"
    quarantine_dir.mkdir(parents=True, exist_ok=True)

    suffix = uuid4().hex
    stale_recording = quarantine_dir / f"{file_path.stem}-{suffix}.json"
    stale_metadata = quarantine_dir / f"{file_path.stem}-{suffix}.metadata.json"

    if file_path.exists():
        file_path.replace(stale_recording)

    if metadata_path.exists():
        metadata_path.replace(stale_metadata)

    logger.warning(
        "Quarantined stale spool item | recording=%s metadata=%s",
        stale_recording,
        stale_metadata,
    )

def build_s3_object_key(
    station: str,
    created_at: str,
    filename: str,
) -> str:
    """Build a stable S3 key using the recording's creation time.

    Using the recording timestamp rather than upload time keeps retries on
    different days directed to the same S3 key.
    """
    recording_time = datetime.fromisoformat(
        created_at.replace("Z", "+00:00")
    ).astimezone(UTC)

    return (
        f"{station}/"
        f"{recording_time.strftime('%Y/%m/%d/%H')}/"
        f"{filename}"
    )

def upload_file(
    filepath: Path,
    station: str,
    config: AppConfig,
    s3_client,
    ownership_generation: int | None,
) -> None:
    """Upload a recording with its ownership generation in S3 metadata."""
    current_time = datetime.now(UTC)
    object_key = (
        f"{station}/"
        f"{current_time.strftime('%Y/%m/%d/%H')}/"
        f"{filepath.name}"
    )

    extra_args = None
    if ownership_generation is not None:
        extra_args = {
            "Metadata": {
                "ownership-generation": str(ownership_generation),
            }
        }

    logger.info(
        "Uploading file | station=%s generation=%s bucket=%s key=%s",
        station,
        ownership_generation,
        config.bucket_name,
        object_key,
    )

    upload_start = time.time()

    if extra_args is None:
        s3_client.upload_file(
            str(filepath),
            config.bucket_name,
            object_key,
        )
    else:
        s3_client.upload_file(
            str(filepath),
            config.bucket_name,
            object_key,
            ExtraArgs=extra_args,
        )

    upload_duration_seconds.labels(station=station).observe(
        time.time() - upload_start
    )

    logger.info(
        "Upload successful | station=%s generation=%s key=%s",
        station,
        ownership_generation,
        object_key,
    )


def process_spool(
    config: AppConfig,
    s3_client,
    lease_manager: LeaseManager | None,
    station_filter: str | None = None,
) -> None:
    """Upload eligible spool files, rejecting mismatched Lease generations."""
    pending_count = 0
    oldest_file_age = 0

    config.output_dir.mkdir(parents=True, exist_ok=True)

    for file_path in config.output_dir.rglob("*.json"):
        if runtime_state.lease_lost.is_set():
            logger.error("Stopping spool processing because Lease was lost")
            break

        # Do not recursively re-process quarantined recordings.
        if "_stale" in file_path.parts:
            continue

        if file_path.name.endswith(".metadata.json"):
            continue

        station = file_path.parent.name
        if station_filter and station != station_filter:
            continue

        metadata_path = file_path.with_suffix(".metadata.json")
        if not metadata_path.exists():
            logger.warning(
                "Skipping spool file without retry metadata | file=%s",
                file_path,
            )
            continue

        pending_count += 1
        file_age = time.time() - file_path.stat().st_mtime
        oldest_file_age = max(oldest_file_age, file_age)

        queued_generation = _read_ownership_generation(metadata_path)

        if config.leases_enabled:
            current_generation = (
                lease_manager.generation
                if lease_manager is not None
                else None
            )

            # Existing queued items without a generation are not trusted in
            # Lease mode. Quarantine them for manual review.
            if queued_generation != current_generation:
                quarantine_stale_spool_file(file_path, metadata_path)
                continue

            if not require_current_owner(
                config,
                lease_manager,
                reason="pre_upload",
            ):
                break

        try:
            if not should_retry(metadata_path):
                continue

            upload_file(
                filepath=file_path,
                station=station,
                config=config,
                s3_client=s3_client,
                ownership_generation=queued_generation,
            )

            s3_upload_success_total.labels(station=station).inc()
            latest_successful_upload_timestamp.labels(
                station=station
            ).set(time.time())

            # The S3 write succeeded; now remove the local spool copy.
            file_path.unlink()
            metadata_path.unlink()

            logger.info(
                "Spool upload successful | station=%s file=%s",
                station,
                file_path,
            )

        except Exception as error:
            s3_upload_failure_total.labels(station=station).inc()

            try:
                update_retry_metadata(metadata_path)
            except Exception:
                logger.exception(
                    "Failed to update retry metadata | file=%s",
                    metadata_path,
                )

            logger.warning(
                "Spool upload failed | station=%s file=%s error=%s",
                station,
                file_path,
                error,
            )

    spool_files_pending.set(pending_count)
    spool_oldest_file_age_seconds.set(oldest_file_age)


def create_s3_client():
    """Create an S3 client using boto3's normal credential chain."""
    return boto3.client("s3")