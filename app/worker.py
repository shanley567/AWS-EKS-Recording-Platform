"""Station worker lifecycle and Lease coordination."""

import logging
import signal
import time
from threading import Thread

import recordings
import runtime_state
from config import (
    AppConfig,
    load_config,
    load_stations,
    select_worker_stations,
)
from health_server import start_web_server
from lease_manager import LeaseManager
from metrics import (
    generation_cycle_duration_seconds,
    lease_acquisition_failure_total,
    lease_acquisition_success_total,
    lease_owner,
    lease_ownership_generation,
    lease_release_failure_total,
    lease_release_total,
    lease_renewal_total,
    lease_takeover_total,
    worker_shutdowns_total,
)


logger = logging.getLogger(__name__)


def configure_logging(config: AppConfig) -> None:
    """Configure application logging once at process startup."""
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)-8s %(message)s",
    )


def handle_shutdown(signum, _frame) -> None:
    """Mark the process as draining; cleanup occurs in the worker thread."""
    if runtime_state.shutdown_requested.is_set():
        return

    logger.info("Shutdown signal received | signal=%s", signum)
    worker_shutdowns_total.inc()
    runtime_state.shutdown_requested.set()


def register_shutdown_handlers() -> None:
    """Register SIGTERM and SIGINT handlers on the main thread."""
    signal.signal(signal.SIGTERM, handle_shutdown)
    signal.signal(signal.SIGINT, handle_shutdown)


def renew_lease_loop(
    lease_manager: LeaseManager,
    config: AppConfig,
) -> None:
    """Renew the Lease every 30 seconds; stop if renewal fails."""
    station_id = config.station_id
    holder_identity = config.holder_identity

    while not runtime_state.lease_lost.wait(30):
        try:
            if not lease_manager.renew():
                logger.error(
                    "Lease ownership lost "
                    "| station=%s generation=%s",
                    station_id,
                    lease_manager.generation,
                )

                runtime_state.lease_ready = False
                runtime_state.lease_owned.clear()
                runtime_state.lease_lost.set()
                runtime_state.shutdown_requested.set()

                try:
                    lease_owner.remove(station_id, holder_identity)
                except KeyError:
                    pass

                return

            lease_renewal_total.labels(station=station_id).inc()
            logger.info(
                "Lease renewed | station=%s generation=%s",
                station_id,
                lease_manager.generation,
            )

        except Exception:
            logger.exception(
                "Lease renewal failed | station=%s",
                station_id,
            )

            # Fail closed if Kubernetes cannot confirm a successful renewal.
            runtime_state.lease_ready = False
            runtime_state.lease_owned.clear()
            runtime_state.lease_lost.set()
            runtime_state.shutdown_requested.set()

            try:
                lease_owner.remove(station_id, holder_identity)
            except KeyError:
                pass

            return


def acquire_lease(
    lease_manager: LeaseManager,
    config: AppConfig,
) -> bool:
    """Wait for Lease ownership or stop when shutdown is requested."""
    station_id = config.station_id
    holder_identity = config.holder_identity

    while not runtime_state.shutdown_requested.is_set():
        logger.info(
            "Attempting Lease acquisition | station=%s",
            station_id,
        )

        try:
            if lease_manager.acquire():
                lease_acquisition_success_total.labels(
                    station=station_id
                ).inc()

                runtime_state.lease_owned.set()
                runtime_state.lease_ready = True

                lease_ownership_generation.labels(
                    station=station_id
                ).set(lease_manager.generation)

                lease_owner.labels(
                    station=station_id,
                    holder=holder_identity,
                ).set(1)

                if lease_manager.takeover_occurred:
                    lease_takeover_total.labels(
                        station=station_id
                    ).inc()

                    logger.warning(
                        "Lease takeover completed "
                        "| station=%s generation=%s",
                        station_id,
                        lease_manager.generation,
                    )

                logger.info(
                    "Lease acquired | station=%s generation=%s",
                    station_id,
                    lease_manager.generation,
                )
                return True

            lease_acquisition_failure_total.labels(
                station=station_id
            ).inc()

            logger.info(
                "Lease is held by another worker | station=%s",
                station_id,
            )

        except Exception:
            lease_acquisition_failure_total.labels(
                station=station_id
            ).inc()

            logger.exception(
                "Lease acquisition failed | station=%s",
                station_id,
            )

        # Event.wait() makes the retry delay interruptible by SIGTERM/SIGINT.
        runtime_state.shutdown_requested.wait(5)

    return False


