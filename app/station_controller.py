"""Reconcile Station custom resources into worker Deployments."""

import logging
import os
import time

import yaml
from kubernetes import client, config, watch
from kubernetes.client.rest import ApiException

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import Counter, Histogram, start_http_server


# Do not label these metrics with station names or URLs; that can create
# unnecessary high-cardinality or sensitive metric data.
RECONCILIATIONS = Counter(
    "station_controller_reconciliations_total",
    "Station reconciliation attempts by result",
    ["result"],
)
RECONCILIATION_DURATION = Histogram(
    "station_controller_reconciliation_duration_seconds",
    "Time spent reconciling one Station",
)

controller_ready = threading.Event()


GROUP = "radio.example.com"
VERSION = "v1alpha1"
PLURAL = "stations"
WORKER_SERVICE_ACCOUNT = "synthetic-generator"
CONFIG_MOUNT_PATH = "/app/stations.yaml"

logger = logging.getLogger("station-controller")


def validate_station(station):
    """Reject invalid Station specs before changing Kubernetes resources."""
    metadata = station.get("metadata", {})
    spec = station.get("spec", {})
    station_name = metadata.get("name", "unknown")

    # These are the fields required to configure a synthetic station worker.
    required = (
        "id",
        "name",
        "country",
        "genre",
        "enabled",
        "segment_duration_seconds",
    )

    # Reject missing or empty station metadata before creating resources.
    missing = [field for field in required if field not in spec]
    if missing:
        raise ValueError(
            f"Station {station_name!r} is missing fields: {', '.join(missing)}"
        )

    for field in ("id", "name", "country", "genre"):
        if not isinstance(spec[field], str) or not spec[field].strip():
            raise ValueError(f"Station field {field!r} must be a non-empty string")

    if type(spec["enabled"]) is not bool:
        raise ValueError("Station field 'enabled' must be a boolean")

    duration = spec["segment_duration_seconds"]
    if isinstance(duration, bool) or not isinstance(duration, int) or duration < 1:
        raise ValueError(
            "Station field 'segment_duration_seconds' must be a positive integer"
        )

    if not metadata.get("uid"):
        raise ValueError(f"Station {station_name!r} has no Kubernetes UID")

    if not metadata.get("namespace"):
        raise ValueError(f"Station {station_name!r} has no namespace")

def ensure_owned_by_station(existing, station, resource_kind):
    """Refuse to modify resources not already controlled by this Station."""
    station_uid = station["metadata"]["uid"]
    references = existing.metadata.owner_references or []
    controller_references = [
        reference for reference in references if reference.controller
    ]

    # Fail closed: never adopt an unowned resource or another Station's resource.
    if (
        len(controller_references) != 1
        or controller_references[0].uid != station_uid
    ):
        raise RuntimeError(
            f"Refusing to adopt {resource_kind} "
            f"{existing.metadata.namespace}/{existing.metadata.name}; "
            "it is not controlled by this Station"
        )

def owner_reference(station):
    """Build a controller owner reference for generated resources."""
    metadata = station["metadata"]
    return {
        "apiVersion": f"{GROUP}/{VERSION}",
        "kind": "Station",
        "name": metadata["name"],
        "uid": metadata["uid"],
        "controller": True,
        "blockOwnerDeletion": False,
    }


def updated_owner_references(existing_references, station):
    """Add the Station owner reference without taking over another owner."""
    api_client = client.ApiClient()
    references = [
        api_client.sanitize_for_serialization(reference)
        for reference in (existing_references or [])
    ]
    desired = owner_reference(station)

    for reference in references:
        if reference.get("controller") and reference.get("uid") != desired["uid"]:
            raise RuntimeError(
                f"Resource is already controlled by "
                f"{reference.get('kind')}/{reference.get('name')}"
            )
        if reference.get("uid") == desired["uid"]:
            return references

    return references + [desired]


