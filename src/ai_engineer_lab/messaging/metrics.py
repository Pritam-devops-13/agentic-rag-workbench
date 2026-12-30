"""Prometheus metrics of the relay and the workers.

They live in their own ``CollectorRegistry`` (not the API's default one) and are served by
``prometheus_client.start_http_server`` from each worker process, since a worker has no web server. Labels
are bounded: job types, lanes and outcomes are fixed small sets, never user input.

Gauges that come from the database (``jobs_in_state``, outbox age) are exported only by the relay that holds
the reconciler lock, otherwise every replica would report the same numbers and a sum would double count.
"""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, start_http_server

REGISTRY = CollectorRegistry()

JOBS_PROCESSED = Counter(
    "jobs_processed_total",
    "Job attempts finished by a worker, by how they ended (completed, retried, failed, cancelled, released, fenced).",
    ["job_type", "outcome"],
    registry=REGISTRY,
)
JOB_DURATION = Histogram(
    "job_duration_seconds",
    "Time a worker spent running one job attempt.",
    ["job_type"],
    buckets=(0.1, 0.5, 1, 2, 5, 10, 30, 60, 120, 300, 600, 1800),
    registry=REGISTRY,
)
JOB_QUEUE_WAIT = Histogram(
    "job_queue_wait_seconds",
    "Time between a job becoming runnable and a worker starting it, by lane. This is the SLA measure.",
    ["lane"],
    buckets=(0.5, 1, 2, 5, 10, 30, 60, 120, 300, 900, 1800, 3600),
    registry=REGISTRY,
)
JOB_RETRIES = Counter(
    "job_retries_total",
    "Retries scheduled after a failed attempt, by job type and error class.",
    ["job_type", "error_class"],
    registry=REGISTRY,
)
WORKER_SLOTS_BUSY = Gauge(
    "worker_slots_busy", "Jobs this worker is running right now.", ["worker"], registry=REGISTRY
)
WORKER_LAST_LOOP = Gauge(
    "worker_last_loop_timestamp_seconds",
    "Unix time of the worker's last event-loop tick.",
    ["worker"],
    registry=REGISTRY,
)

JOBS_IN_STATE = Gauge(
    "jobs_in_state",
    "Jobs by state and lane (from the database; exported by the reconciler only).",
    ["state", "lane"],
    registry=REGISTRY,
)
JOBS_STALLED = Gauge(
    "jobs_stalled",
    "RUNNING jobs whose handler has reported no progress for a long time.",
    registry=REGISTRY,
)
OUTBOX_PENDING = Gauge(
    "outbox_pending",
    "Dispatch messages the broker has not confirmed yet, including ones waiting out a retry delay or a full queue.",
    registry=REGISTRY,
)
OUTBOX_OLDEST_AGE = Gauge(
    "outbox_oldest_age_seconds",
    "Age of the oldest dispatch message the broker has not confirmed. A retry delay is at most five minutes, so "
    "beyond ten the relay or the broker is stuck.",
    registry=REGISTRY,
)
DEAD_LETTERS = Counter(
    "dead_letters_total",
    "Messages that arrived in the dead-letter queue, by reason.",
    ["reason"],
    registry=REGISTRY,
)
RELAY_PUBLISHED = Counter(
    "relay_published_total", "Messages the broker confirmed.", registry=REGISTRY
)
RELAY_PUBLISH_FAILURES = Counter(
    "relay_publish_failures_total",
    "Publishes that did not succeed, by cause.",
    ["cause"],
    registry=REGISTRY,
)
RECONCILED = Counter(
    "reconciler_actions_total",
    "Recoveries made by the reconciler (lease_expired, republished, deadline_failed).",
    ["action"],
    registry=REGISTRY,
)

HITL_EXPIRED = Counter(
    "hitl_threads_expired_total",
    "Approval threads whose time travel ended and whose checkpoints were deleted. Not a recovery: routine upkeep.",
    registry=REGISTRY,
)


def serve(port: int) -> None:
    """Expose the metrics on 0.0.0.0:``port`` (reachable only on the Compose network)."""
    start_http_server(port, addr="0.0.0.0", registry=REGISTRY)
