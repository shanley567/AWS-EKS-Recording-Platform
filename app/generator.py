import json
import logging
import os
import random
import socket
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Thread

import boto3
import yaml
from flask import Flask, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

from lease_manager import LeaseManager

import signal
from threading import Event, Thread

# ------------------------------------------------------------------
# Configuration
# ------------------------------------------------------------------

BUCKET_NAME = os.getenv(
    "S3_BUCKET_NAME",
    "jsp-radio-recordings-bucket-2026-demo",
)

APP_DIR = Path(__file__).parent

STATIONS_FILE = Path(
    os.getenv(
        "STATIONS_CONFIG_PATH",
        APP_DIR / "stations.local.yaml",
    )
)

OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", "/app/output"))
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

GENERATION_INTERVAL_SECONDS = int(
    os.getenv("GENERATION_INTERVAL_SECONDS", "60")
)

STATION_ID = os.getenv("STATION_ID")

# Kubernetes workers should set this to "true".
# Local development defaults to the existing all-stations mode.

LEASES_ENABLED = os.getenv("LEASES_ENABLED", "false").lower() == "true"

POD_NAME = os.getenv("POD_NAME", socket.gethostname())
HOLDER_IDENTITY = (
    f"{STATION_ID}-worker-{POD_NAME}"
    if STATION_ID
    else None
)

FAULT_INJECTION_STATION = os.getenv("FAULT_INJECTION_STATION")

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)-8s %(message)s",
)

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------
# Station configuration
# ------------------------------------------------------------------

def load_stations() -> list[dict]:
    """Load and validate station configuration from YAML."""
    if not STATIONS_FILE.exists():
        raise FileNotFoundError(
            f"Station configuration file not found: {STATIONS_FILE}"
        )

    with STATIONS_FILE.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file)

    if not config:
        raise ValueError("stations.yaml is empty")

    stations = config.get("stations", [])
    if not stations:
        raise ValueError("No stations configured in stations.yaml")

    required_fields = [
        "id",
        "name",
        "stream_url",
        "country",
        "genre",
        "enabled",
        "segment_duration_seconds",
    ]

    validated_stations = []

    for station in stations:
        missing_fields = [
            field for field in required_fields if field not in station
        ]

        if missing_fields:
            raise ValueError(
                f"Station '{station.get('id', 'unknown')}' "
                f"is missing required fields: {', '.join(missing_fields)}"
            )

        validated_stations.append(station)

    return sorted(validated_stations, key=lambda station: station["id"])


STATIONS = load_stations()

if STATION_ID:
    STATIONS = [
        station for station in STATIONS if station["id"] == STATION_ID
    ]

    if not STATIONS:
        raise ValueError(
            f"STATION_ID={STATION_ID!r} does not match a configured station"
        )

if LEASES_ENABLED and not STATION_ID:
    raise RuntimeError(
        "STATION_ID is required when LEASES_ENABLED=true"
    )

# ------------------------------------------------------------------
# Lease renewal
# ------------------------------------------------------------------

def renew_lease_loop(lease_manager: LeaseManager) -> None:
    """Renew every 30 seconds; stop the worker if ownership is uncertain."""
    global lease_ready

    while not lease_lost.wait(30):
        try:
            if not lease_manager.renew():
                logger.error("Lease ownership lost | station=%s", STATION_ID)
                lease_ready = False
                lease_owned.clear()
                lease_lost.set()
                shutdown_requested.set()
                lease_owner.remove(STATION_ID, HOLDER_IDENTITY)
                return

            lease_renewal_total.labels(station=STATION_ID).inc()
            logger.info("Lease renewed | station=%s", STATION_ID)

        except Exception:
            logger.exception(
                "Lease renewal failed | station=%s",
                STATION_ID,
            )
            lease_ready = False
            lease_owned.clear()
            lease_lost.set()
            shutdown_requested.set()
            lease_owner.remove(STATION_ID, HOLDER_IDENTITY)
            return


# ------------------------------------------------------------------
# Shutdown signal handling
# ------------------------------------------------------------------

def handle_shutdown(signum, frame):
    """Mark the worker as draining; cleanup runs in the main thread."""
    if shutdown_requested.is_set():
        return

    logger.info("Shutdown signal received | signal=%s", signum)
    worker_shutdowns_total.inc()
    shutdown_requested.set()


