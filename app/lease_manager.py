"""Acquire, renew, and release station Leases with an ownership generation."""

from datetime import datetime, timedelta, timezone

from kubernetes import client, config
from kubernetes.client.rest import ApiException


LEASE_DURATION_SECONDS = 60


def _utc_datetime(value):
    """Convert a Kubernetes timestamp to an aware UTC datetime."""
    if value is None:
        return None

    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def calculate_next_generation(
    current_generation: int | None,
    current_holder: str,
    candidate_holder: str,
    has_previous_owner: bool,
) -> int:
    """Return the generation to use for a Lease acquisition.

    A new Lease begins at generation zero. Reacquiring a released Lease or
    taking over a different holder advances its generation. Renewals do not
    call this function and therefore never advance the generation.
    """
    generation = current_generation or 0

    if current_holder == candidate_holder:
        return generation

    if current_holder or has_previous_owner:
        return generation + 1

    return generation


class LeaseManager:
    """Manage one station's Kubernetes Lease."""

    def __init__(self, station_id: str, holder_identity: str):
        self.station_id = station_id
        self.holder_identity = holder_identity
        self.namespace = "radio-platform"
        self.generation: int | None = None
        self.takeover_occurred = False

        try:
            config.load_incluster_config()
        except config.ConfigException:
            # Supports local development with the current kubeconfig context.
            config.load_kube_config()

        self.api = client.CoordinationV1Api()

    def acquire(self) -> bool:
        """Create a Lease or acquire it after its current holder expires."""
        self.takeover_occurred = False
        now = datetime.now(timezone.utc)

        new_lease = client.V1Lease(
            metadata=client.V1ObjectMeta(
                name=self.station_id,
                namespace=self.namespace,
            ),
            spec=client.V1LeaseSpec(
                holder_identity=self.holder_identity,
                lease_duration_seconds=LEASE_DURATION_SECONDS,
                acquire_time=now,
                renew_time=now,
                lease_transitions=0,
            ),
        )

        try:
            created = self.api.create_namespaced_lease(
                namespace=self.namespace,
                body=new_lease,
            )
            self.generation = self._generation_from(created)
            return True

        except ApiException as error:
            if error.status != 409:
                raise

        current = self.api.read_namespaced_lease(
            name=self.station_id,
            namespace=self.namespace,
        )

        if current.spec is None:
            return False

        spec = current.spec
        current_holder = spec.holder_identity or ""
        old_generation = spec.lease_transitions or 0
        current_renew_time = _utc_datetime(spec.renew_time)
        duration = spec.lease_duration_seconds or LEASE_DURATION_SECONDS

        is_expired = (
            not current_holder
            or current_renew_time is None
            or current_renew_time + timedelta(seconds=duration) <= now
        )

        if current_holder != self.holder_identity and not is_expired:
            return False

        # acquire_time remains present when release() clears holderIdentity.
        # That lets a new owner advance the generation after graceful release.
        has_previous_owner = (
            spec.acquire_time is not None
            or old_generation > 0
        )

        next_generation = calculate_next_generation(
            current_generation=old_generation,
            current_holder=current_holder,
            candidate_holder=self.holder_identity,
            has_previous_owner=has_previous_owner,
        )

        self.takeover_occurred = next_generation > old_generation

        # Mutate the existing spec to preserve fields we do not manage.
        spec.holder_identity = self.holder_identity
        spec.lease_duration_seconds = LEASE_DURATION_SECONDS
        spec.acquire_time = now
        spec.renew_time = now
        spec.lease_transitions = next_generation

        try:
            updated = self.api.replace_namespaced_lease(
                name=self.station_id,
                namespace=self.namespace,
                body=current,
            )
        except ApiException as error:
            if error.status == 409:
                # A concurrent worker changed the Lease first.
                return False
            raise

        self.generation = self._generation_from(updated, next_generation)
        return self.generation == next_generation

    def get_current_generation(self) -> int | None:
        """Return the generation only if this pod is still the Lease holder."""
        current = self.api.read_namespaced_lease(
            name=self.station_id,
            namespace=self.namespace,
        )

        if (
            current.spec is None
            or current.spec.holder_identity != self.holder_identity
        ):
            return None

        return current.spec.lease_transitions or 0

    def is_current_owner(self) -> bool:
        """Check that holder identity and generation still match this worker."""
        if self.generation is None:
            return False

        try:
            current_generation = self.get_current_generation()
        except ApiException:
            # Treat API uncertainty as loss of ownership.
            return False

        return current_generation == self.generation

    def renew(self) -> bool:
        """Renew only while this worker owns the same Lease generation."""
        if self.generation is None:
            return False

        current = self.api.read_namespaced_lease(
            name=self.station_id,
            namespace=self.namespace,
        )

        if current.spec is None:
            return False

        if current.spec.holder_identity != self.holder_identity:
            return False

        current_generation = current.spec.lease_transitions or 0
        if current_generation != self.generation:
            return False

        current.spec.renew_time = datetime.now(timezone.utc)
        current.spec.lease_duration_seconds = LEASE_DURATION_SECONDS

        try:
            updated = self.api.replace_namespaced_lease(
                name=self.station_id,
                namespace=self.namespace,
                body=current,
            )
        except ApiException as error:
            if error.status == 409:
                return False
            raise

        return (
            updated.spec is not None
            and updated.spec.holder_identity == self.holder_identity
            and (updated.spec.lease_transitions or 0) == self.generation
        )

    def release(self) -> bool:
        """Clear this worker's holder identity without deleting the Lease."""
        if self.generation is None:
            return False

        current = self.api.read_namespaced_lease(
            name=self.station_id,
            namespace=self.namespace,
        )

        if (
            current.spec is None
            or current.spec.holder_identity != self.holder_identity
            or (current.spec.lease_transitions or 0) != self.generation
        ):
            return False

        current.spec.holder_identity = ""
        current.spec.renew_time = datetime.now(timezone.utc)

        try:
            self.api.replace_namespaced_lease(
                name=self.station_id,
                namespace=self.namespace,
                body=current,
            )
            return True
        except ApiException as error:
            if error.status == 409:
                return False
            raise

    @staticmethod
    def _generation_from(lease, fallback: int = 0) -> int:
        """Read transitions from a returned Lease, using fallback if absent."""
        if lease.spec is None or lease.spec.lease_transitions is None:
            return fallback
        return lease.spec.lease_transitions