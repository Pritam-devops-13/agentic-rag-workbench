"""RabbitMQ messaging layer for durable background jobs: connection, topology, publisher, DLQ, relay, and worker.

Modules:
- ``connection``: TLS options, retry-with-backoff connect, and ``wait_or_stop()``.
- ``topology``: idempotent exchange/queue/binding declarations and operator policy definitions.
- ``provisioning``: idempotent RabbitMQ management-API setup and verification.
- ``publisher``: publisher-confirm outbox publishing with typed outcome classification.
- ``dlq``: dead-letter queue consumer, header parsing, and bounded Prometheus metrics.
- ``liveness``: heartbeat file + watchdog thread (``STALLED_EXIT_CODE``).
- ``metrics``: dedicated Prometheus registry and HTTP server for relay and workers.
- ``relay``: outbox pump, DLQ runner, singleton reconciler, and scheduled prompt-eval dispatcher.
- ``worker``: pull-based job consumer, lease heartbeat loop, and graceful drain.
"""
