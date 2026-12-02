"""Shared process state used by the worker and health endpoints."""

from threading import Event


# Set when SIGTERM or SIGINT asks the worker to stop.
shutdown_requested = Event()

# Set after this process acquires its station Lease.
lease_owned = Event()

# Set when Lease ownership is lost or can no longer be trusted.
lease_lost = Event()

# The worker sets this false while acquiring or draining a Lease.
# Local mode sets it true because it does not use Kubernetes Leases.
lease_ready = True