def run_worker() -> None:
    """Start the application, process recordings, and release the Lease."""
    config = load_config()
    configure_logging(config)

    stations = load_stations(config.stations_file)
    stations = select_worker_stations(stations, config.station_id)

    config.output_dir.mkdir(parents=True, exist_ok=True)

    logger.info("Synthetic Generator Starting")
    logger.info("Bucket: %s", config.bucket_name)
    logger.info("Stations Configured: %s", len(stations))
    logger.info(
        "Station List: %s",
        ", ".join(
            f"{station['id']} ({station['name']})"
            for station in stations
        ),
    )
    logger.info("Output Directory: %s", config.output_dir.absolute())
    logger.info(
        "Generation Interval: %s seconds",
        config.generation_interval_seconds,
    )

    register_shutdown_handlers()

    # Keep health and metrics available while acquiring the Lease.
    Thread(target=start_web_server, daemon=True).start()

    s3_client = recordings.create_s3_client()
    lease_manager = None
    renewal_thread = None

    try:
        if config.leases_enabled:
            runtime_state.lease_ready = False

            lease_manager = LeaseManager(
                config.station_id,
                config.holder_identity,
            )

            if not acquire_lease(lease_manager, config):
                return

            renewal_thread = Thread(
                target=renew_lease_loop,
                args=(lease_manager, config),
                daemon=True,
            )
            renewal_thread.start()
        else:
            runtime_state.lease_ready = True
            logger.warning(
                "Leases disabled; running without station ownership protection"
            )

        while (
            not runtime_state.shutdown_requested.is_set()
            and not runtime_state.lease_lost.is_set()
        ):
            cycle_start = time.time()

            logger.info(
                "Generation cycle started | stations=%s",
                len(stations),
            )

            for station in stations:
                if runtime_state.lease_lost.is_set():
                    logger.error(
                        "Stopping generation because Lease ownership was lost"
                    )
                    break

                if not station["enabled"]:
                    logger.info(
                        "Station skipped | station_id=%s enabled=false",
                        station["id"],
                    )
                    continue

                recording_path = recordings.create_recording(
                    station=station,
                    config=config,
                    lease_manager=lease_manager,
                )

                if recording_path is None:
                    # The ownership check fenced this worker.
                    break

                if station["id"] == config.fault_injection_station:
                    logger.warning(
                        "Fault injection active | station_id=%s",
                        station["id"],
                    )

            cycle_duration = time.time() - cycle_start
            generation_cycle_duration_seconds.observe(cycle_duration)

            logger.info(
                "Generation cycle completed | duration_seconds=%.2f",
                cycle_duration,
            )

            if runtime_state.lease_lost.is_set():
                break

            station_filter = (
                config.station_id if config.leases_enabled else None
            )

            recordings.process_spool(
                config=config,
                s3_client=s3_client,
                lease_manager=lease_manager,
                station_filter=station_filter,
            )

            if runtime_state.shutdown_requested.is_set():
                break

            logger.info(
                "Sleeping before next cycle | sleep_seconds=%s",
                config.generation_interval_seconds,
            )
            runtime_state.shutdown_requested.wait(
                config.generation_interval_seconds
            )

    finally:
        # Mark the pod not-ready before stopping renewal and releasing ownership.
        runtime_state.lease_ready = False
        runtime_state.lease_lost.set()

        if renewal_thread is not None:
            renewal_thread.join(timeout=10)

            if renewal_thread.is_alive():
                logger.warning(
                    "Lease renewal thread did not stop before cleanup timeout"
                )

        if (
            lease_manager is not None
            and runtime_state.lease_owned.is_set()
        ):
            station_id = config.station_id

            try:
                released = lease_manager.release()

                if released:
                    lease_release_total.labels(station=station_id).inc()
                    logger.info("Lease released | station=%s", station_id)
                else:
                    lease_release_failure_total.labels(
                        station=station_id
                    ).inc()
                    logger.warning(
                        "Lease release skipped; worker is no longer holder "
                        "| station=%s",
                        station_id,
                    )

            except Exception:
                lease_release_failure_total.labels(
                    station=station_id
                ).inc()
                logger.exception(
                    "Lease release failed | station=%s",
                    station_id,
                )

            finally:
                runtime_state.lease_owned.clear()

                try:
                    lease_owner.remove(
                        station_id,
                        config.holder_identity,
                    )
                except KeyError:
                    pass

        logger.info(
            "Worker exiting | station=%s",
            config.station_id or "ALL",
        )