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