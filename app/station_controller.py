# Reconcile one Station resource into its worker and worker configuration.
def reconcile_station(station):
    spec = station["spec"]
    station_id = spec["id"]

    # Keep resource names predictable and reject mismatched IDs.
    if station["metadata"]["name"] != station_id:
        raise ValueError("Station metadata.name must match spec.id")

    # The existing worker reads station details from /app/stations.yaml.
    # Create or patch a ConfigMap containing only this station's YAML.
    ensure_station_configmap(
        name=f"{station_id}-config",
        namespace=station["metadata"]["namespace"],
        station=spec,
        owner=station["metadata"],
    )

    # Enabled stations get one worker; disabled stations are scaled to zero.
    ensure_worker_deployment(
        name=f"{station_id}-worker",
        namespace=station["metadata"]["namespace"],
        station=spec,
        config_map_name=f"{station_id}-config",
        replicas=1 if spec["enabled"] else 0,
        owner=station["metadata"],
    )

    # Report what was reconciled so users can inspect kubectl get station.
    update_station_status(
        station,
        ready=bool(spec["enabled"]),
        message="Worker reconciled",
    )