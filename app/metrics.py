"""Prometheus metrics used by the application."""

from prometheus_client import Counter, Gauge, Histogram


recordings_generated_total = Counter(
    "recordings_generated_total",
    "Total recordings generated",
    ["station"],
)

s3_upload_success_total = Counter(
    "s3_upload_success_total",
    "Total successful S3 uploads",
    ["station"],
)

s3_upload_failure_total = Counter(
    "s3_upload_failure_total",
    "Total failed S3 uploads",
    ["station"],
)

upload_duration_seconds = Histogram(
    "upload_duration_seconds",
    "Time spent uploading files to S3",
    ["station"],
)

generation_cycle_duration_seconds = Histogram(
    "generation_cycle_duration_seconds",
    "Time taken to complete a generation cycle",
)

latest_recording_timestamp = Gauge(
    "latest_recording_timestamp",
    "Unix timestamp of latest generated recording",
    ["station"],
)

latest_successful_upload_timestamp = Gauge(
    "latest_successful_upload_timestamp",
    "Unix timestamp of latest successful S3 upload",
    ["station"],
)

spool_files_pending = Gauge(
    "spool_files_pending",
    "Files waiting for upload",
)

upload_retries_total = Counter(
    "upload_retries_total",
    "Total upload retries",
)

spool_oldest_file_age_seconds = Gauge(
    "spool_oldest_file_age_seconds",
    "Age of oldest file in spool",
)

lease_acquisition_success_total = Counter(
    "lease_acquisition_success_total",
    "Successful station Lease acquisitions",
    ["station"],
)

lease_acquisition_failure_total = Counter(
    "lease_acquisition_failure_total",
    "Failed station Lease acquisition attempts",
    ["station"],
)

lease_renewal_total = Counter(
    "lease_renewal_total",
    "Successful station Lease renewals",
    ["station"],
)

lease_owner = Gauge(
    "lease_owner",
    "Whether this worker currently owns the station Lease",
    ["station", "holder"],
)

lease_ownership_generation = Gauge(
    "lease_ownership_generation",
    "Ownership generation held by this station worker",
    ["station"],
)

lease_takeover_total = Counter(
    "lease_takeover_total",
    "Successful Lease acquisitions that advanced the generation",
    ["station"],
)

lease_stale_rejection_total = Counter(
    "lease_stale_rejection_total",
    "Work rejected because Lease ownership was stale or uncertain",
    ["station", "reason"],
)

worker_shutdowns_total = Counter(
    "worker_shutdowns_total",
    "Number of worker shutdown signals handled",
)

lease_release_total = Counter(
    "lease_release_total",
    "Successful station Lease releases",
    ["station"],
)

lease_release_failure_total = Counter(
    "lease_release_failure_total",
    "Failed station Lease release attempts",
    ["station"],
)