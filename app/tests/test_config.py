from config import load_stations


def test_load_stations_accepts_station_without_stream_url(tmp_path):
    stations_file = tmp_path / "stations.yaml"
    stations_file.write_text(
        """\
stations:
  - id: station-006
    name: Synthetic Test Station 006
    country: UK
    genre: Music
    enabled: true
    segment_duration_seconds: 60
""",
        encoding="utf-8",
    )

    stations = load_stations(stations_file)

    assert len(stations) == 1
    assert stations[0]["id"] == "station-006"
    assert "stream_url" not in stations[0]