def ensure_station_configmap(core_api, station):
    """Create or update the worker's one-station YAML ConfigMap."""
    metadata = station["metadata"]
    spec = station["spec"]
    name = f'{spec["id"]}-config'
    namespace = metadata["namespace"]
    

    stations_yaml = yaml.safe_dump(
        {"stations": [spec]},
        sort_keys=False,
    )

    body = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": {
                "app.kubernetes.io/managed-by": "station-controller",
                "station-id": spec["id"],
            },
            "ownerReferences": [owner_reference(station)],
        },
        "data": {"stations.yaml": stations_yaml},
    }

    try:
        current = core_api.read_namespaced_config_map(name, namespace)
        ensure_owned_by_station(current, station, "ConfigMap")
    except ApiException as error:
        if error.status != 404:
            raise
        core_api.create_namespaced_config_map(namespace, body)
        logger.info("Created ConfigMap %s/%s", namespace, name)
        return

    references = updated_owner_references(
        current.metadata.owner_references,
        station,
    )
    patch = {}

    if (current.data or {}) != body["data"]:
        patch["data"] = body["data"]

    if references != [
        client.ApiClient().sanitize_for_serialization(reference)
        for reference in (current.metadata.owner_references or [])
    ]:
        patch.setdefault("metadata", {})["ownerReferences"] = references

    if patch:
        core_api.patch_namespaced_config_map(name, namespace, patch)
        logger.info("Updated ConfigMap %s/%s", namespace, name)


def worker_deployment(station):
    """Render the Deployment while preserving the existing worker contract."""
    metadata = station["metadata"]
    spec = station["spec"]
    name = f'{spec["id"]}-worker'
    namespace = metadata["namespace"]
    image = os.environ["WORKER_IMAGE"]

    labels = {
        "app": "station-worker",
        "station-id": spec["id"],
        "app.kubernetes.io/managed-by": "station-controller",
    }

    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": labels,
            "ownerReferences": [owner_reference(station)],
        },
        "spec": {
            "replicas": 1 if spec["enabled"] else 0,
            "strategy": {"type": "Recreate"},
            "selector": {
                "matchLabels": {
                    "app": "station-worker",
                    "station-id": spec["id"],
                }
            },
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "serviceAccountName": WORKER_SERVICE_ACCOUNT,
                    "terminationGracePeriodSeconds": 120,
                                        "topologySpreadConstraints": [
                        {
                            # Spread different station workers across zones
                            # when capacity allows. A single worker remains
                            # schedulable if only one zone has capacity.
                            "maxSkew": 1,
                            "topologyKey": "topology.kubernetes.io/zone",
                            "whenUnsatisfiable": "ScheduleAnyway",
                            "labelSelector": {
                                "matchLabels": {
                                    "app": "station-worker",
                                }
                            },
                        }
                    ],
                    "containers": [
                        {
                            "name": "station-worker",
                            "image": image,
                            "imagePullPolicy": "Always",
                            "ports": [{"name": "http", "containerPort": 8000}],
                            "env": [
                                {"name": "STATION_ID", "value": spec["id"]},
                                {"name": "LEASES_ENABLED", "value": "true"},
                                {
                                    "name": "POD_NAME",
                                    "valueFrom": {
                                        "fieldRef": {
                                            "fieldPath": "metadata.name"
                                        }
                                    },
                                },
                                {
                                    "name": "STATIONS_CONFIG_PATH",
                                    "value": CONFIG_MOUNT_PATH,
                                },
                                {"name": "OUTPUT_DIR", "value": "/app/output"},
                                {
                                    "name": "GENERATION_INTERVAL_SECONDS",
                                    "value": str(
                                        spec["segment_duration_seconds"]
                                    ),
                                },
                                {
                                    "name": "RETRY_BASE_DELAY_SECONDS",
                                    "value": "30",
                                },
                                {
                                    "name": "MAX_RETRY_DELAY_SECONDS",
                                    "value": "900",
                                },
                                {"name": "MAX_RETRY_ATTEMPTS", "value": "10"},
                                {"name": "LOG_LEVEL", "value": "INFO"},
                            ],
                            "volumeMounts": [
                                {
                                    "name": "station-config",
                                    "mountPath": CONFIG_MOUNT_PATH,
                                    "subPath": "stations.yaml",
                                    "readOnly": True,
                                },
                                {
                                "name": "recording-spool",
                                "mountPath": "/app/output",
                            }
                            ],
                            "resources": {
                                "requests": {"cpu": "100m", "memory": "128Mi"},
                                "limits": {"cpu": "500m", "memory": "512Mi"},
                            },
                            "readinessProbe": {
                                "httpGet": {"path": "/health/ready", "port": 8000},
                                "initialDelaySeconds": 5,
                                "periodSeconds": 10,
                                "timeoutSeconds": 2,
                                "failureThreshold": 3,
                            },
                            "livenessProbe": {
                                "httpGet": {"path": "/health/live", "port": 8000},
                                "initialDelaySeconds": 30,
                                "periodSeconds": 30,
                                "timeoutSeconds": 2,
                                "failureThreshold": 3,
                            },
                        }
                    ],
                    "volumes": [
                        {
                            "name": "station-config",
                            "configMap": {"name": f'{spec["id"]}-config'},
                        },
                                                {
                            "name": "recording-spool",
                            "persistentVolumeClaim": {
                                "claimName": "radio-platform-spool",
                            }
                        }
                    ],
                },
            },
        },
    }