def register_shutdown_handlers():
    """Register process signals from the main thread."""
    signal.signal(signal.SIGTERM, handle_shutdown)
    signal.signal(signal.SIGINT, handle_shutdown)


# ------------------------------------------------------------------
# Lease renewal
# ------------------------------------------------------------------

def renew_lease_loop(lease_manager: LeaseManager) -> None:
    """Renew the Lease every 30 seconds; stop if ownership is uncertain."""
    global lease_ready

    # A normal shutdown does not stop renewal immediately. The worker keeps
    # its Lease while it finishes its current generation/upload cycle.
    while not lease_lost.wait(30):
        try:
            if not lease_manager.renew():
                logger.error("Lease ownership lost | station=%s", STATION_ID)
                lease_ready = False
                lease_owned.clear()
                lease_lost.set()
                shutdown_requested.set()

                try:
                    lease_owner.remove(STATION_ID, HOLDER_IDENTITY)
                except KeyError:
                    pass

                return

            lease_renewal_total.labels(station=STATION_ID).inc()
            logger.info("Lease renewed | station=%s", STATION_ID)

        except Exception:
            logger.exception(
                "Lease renewal failed | station=%s",
                STATION_ID,
            )
            lease_ready = False
            lease_owned.clear()
            lease_lost.set()
            shutdown_requested.set()

            try:
                lease_owner.remove(STATION_ID, HOLDER_IDENTITY)
            except KeyError:
                pass

            return


# ------------------------------------------------------------------
# Worker lifecycle
# ------------------------------------------------------------------

