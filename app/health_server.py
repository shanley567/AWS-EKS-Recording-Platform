"""HTTP health and Prometheus metrics endpoints."""

from flask import Flask, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

import runtime_state


app = Flask(__name__)


@app.route("/health/live")
def live():
    """Report that the process is running."""
    return Response("OK", status=200)


@app.route("/health/ready")
def ready():
    """Report not-ready while acquiring, draining, or without a Lease."""
    if runtime_state.shutdown_requested.is_set():
        return Response("DRAINING", status=503)

    if not runtime_state.lease_ready or runtime_state.lease_lost.is_set():
        return Response("NOT READY", status=503)

    return Response("READY", status=200)


@app.route("/metrics")
def metrics():
    """Expose registered Prometheus metrics."""
    return Response(
        generate_latest(),
        mimetype=CONTENT_TYPE_LATEST,
    )


def start_web_server() -> None:
    """Run the health and metrics server."""
    app.run(
        host="0.0.0.0",
        port=8000,
        debug=False,
        use_reloader=False,
        threaded=True,
    )