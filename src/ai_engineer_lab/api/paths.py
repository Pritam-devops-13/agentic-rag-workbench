"""Shared HTTP path constants kept in a leaf module so metrics never import middleware."""

# Probe and scrape traffic (the gateway checks /livez every couple of seconds per
# replica, Prometheus reads /metrics every 15s) would drown the request log and
# dilute the latency metrics, so it is answered but neither logged nor measured.
UNLOGGED_PATHS = frozenset({"/livez", "/metrics"})