def ensure_worker_deployment(apps_api, station):
    """Create or update the worker Deployment for a Station."""
    desired = worker_deployment(station)
    metadata = station["metadata"]
    name = desired["metadata"]["name"]
    namespace = metadata["namespace"]

    try:
        current = apps_api.read_namespaced_deployment(name, namespace)
        ensure_owned_by_station(current, station, "Deployment")
    except ApiException as error:
        if error.status != 404:
            raise
        apps_api.create_namespaced_deployment(namespace, desired)
        logger.info("Created Deployment %s/%s", namespace, name)
        return

    expected_selector = desired["spec"]["selector"]["matchLabels"]
    actual_selector = current.spec.selector.match_labels or {}
    if actual_selector != expected_selector:
        raise RuntimeError(
            f"Deployment {namespace}/{name} has selector {actual_selector}; "
            f"expected {expected_selector}. Deployment selectors are immutable."
        )

    references = updated_owner_references(
        current.metadata.owner_references,
        station,
    )

    # Patch the desired spec so changes to station settings or image are applied.
    apps_api.patch_namespaced_deployment(
        name,
        namespace,
        {
            "metadata": {
                "labels": desired["metadata"]["labels"],
                "ownerReferences": references,
            },
            "spec": desired["spec"],
        },
    )
    logger.info("Reconciled Deployment %s/%s", namespace, name)


def set_station_status(custom_api, station, ready, message):
    """Update status only when it has actually changed."""
    metadata = station["metadata"]
    generation = metadata.get("generation", 1)
    status = dict(station.get("status") or {})
    status.update(
        {
            "observedGeneration": generation,
            "ready": ready,
            "message": message[:1024],
        }
    )

    if status == (station.get("status") or {}):
        return

    custom_api.patch_namespaced_custom_object_status(
        group=GROUP,
        version=VERSION,
        namespace=metadata["namespace"],
        plural=PLURAL,
        name=metadata["name"],
        body={"status": status},
    )


def reconcile_station(core_api, apps_api, custom_api, station):
    """Reconcile a Station into its ConfigMap, Deployment, and status."""
    validate_station(station)
    spec = station["spec"]

    ensure_station_configmap(core_api, station)
    ensure_worker_deployment(apps_api, station)

    deployment = apps_api.read_namespaced_deployment(
        f'{spec["id"]}-worker',
        station["metadata"]["namespace"],
    )
    available = deployment.status.available_replicas or 0

    if not spec["enabled"]:
        ready = True
        message = "Station disabled; worker scaled to zero"
    elif available >= 1:
        ready = True
        message = "Worker is available"
    else:
        ready = False
        message = "Worker Deployment reconciled; waiting for an available replica"

    set_station_status(custom_api, station, ready, message)


