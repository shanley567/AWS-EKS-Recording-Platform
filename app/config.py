"""Application configuration and station-file validation."""

import os
import socket
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class AppConfig:
    """Runtime settings loaded from environment variables."""

    bucket_name: str
    stations_file: Path
    output_dir: Path
    generation_interval_seconds: int
    leases_enabled: bool
    station_id: str | None
    pod_name: str
    holder_identity: str | None
    fault_injection_station: str | None
    log_level: str


def load_config() -> AppConfig:
    """Load runtime settings without performing AWS or Kubernetes calls."""
    app_dir = Path(__file__).parent

    station_id = os.getenv("STATION_ID")
    pod_name = os.getenv("POD_NAME", socket.gethostname())
    leases_enabled = os.getenv("LEASES_ENABLED", "false").lower() == "true"

    if leases_enabled and not station_id:
        raise RuntimeError("STATION_ID is required when LEASES_ENABLED=true")

    holder_identity = (
        f"{station_id}-worker-{pod_name}"
        if station_id
        else None
    )

    stations_file = Path(
        os.getenv(
            "STATIONS_CONFIG_PATH",
            str(app_dir / "stations.local.yaml"),
        )
    )

    output_dir = Path(os.getenv("OUTPUT_DIR", "/app/output"))

    return AppConfig(
        bucket_name=os.getenv(
            "S3_BUCKET_NAME",
            "jsp-radio-recordings-bucket-2026-demo",
        ),
        stations_file=stations_file,
        output_dir=output_dir,
        generation_interval_seconds=int(
            os.getenv("GENERATION_INTERVAL_SECONDS", "60")
        ),
        leases_enabled=leases_enabled,
        station_id=station_id,
        pod_name=pod_name,
        holder_identity=holder_identity,
        fault_injection_station=os.getenv("FAULT_INJECTION_STATION"),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
    )


def load_stations(stations_file: Path) -> list[dict]:
    """Load and validate station configuration from YAML."""
    if not stations_file.exists():
        raise FileNotFoundError(
            f"Station configuration file not found: {stations_file}"
        )

    with stations_file.open("r", encoding="utf-8") as file:
        document = yaml.safe_load(file)

    if not document:
        raise ValueError(f"Station configuration file is empty: {stations_file}")

    stations = document.get("stations", [])
    if not stations:
        raise ValueError("No stations configured in station YAML")

    required_fields = (
        "id",
        "name",
        "stream_url",
        "country",
        "genre",
        "enabled",
        "segment_duration_seconds",
    )

    validated_stations = []

    for station in stations:
        missing_fields = [
            field for field in required_fields if field not in station
        ]

        if missing_fields:
            station_id = station.get("id", "unknown")
            raise ValueError(
                f"Station '{station_id}' is missing required fields: "
                f"{', '.join(missing_fields)}"
            )

        validated_stations.append(station)

    validated_stations.sort(key=lambda station: station["id"])
    return validated_stations


def select_worker_stations(
    stations: list[dict],
    station_id: str | None,
) -> list[dict]:
    """Return all stations for local mode or one station for worker mode."""
    if not station_id:
        return stations

    selected = [
        station for station in stations
        if station["id"] == station_id
    ]

    if not selected:
        raise ValueError(
            f"STATION_ID={station_id!r} does not match a configured station"
        )

    return selected