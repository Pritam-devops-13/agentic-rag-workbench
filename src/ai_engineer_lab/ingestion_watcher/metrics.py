"""Prometheus metrics of the folder watcher, in a registry of their own.

The relay and the workers share ``messaging.metrics.REGISTRY``; the watcher is a separate process with a separate
scrape target, so it keeps its own and never shows up as zeros on the job dashboards. Tests pass an isolated
``WatcherMetrics(CollectorRegistry())`` so they never mutate the process-global counters.
"""

from __future__ import annotations

from typing import Literal

from prometheus_client import CollectorRegistry, Counter, Gauge, start_http_server

Outcome = Literal["submitted", "rejected", "deferred", "unchanged"]
OUTCOMES: tuple[Outcome, ...] = ("submitted", "rejected", "deferred", "unchanged")


class WatcherMetrics:
    """Counter and gauge bundle bound to a single Prometheus registry."""

    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        self.registry = registry if registry is not None else CollectorRegistry()
        self.files = Counter(
            "folder_watch_files_total",
            "Files the folder watcher dealt with, by outcome (submitted, rejected, deferred, unchanged).",
            ["outcome"],
            registry=self.registry,
        )
        for outcome in OUTCOMES:
            # A labelled counter that first appears at 1 gives increase() nothing to compare with, so the first
            # rejected file would never raise FolderWatcherRejectedFile. Start every outcome at 0.
            self.files.labels(outcome=outcome)
        self.pending = Gauge(
            "folder_watch_pending_files",
            "Supported inbox objects that are not in the ledger yet: still settling, or waiting for job admission.",
            registry=self.registry,
        )
        self.last_scan = Gauge(
            "folder_watch_last_scan_timestamp_seconds",
            "Unix time of the last completed scan of the inbox.",
            registry=self.registry,
        )

    def inc(self, outcome: Outcome) -> None:
        self.files.labels(outcome=outcome).inc()

    def record_scan(self, *, pending: int, timestamp: float) -> None:
        self.pending.set(pending)
        self.last_scan.set(timestamp)


DEFAULT_METRICS = WatcherMetrics()
REGISTRY = DEFAULT_METRICS.registry
FOLDER_FILES = DEFAULT_METRICS.files
FOLDER_PENDING = DEFAULT_METRICS.pending
FOLDER_LAST_SCAN = DEFAULT_METRICS.last_scan


def serve(port: int) -> None:
    """Expose the metrics on 0.0.0.0:``port`` (reachable only on the Compose network)."""
    start_http_server(port, addr="0.0.0.0", registry=REGISTRY)