def reconcile_and_report(core_api, apps_api, custom_api, station):
    """Log per-Station failures and report them through Station status."""
    started_at = time.monotonic()
    result = "failure"

    try:
        reconcile_station(core_api, apps_api, custom_api, station)
        result = "success"
    except Exception as error:
        logger.exception("Failed to reconcile Station %s/%s", namespace, name)
        try:
            set_station_status(
                custom_api,
                station,
                ready=False,
                message=f"Reconciliation failed: {error}",
            )
        except Exception:
            logger.exception(
                "Failed to update status for Station %s/%s",
                namespace,
                name,
            )
    finally:
        RECONCILIATIONS.labels(result=result).inc()
        RECONCILIATION_DURATION.observe(time.monotonic() - started_at)

class HealthHandler(BaseHTTPRequestHandler):
    """Expose process liveness and Kubernetes API readiness."""

    def do_GET(self):
        if self.path == "/health/live":
            status = 200
            body = b"OK\n"
        elif self.path == "/health/ready":
            status = 200 if controller_ready.is_set() else 503
            body = b"READY\n" if status == 200 else b"NOT READY\n"
        else:
            status = 404
            body = b"Not Found\n"

        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format_string, *args):
        # Use the controller logger instead of writing unstructured output.
        logger.info("Health request: " + format_string, *args)


def start_observability_servers():
    """Start controller health and Prometheus metrics endpoints."""
    health_server = ThreadingHTTPServer(("0.0.0.0", 8080), HealthHandler)
    threading.Thread(
        target=health_server.serve_forever,
        name="controller-health",
        daemon=True,
    ).start()

    # Prometheus client serves its standard metrics endpoint on port 8001.
    start_http_server(8001)

def main():
    """Continuously list and watch Stations in this controller's namespace."""
    namespace = os.environ.get("POD_NAMESPACE")
    worker_image = os.environ.get("WORKER_IMAGE")

    if not namespace:
        raise RuntimeError("POD_NAMESPACE environment variable is required")
    if not worker_image:
        raise RuntimeError("WORKER_IMAGE environment variable is required")

    # Use ServiceAccount credentials in a pod and the current kubeconfig locally.
    if os.getenv("KUBERNETES_SERVICE_HOST"):
        config.load_incluster_config()
    else:
        config.load_kube_config()
        
    core_api = client.CoreV1Api()
    apps_api = client.AppsV1Api()
    custom_api = client.CustomObjectsApi()
    start_observability_servers()


    logger.info(
        "Starting Station controller in namespace %s; worker image=%s",
        namespace,
        worker_image,
    )

    while True:
        try:
            current = custom_api.list_namespaced_custom_object(
                group=GROUP,
                version=VERSION,
                namespace=namespace,
                plural=PLURAL,
            )

            for station in current.get("items", []):
                reconcile_and_report(core_api, apps_api, custom_api, station)

            # Bind Station API arguments in a callback before passing it to the watch.
            station_watch = watch.Watch()
            for event in station_watch.stream(
                lambda **watch_kwargs: custom_api.list_namespaced_custom_object(
                    group=GROUP,
                    version=VERSION,
                    namespace=namespace,
                    plural=PLURAL,
                    **watch_kwargs,
                ),
                resource_version=current["metadata"]["resourceVersion"],
                timeout_seconds=30,
            ):
                # Keep the existing event handling here.
                if event["type"] in ("ADDED", "MODIFIED"):
                    reconcile_and_report(
                        core_api,
                        apps_api,
                        custom_api,
                        event["object"],
                    )
                elif event["type"] == "ERROR":
                    raise RuntimeError(f"Kubernetes watch error: {event['object']}")

                # On DELETED, owner references let Kubernetes remove generated
                # ConfigMaps and Deployments through garbage collection.

        except Exception:
            logger.exception("Station controller list/watch cycle failed")
            # Make readiness fail until the next successful API list.
            controller_ready.clear()
            time.sleep(5)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(message)s",
    )
    main()