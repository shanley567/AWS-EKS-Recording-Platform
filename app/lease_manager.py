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


class LeaseManager:
    """Acquire, renew, and release one station's Kubernetes Lease."""

    def __init__(self, station_id: str, holder_identity: str):
        self.station_id = station_id
        self.holder_identity = holder_identity
        self.namespace = "radio-platform"

        try:
            config.load_incluster_config()
        except config.ConfigException:
            # Supports local development with the current kubeconfig context.
            config.load_kube_config()

        self.api = client.CoordinationV1Api()

    def acquire(self) -> bool:
        """Create a Lease, or take it over after its current holder expires."""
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
            self.api.create_namespaced_lease(
                namespace=self.namespace,
                body=new_lease,
            )
            return True
        except ApiException as error:
            if error.status != 409:
                raise

        current = self.api.read_namespaced_lease(
            name=self.station_id,
            namespace=self.namespace,
        )

        spec = current.spec
        current_holder = spec.holder_identity or ""
        current_renew_time = _utc_datetime(spec.renew_time)
        duration = spec.lease_duration_seconds or LEASE_DURATION_SECONDS

        is_expired = (
            not current_holder
            or current_renew_time is None
            or current_renew_time + timedelta(seconds=duration) <= now
        )

        if current_holder != self.holder_identity and not is_expired:
            return False

        transitions = spec.lease_transitions or 0
        if current_holder and current_holder != self.holder_identity:
            transitions += 1

        current.spec = client.V1LeaseSpec(
            holder_identity=self.holder_identity,
            lease_duration_seconds=LEASE_DURATION_SECONDS,
            acquire_time=now,
            renew_time=now,
            lease_transitions=transitions,
        )

        try:
            self.api.replace_namespaced_lease(
                name=self.station_id,
                namespace=self.namespace,
                body=current,
            )
            return True
        except ApiException as error:
            if error.status == 409:
                # A concurrent worker updated the Lease first.
                return False
            raise

    def renew(self) -> bool:
        """Extend the Lease only if this worker is still its holder."""
        current = self.api.read_namespaced_lease(
            name=self.station_id,
            namespace=self.namespace,
        )

        if (
            current.spec is None
            or current.spec.holder_identity != self.holder_identity
        ):
            return False

        current.spec.renew_time = datetime.now(timezone.utc)
        current.spec.lease_duration_seconds = LEASE_DURATION_SECONDS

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

    def release(self) -> bool:
        """Clear this worker's holder identity without deleting the Lease."""
        current = self.api.read_namespaced_lease(
            name=self.station_id,
            namespace=self.namespace,
        )

        if (
            current.spec is None
            or current.spec.holder_identity != self.holder_identity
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