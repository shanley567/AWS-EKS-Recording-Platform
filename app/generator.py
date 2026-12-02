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

if __name__ == "__main__":
    run_worker()