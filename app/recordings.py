"""Recording generation, local spool handling, retries, and S3 uploads."""

import json
import logging
import os
import random
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import boto3

import runtime_state
from config import AppConfig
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


logger = logging.getLogger(__name__)


def create_recording(
    station: dict,
    config: AppConfig,
    s3_client,
) -> Path:
    """Write one synthetic recording and its retry metadata to the spool."""
    station_id = station["id"]
    now = datetime.now(UTC)

    payload = {
        "station_id": station_id,
        "station_name": station["name"],
        "country": station["country"],
        "genre": station["genre"],
        "timestamp": now.isoformat(),
        "signal_strength": random.randint(80, 100),
        "status": "SUCCESS",
    }

    station_dir = config.output_dir / station_id
    station_dir.mkdir(parents=True, exist_ok=True)

    # Epoch seconds match the existing S3 object naming convention.
    recording_path = station_dir / f"{int(time.time())}.json"

    with recording_path.open("w", encoding="utf-8") as file:
        json.dump(payload, file)

    metadata_path = recording_path.with_suffix(".metadata.json")
    create_retry_metadata(metadata_path)

    recordings_generated_total.labels(station=station_id).inc()
    latest_recording_timestamp.labels(station=station_id).set(time.time())

    logger.info(
        "Recording generated | station=%s file=%s signal_strength=%s",
        station_id,
        recording_path,
        payload["signal_strength"],
    )

    return recording_path


def create_retry_metadata(metadata_path: Path) -> None:
    """Create retry metadata alongside a newly generated recording."""
    now = datetime.now(timezone.utc).isoformat()

    metadata = {
        "retry_count": 0,
        "created_at": now,
        "next_attempt": now,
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

    # Handle older metadata timestamps that have no timezone offset.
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


def upload_file(
    filepath: Path,
    station: str,
    config: AppConfig,
    s3_client,
) -> None:
    """Upload a recording under a station/date-partitioned S3 key."""
    current_time = datetime.now(UTC)
    object_key = (
        f"{station}/"
        f"{current_time.strftime('%Y/%m/%d/%H')}/"
        f"{filepath.name}"
    )

    logger.info(
        "Uploading file | station=%s bucket=%s key=%s",
        station,
        config.bucket_name,
        object_key,
    )

    upload_start = time.time()

    s3_client.upload_file(
        str(filepath),
        config.bucket_name,
        object_key,
    )

    upload_duration_seconds.labels(station=station).observe(
        time.time() - upload_start
    )

    logger.info(
        "Upload successful | station=%s key=%s",
        station,
        object_key,
    )


def process_spool(
    config: AppConfig,
    s3_client,
    station_filter: str | None = None,
) -> None:
    """Upload retry-eligible spool items, optionally for one station."""
    pending_count = 0
    oldest_file_age = 0

    config.output_dir.mkdir(parents=True, exist_ok=True)

    for file_path in config.output_dir.rglob("*.json"):
        if runtime_state.lease_lost.is_set():
            logger.error("Stopping spool processing because Lease was lost")
            break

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

        try:
            if not should_retry(metadata_path):
                continue

            upload_file(
                filepath=file_path,
                station=station,
                config=config,
                s3_client=s3_client,
            )

            s3_upload_success_total.labels(station=station).inc()
            latest_successful_upload_timestamp.labels(
                station=station
            ).set(time.time())

            # Remove the recording only after S3 confirms the upload.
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
    """Create an S3 client using the normal boto3 credential chain."""
    return boto3.client("s3")