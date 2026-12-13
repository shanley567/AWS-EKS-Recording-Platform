# app/station_controller.py
# Pseudocode: keep reconcile_station idempotent so retries are safe.
def reconcile_station(station):
    spec = station["spec"]
    deployment_name = f'{spec["id"]}-worker'

    if not spec["enabled"]:
        # Disable recording by scaling the existing worker down.
        scale_worker(deployment_name, replicas=0)
        return

    # Render the Deployment from the Station spec, then create it if absent
    # or patch it if its pod template no longer matches desired state.
    ensure_worker_deployment(deployment_name, spec)