def run_worker() -> None:
    """Acquire ownership, run work, and release the Lease on shutdown."""
    global lease_ready

    # Python only allows signal handlers to be registered from the main
    # thread, so run_worker() must be called from the main program thread.
    register_shutdown_handlers()

    logger.info("===================================================")
    logger.info("Synthetic Generator Starting")
    logger.info("Bucket: %s", BUCKET_NAME)
    logger.info("Stations Configured: %s", len(STATIONS))
    logger.info(
        "Station List: %s",
        ", ".join(
            f"{station['id']} ({station['name']})"
            for station in STATIONS
        ),
    )
    logger.info("Output Directory: %s", OUTPUT_DIR.absolute())
    logger.info("Metrics Endpoint: http://0.0.0.0:8000/metrics")
    logger.info("Liveness Endpoint: http://0.0.0.0:8000/health/live")
    logger.info("Readiness Endpoint: http://0.0.0.0:8000/health/ready")
    logger.info("Generation Interval: %s seconds", GENERATION_INTERVAL_SECONDS)
    logger.info("===================================================")

    # Start the server once so metrics and readiness remain available
    # during Lease acquisition and while the worker is running.
    Thread(target=start_web_server, daemon=True).start()

    lease_manager = None
    renewal_thread = None

    try:
        # ----------------------------------------------------------
        # Acquire the Lease before generating any recordings.
        # ----------------------------------------------------------
        if LEASES_ENABLED:
            lease_manager = LeaseManager(STATION_ID, HOLDER_IDENTITY)

            while not shutdown_requested.is_set():
                logger.info(
                    "Attempting lease acquisition | station=%s",
                    STATION_ID,
                )

                try:
                    if lease_manager.acquire():
                        lease_acquisition_success_total.labels(
                            station=STATION_ID
                        ).inc()

                        lease_owned.set()
                        lease_ready = True

                        lease_owner.labels(
                            station=STATION_ID,
                            holder=HOLDER_IDENTITY,
                        ).set(1)

                        logger.info(
                            "Lease acquired | station=%s",
                            STATION_ID,
                        )
                        break

                    lease_acquisition_failure_total.labels(
                        station=STATION_ID
                    ).inc()

                    logger.info(
                        "Lease is held by another worker | station=%s",
                        STATION_ID,
                    )

                except Exception:
                    lease_acquisition_failure_total.labels(
                        station=STATION_ID
                    ).inc()

                    logger.exception(
                        "Lease acquisition failed | station=%s",
                        STATION_ID,
                    )

                # Event.wait() makes the five-second retry delay interruptible
                # by SIGTERM or SIGINT.
                shutdown_requested.wait(5)

            # A shutdown during acquisition exits without recording.
            if shutdown_requested.is_set():
                return

            if not lease_owned.is_set():
                raise RuntimeError(
                    "Worker did not acquire its station Lease"
                )

            renewal_thread = Thread(
                target=renew_lease_loop,
                args=(lease_manager,),
                daemon=True,
            )
            renewal_thread.start()

        else:
            # Local development can run all stations without Kubernetes.
            lease_ready = True
            logger.warning(
                "Leases disabled; running without station ownership protection"
            )

        # ----------------------------------------------------------
        # Main generation loop.
        #
        # A shutdown signal finishes the current cycle, then prevents the
        # next cycle from starting. Lease renewal remains active until the
        # finally block begins.
        # ----------------------------------------------------------
        while (
            not shutdown_requested.is_set()
            and not lease_lost.is_set()
        ):
            cycle_start = time.time()

            logger.info(
                "Generation cycle started | stations=%s",
                len(STATIONS),
            )

            for station in STATIONS:
                # If renewal detects that ownership has been lost, do not
                # start processing another station.
                if lease_lost.is_set():
                    logger.error(
                        "Stopping generation because Lease ownership was lost"
                    )
                    break

                station_id = station["id"]
                station_name = station["name"]
                country = station["country"]
                genre = station["genre"]

                if not station["enabled"]:
                    logger.info(
                        "Station skipped | station_id=%s enabled=false",
                        station_id,
                    )
                    continue

                if (
                    FAULT_INJECTION_STATION is not None
                    and station_id == FAULT_INJECTION_STATION
                ):
                    logger.warning(
                        "Fault injection active | station_id=%s",
                        station_id,
                    )
                    continue

                logger.info(
                    "Recording queued | station=%s file=%s",
                    station_id,
                    filename,
                )

            cycle_duration = round(time.time() - cycle_start, 2)
            generation_cycle_duration_seconds.observe(cycle_duration)

            logger.info(
                "Generation cycle completed | stations_processed=%s "
                "duration_seconds=%s",
                len(
                    [
                        station
                        for station in STATIONS
                        if station["enabled"]
                    ]
                ),
                cycle_duration,
            )

            # Don't start upload work after Lease loss. During normal
            # shutdown, finish this cycle's spool processing before exit.
            if lease_lost.is_set():
                break

            logger.info("Running spool processor")

            station_filter = STATION_ID if LEASES_ENABLED else None
            process_spool(station_filter=station_filter)

            # Finish the current cycle, but don't start another one after
            # a shutdown request.
            if shutdown_requested.is_set():
                break

            logger.info(
                "Sleeping before next cycle | sleep_seconds=%s",
                GENERATION_INTERVAL_SECONDS,
            )

            # SIGTERM or SIGINT wakes this wait immediately.
            shutdown_requested.wait(GENERATION_INTERVAL_SECONDS)

    finally:
        # Make readiness fail and stop the renewal loop before releasing.
        lease_ready = False
        lease_lost.set()

        if renewal_thread is not None:
            renewal_thread.join(timeout=10)

            if renewal_thread.is_alive():
                logger.warning(
                    "Lease renewal thread did not stop before cleanup timeout"
                )

        # Release only when this worker had acquired the Lease and still
        # believes it owns it. If ownership was lost, don't clear another
        # worker's holder identity.
        if lease_manager is not None and lease_owned.is_set():
            try:
                released = lease_manager.release()

                if released:
                    lease_release_total.labels(station=STATION_ID).inc()
                    logger.info("Lease released | station=%s", STATION_ID)
                else:
                    lease_release_failure_total.labels(
                        station=STATION_ID
                    ).inc()
                    logger.warning(
                        "Lease release skipped; worker is no longer holder "
                        "| station=%s",
                        STATION_ID,
                    )

            except Exception:
                lease_release_failure_total.labels(
                    station=STATION_ID
                ).inc()
                logger.exception(
                    "Lease release failed | station=%s",
                    STATION_ID,
                )

            finally:
                lease_owned.clear()

                try:
                    lease_owner.remove(STATION_ID, HOLDER_IDENTITY)
                except KeyError:
                    pass

        logger.info("Worker exiting | station=%s", STATION_ID or "ALL")


if __name__ == "__main__":
    run_worker()