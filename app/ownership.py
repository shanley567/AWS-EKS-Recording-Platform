"""Shared worker-side Lease ownership checks."""

import logging

import runtime_state
from config import AppConfig
from lease_manager import LeaseManager
from metrics import lease_owner, lease_stale_rejection_total


logger = logging.getLogger(__name__)


def require_current_owner(
    config: AppConfig,
    lease_manager: LeaseManager | None,
    reason: str,
) -> bool:
    """Return false and stop the worker if its Lease is stale or uncertain."""
    if not config.leases_enabled:
        return True

    # Once fenced, do not repeatedly query Kubernetes or increment metrics.
    if runtime_state.lease_lost.is_set():
        return False

    current = False

    if lease_manager is not None:
        try:
            current = lease_manager.is_current_owner()
        except Exception:
            # Fail closed for API or transport errors.
            logger.exception(
                "Could not verify Lease ownership | station=%s",
                config.station_id,
            )

    if current:
        return True

    station_id = config.station_id or "unknown"
    holder_identity = config.holder_identity or "unknown"

    lease_stale_rejection_total.labels(
        station=station_id,
        reason=reason,
    ).inc()

    logger.error(
        "Stale or uncertain Lease ownership; stopping work "
        "| station=%s reason=%s generation=%s",
        station_id,
        reason,
        lease_manager.generation if lease_manager else None,
    )

    runtime_state.lease_ready = False
    runtime_state.lease_owned.clear()
    runtime_state.lease_lost.set()
    runtime_state.shutdown_requested.set()

    try:
        lease_owner.remove(station_id, holder_identity)
    except KeyError:
        pass

    return False